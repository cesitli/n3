"""Katalog siparisini tedarikciye iletme (Anayasa 13.19 m; 121).

Siparis odenince cekirdek tedarikciden fiyati ve stogu, kargo hizmetinden ucreti sorar; satici tutari gorup onaylayinca
kargo barkodunu alir, siparisi gecer ve kargoya verilince aliciya haber verir. Model bu yolda yoktur. Her adim once
kaydedilir, sonra dis cagri yapilir; ayni adim ayni tekrar anahtariyla yinelenir."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import supply
from app.db.pool import anon_tx, owner_tx
from app.agent.flow import FlowError
from app.llm.redact import redact
from app.privacy import seal
from app.supply import gates
from app.supply.gates import GateError

log = logging.getLogger("n3.supply")
LOOK, FOLLOW = timedelta(minutes=30), timedelta(hours=3)      # tedarikcide ve kargoda durum sorma araligi
TRIES = 8                              # bu kadar cevapsiz denemeden sonra saticiya sorulur
KEPT = timedelta(hours=23)             # kargo hizmeti tekrar anahtarini 24 saat saklar
# Bastan bakilir ve yeniden onaya gelir; gecilmis siparis ikinci kez gecilmez, takibi surer
_AGAIN = "state = CASE WHEN info ? 'no' THEN 'sent' ELSE 'check' END, ok_at = NULL, error = NULL, tries = 0, due_at = now()"
SLACK = 1.0                            # onaydan sonra bu kadar TL artis yeniden sorulmaz
_ONE = 90.0                            # bir adimin en uzun suresi (yeni ise bu kadar kala baslanmaz)


class ConnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    service: str = Field(max_length=40)
    key: str | None = Field(default=None, min_length=8, max_length=300)              # bos: kayitli anahtar durur
    cargo: str = Field(max_length=40)
    cargo_key: str | None = Field(default=None, min_length=8, max_length=2000)
    sender: str | None = Field(default=None, max_length=100)
    desi: int = Field(default=1, ge=1, le=100)


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total: float | None = Field(default=None, ge=0, le=10_000_000)                   # saticinin ekranda gordugu tutar
    desi: int | None = Field(default=None, ge=1, le=100)                              # bir urunun desisi (yalniz yeniden hesapta)


async def installed(conn: AsyncConnection) -> bool:
    return (await (await conn.execute("SELECT to_regclass('core.supply_sends') IS NOT NULL AS ok")).fetchone())["ok"]


# ---------------------------------------------------------------------------
# Hesaplar
# ---------------------------------------------------------------------------
async def _accounts(conn: AsyncConnection, owner_id: UUID, feed_id: UUID) -> tuple[dict | None, dict | None]:
    """(tedarikci hesabi, kargo hesabi); anahtarsiz."""
    cur = await conn.execute("SELECT id, feed_id, service, config FROM core.supply_accounts WHERE owner_id = %s AND (feed_id = %s OR feed_id IS NULL)", (owner_id, feed_id))
    rows = await cur.fetchall()
    return next((r for r in rows if r["feed_id"]), None), next((r for r in rows if not r["feed_id"]), None)


async def _gate(conn: AsyncConnection, a: dict, kind: str) -> gates._Gate:
    v = (await (await conn.execute("SELECT core.supply_account_key(%s) AS v", (a["id"],))).fetchone())["v"]
    try:
        return gates.open_gate(kind, a["service"], seal.unseal(v, f"supply-account:{a['id']}"))
    except (seal.SealError, TypeError, KeyError) as e:
        raise GateError("Kayıtlı anahtar açılamadı. Hesabını yeniden bağla.", "seal") from e


async def view(conn: AsyncConnection, owner_id: UUID, f: dict) -> dict | None:
    """Katalog kartinin iletim bolumu; anahtar hicbir zaman donmez."""
    if not await installed(conn):
        return None
    a, c = await _accounts(conn, owner_id, f["id"])
    s = gates.services()
    guess = gates.supplier_for(f["host"])
    return {"on": bool(a and c), "service": a["service"] if a else guess, "known": bool(a or guess), "cargo": c["service"] if c else next(iter(s["cargo"])),
            "has_key": bool(a), "has_cargo_key": bool(c), "desi": (a or {}).get("config", {}).get("desi", 1), "sender": (a or {}).get("config", {}).get("sender"),
            "senders": (c or {}).get("config", {}).get("senders", []),
            "suppliers": [{"id": k, "label": x["label"], "help": x["key_help"]} for k, x in s["suppliers"].items()],
            "cargos": [{"id": k, "label": x["label"], "help": x["key_help"], "site": x["site"]} for k, x in s["cargo"].items()]}


async def connect(owner_id: UUID, intent_id: UUID, body: ConnectIn) -> None:
    """Iki anahtar once karsi tarafta denenir, gecerliyse sifrelenip saklanir. Bekleyen siparisler de siraya girer."""
    s = gates.services()
    if body.service not in s["suppliers"] or body.cargo not in s["cargo"] or body.cargo not in s["suppliers"][body.service]["cargo"]:
        raise FlowError("Bu hizmet listede yok.", 422)
    if not seal.ready():
        raise FlowError("Anahtar şu an güvenle saklanamıyor. Biraz sonra yeniden dene.", 503)
    async with owner_tx(owner_id) as conn:
        f = await supply.row(conn, owner_id, intent_id)
        if f["state"] not in ("live", "paused"):
            raise FlowError("Önce kataloğu yayınla.", 409)
        a, c = await _accounts(conn, owner_id, f["id"])
        a, c = a if a and a["service"] == body.service else None, c if c and c["service"] == body.cargo else None
        if not body.key and not a or not body.cargo_key and not c:
            raise FlowError("İki anahtarı da yapıştır.", 422)
        try:
            shop = gates.open_gate("suppliers", body.service, body.key) if body.key else await _gate(conn, a, "suppliers")
            cargo = gates.open_gate("cargo", body.cargo, body.cargo_key) if body.cargo_key else await _gate(conn, c, "cargo")
        except GateError as e:
            raise FlowError(str(e), 409) from e
    try:
        await shop.ready()
        await cargo.ready()
        senders = await cargo.senders()
    except GateError as e:
        raise FlowError(str(e), 503 if e.again else 422) from e
    if body.sender and body.sender not in {x["id"] for x in senders}:
        raise FlowError("Seçtiğin gönderici adresi artık yok. Yeniden seç.", 422)
    config = {"desi": body.desi, "sender": body.sender}
    async with owner_tx(owner_id) as conn:
        for feed_id, service, key, old, cfg in ((f["id"], body.service, body.key, a, config), (None, body.cargo, body.cargo_key, c, {"senders": senders[:50]})):
            if key:
                i = uuid4()
                await conn.execute("SELECT core.supply_account_set(%s, %s, %s, %s, %s)", (i, feed_id, service, seal.seal(key, f"supply-account:{i}"), Jsonb(cfg)))
            else:
                await conn.execute("UPDATE core.supply_accounts SET config = %s WHERE id = %s", (Jsonb(cfg), old["id"]))
        # Baglanmadan once odenmis, henuz iletilmemis siparisler ve hesap yuzunden bekleyenler
        await conn.execute("""INSERT INTO core.supply_sends (order_id, owner_id, feed_id, due_at) SELECT o.id, o.owner_id, %s, now() FROM core.shop_orders o
                               WHERE o.owner_id = %s AND o.status = 'accepted' AND o.supply ->> 'feed' = %s AND o.shipment IS NULL AND NOT o.supply ? 'sent_at' ON CONFLICT DO NOTHING""",
                           (f["id"], owner_id, str(f["id"])))
        await conn.execute(f"UPDATE core.supply_sends SET {_AGAIN} WHERE feed_id = %s AND state IN ('ask', 'held')", (f["id"],))
        await supply.event(conn, owner_id, intent_id, "supply_send_on", {"service": body.service, "cargo": body.cargo})


async def disconnect(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Tedarikcideki hesap silinir; gecilmis siparislerin takibi biter, saticinin elle isaretlemesine kalir."""
    f = await supply.row(conn, owner_id, intent_id)
    await conn.execute("DELETE FROM core.supply_accounts WHERE owner_id = %s AND feed_id = %s", (owner_id, f["id"]))
    await conn.execute("""DELETE FROM core.supply_accounts c WHERE c.owner_id = %s AND c.feed_id IS NULL
                             AND NOT EXISTS (SELECT 1 FROM core.supply_accounts a WHERE a.owner_id = c.owner_id AND a.feed_id IS NOT NULL)""", (owner_id,))
    await conn.execute("UPDATE core.supply_sends SET state = 'stop', due_at = NULL, error = NULL WHERE feed_id = %s AND state IN ('check', 'ask', 'held') AND NOT info ?| ARRAY['barcode', 'no']", (f["id"],))
    await supply.event(conn, owner_id, intent_id, "supply_send_off", {})


# ---------------------------------------------------------------------------
# Siparis: saticinin gordugu ve onayi
# ---------------------------------------------------------------------------
async def attach(conn: AsyncConnection, orders: list[dict]) -> None:
    """Saticinin siparis satirlarina iletim durumu."""
    mine = [o for o in orders if o.get("supply")]
    if not mine or not await installed(conn):
        return
    cur = await conn.execute("SELECT order_id, state, info, error, due_at IS NOT NULL AS busy FROM core.supply_sends WHERE order_id = ANY(%s)", ([UUID(o["id"]) for o in mine],))
    rows = {str(r["order_id"]): r for r in await cur.fetchall()}
    for o in mine:
        if r := rows.get(o["id"]):
            i = r["info"]
            o["supply"]["send"] = {"state": r["state"], "error": r["error"], "busy": r["busy"], "no": i.get("no"), "company": gates.company(i["company"]) if i.get("company") else None,
                                   "barcode": i.get("barcode"), **{k: i[k] for k in ("buy", "pack", "cargo", "total", "fee", "left", "unit") if k in i}}


async def _mine(conn: AsyncConnection, order_id: UUID) -> dict:
    r = await (await conn.execute("SELECT order_id, state, info, locked_at FROM core.supply_sends WHERE order_id = %s FOR UPDATE", (order_id,))).fetchone() if await installed(conn) else None
    if r is None:
        raise FlowError("Sipariş bulunamadı ya da artık iletilemez.", 404)
    return r


async def approve(conn: AsyncConnection, order_id: UUID, body: SendIn) -> None:
    """Saticinin onayi: gordugu tutar kayittakiyle ayni degilse gecmez."""
    r = await _mine(conn, order_id)
    if r["state"] != "ask":
        raise FlowError("Bu sipariş şu an onay beklemiyor. Sayfayı yenile.", 409)
    if body.total is None or abs(body.total - r["info"]["total"]) > 0.005:
        raise FlowError("Tutar değişti. Yeni tutarı görüp yeniden onayla.", 409)
    await conn.execute("UPDATE core.supply_sends SET state = 'label', ok_at = now(), error = NULL, tries = 0, due_at = now() WHERE order_id = %s", (order_id,))


async def retry(conn: AsyncConnection, order_id: UUID, body: SendIn) -> None:
    """Engel kalkti ya da urunun desisi duzeltildi: fiyat, stok ve kargo bastan sorulur, satici yeni tutari gorur."""
    r = await _mine(conn, order_id)
    if r["state"] != "held" and not (r["state"] == "ask" and body.desi):
        raise FlowError("Bu sipariş şu an beklemiyor. Sayfayı yenile.", 409)
    if body.desi:
        await conn.execute("UPDATE core.supply_sends SET info = info || jsonb_build_object('desi1', %s::int) WHERE order_id = %s", (body.desi, order_id))
    await conn.execute(f"UPDATE core.supply_sends SET {_AGAIN} WHERE order_id = %s", (order_id,))


async def by_hand(conn: AsyncConnection, order_id: UUID) -> None:
    """Satici siparisi tedarikcinin paneline kendisi girdi: iletim durur, alinmis barkod iptal edilir."""
    if await installed(conn):
        await conn.execute("""UPDATE core.supply_sends SET state = 'stop', error = NULL, due_at = CASE WHEN info ? 'barcode' THEN now() END
                               WHERE order_id = %s AND state IN ('check', 'ask', 'held')""", (order_id,))


# ---------------------------------------------------------------------------
# Gorev
# ---------------------------------------------------------------------------
async def _save(owner: UUID, order_id: UUID, state: str, info: dict, *, due: datetime | None = None, error: str | None = None, tries: int = 0, tell: str | None = None) -> None:
    async with owner_tx(owner) as conn:
        await conn.execute("UPDATE core.supply_sends SET state = %s, info = %s, error = %s, due_at = %s, tries = %s, locked_at = NULL WHERE order_id = %s",
                           (state, Jsonb(info), error and error[:400], due, tries, order_id))
        if tell:
            await conn.execute("SELECT core.supply_send_tell(%s, %s)", (order_id, tell))


async def _drop_label(cargo: gates._Gate, info: dict) -> str | None:
    """Kullanilmayacak barkod iptal edilir, ucreti kargo hesabina doner. Donus: iptal edilemediyse satici icin not."""
    note = None
    if info.get("barcode"):
        try:
            await cargo.cancel(info["barcode"])
        except GateError as e:
            if e.again:
                raise
            note = f"{cargo.name} barkodu iptal edilemedi ({info['barcode']}), panelinden kontrol et."
        _forget(info)
    return note


def _forget(info: dict) -> None:
    for k in ("barcode", "cargo_ref", "label_at"):
        info.pop(k, None)
    info["n"] = info.get("n", 0) + 1       # sonraki barkod ve siparis yeni tekrar anahtariyla


async def _step(order_id: UUID, owner: UUID) -> None:
    now = lambda: datetime.now(timezone.utc)  # noqa: E731
    async with owner_tx(owner) as conn:
        s = await (await conn.execute("SELECT feed_id, state, info, tries FROM core.supply_sends WHERE order_id = %s", (order_id,))).fetchone()
        o = await (await conn.execute("SELECT id, status, items, delivery, contact, total_try, terms, supply, shipment, owner_intent_id FROM core.shop_orders WHERE id = %s", (order_id,))).fetchone()
        a, c = await _accounts(conn, owner, s["feed_id"])
        shop, cargo, bad = None, None, None
        try:
            shop, cargo = await _gate(conn, a, "suppliers") if a else None, await _gate(conn, c, "cargo") if c else None
        except GateError as e:
            bad = str(e)
        f = await (await conn.execute("SELECT config FROM core.supply_feeds WHERE id = %s", (s["feed_id"],))).fetchone()
        sku = await supply.sku_of(conn, owner, o)
        # Desi dosyada yoktur: saticinin bu urunde en son yazdigi, yoksa katalog icin sectigi
        d = await (await conn.execute("""SELECT (s.info ->> 'desi1')::int AS n FROM core.supply_sends s JOIN core.shop_orders x ON x.id = s.order_id
                                          WHERE s.feed_id = %s AND x.supply ->> 'sku' = %s AND s.info ? 'desi1' ORDER BY s.order_id = %s DESC, s.updated_at DESC LIMIT 1""",
                                      (s["feed_id"], o["supply"]["sku"], order_id))).fetchone()
    state, info, tries = s["state"], dict(s["info"]), s["tries"]
    if not shop or not cargo:
        return await _save(owner, order_id, "stop" if state == "stop" else "held", info, error=bad or "Tedarikçi ya da kargo hesabın bağlı değil.", tell=None if state in ("held", "stop") else "supply_send_held")
    cfg = {**f["config"], **a["config"]}
    key = f"{order_id}-{info.get('n', 0)}"
    try:
        # Alici ya da satici vazgecti, ya da satici elle iletti
        if o["status"] not in ("accepted", "fulfilled") or state == "stop":
            was, state = state, "stop"
            note = await _drop_label(cargo, info)
            if not o["shipment"] and (info.get("no") or was == "order"):
                no = f"{info['no']} numaralı siparişin de iptalini iste" if info.get("no") else "bu sipariş açılmış mı bak, açıldıysa iptalini iste"
                note = f"Sipariş iptal edildi. {shop.name} panelinden {no}." + (f" {note}" if note else "")
            return await _save(owner, order_id, "stop", info, error=note, tell="supply_send_held" if note else None)
        if state in ("sent", "shipped") or o["shipment"] or o["status"] == "fulfilled":
            return await _follow(owner, order_id, o, shop, cargo, state, info)

        qty = o["items"][0]["qty"]
        to = o["delivery"]
        if not to.get("city"):
            return await _save(owner, order_id, "stop", info)              # elden teslim: tedarikci gondermez
        # Barkod istegine cevap gelmediyse ayni istek aynen yinelenir; fiyat o arada yeniden sorulmaz
        waiting = state == "label" and info.get("label_at") and not info.get("barcode")
        if state in ("check", "label") and not waiting:
            p = await shop.product(sku)
            if p["stock"] < qty:
                raise GateError(f"{shop.name} stoğunda {p['stock']} adet kaldı, sipariş {qty} adet.", "OUT_OF_STOCK")
            buy, pack = round(p["unit"] * qty, 2), p["pack"]
            if state == "check" or buy + pack > info["buy"] + info["pack"] + SLACK:
                unit = d["n"] if d else cfg.get("desi", 1)
                desi = min(100, unit * qty)
                prices = await cargo.quote(city=to["city"], town=to.get("district") or "", desi=desi, sender=cfg.get("sender"), companies=p["companies"])
                if not prices:
                    raise GateError(f"Bu ürünü gönderebilecek kargo firması {cargo.name} hesabında yok. İzinli firmalar: {', '.join(map(gates.company, p['companies'])) or 'yok'}.", "company")
                best = prices[0]
                if info.get("barcode") and info.get("desi") != desi and (note := await _drop_label(cargo, info)):      # kod eski desiyle alinmisti
                    raise GateError(note, "label")
                if info.get("barcode") and info.get("company") != best["company"]:
                    best = next((q for q in prices if q["company"] == info["company"]), best)      # alinmis barkodun firmasi hala uygunsa o kalir
                    if best["company"] != info["company"] and (note := await _drop_label(cargo, info)):
                        raise GateError(note, "label")
                fee = round(o["total_try"] * float((cfg.get("costs") or {}).get("fee") or 0) / 100, 2)
                info |= {"buy": buy, "pack": pack, "sender": cfg.get("sender"), "company": best["company"], "cargo": best["fee"], "desi": desi, "unit": unit, "fee": fee, "total": round(buy + pack + best["fee"], 2)}
                info["left"] = round(o["total_try"] - fee - info["total"], 2)
                return await _save(owner, order_id, "ask", info, error="Tutar onayından sonra arttı." if state == "label" else None, tell="supply_send_ask")
        if state == "label":
            if not info.get("barcode"):
                if info.get("label_at") and now() - datetime.fromisoformat(info["label_at"]) > KEPT:
                    _forget(info)
                    raise GateError(f"{cargo.name} bir gündür cevap vermedi. Yeniden denemeden önce panelinde bu sipariş için kod açılmış mı bak.", "label")
                info.setdefault("label_at", now().isoformat())
                async with owner_tx(owner) as conn:
                    address = await _address(conn, order_id)
                    await conn.execute("UPDATE core.supply_sends SET info = %s WHERE order_id = %s", (Jsonb(info), order_id))
                got = await cargo.label(company=info["company"], title=o["items"][0]["name"], ref=str(order_id)[-12:], qty=qty, desi=info["desi"], sender=info.get("sender"), once="k-" + key,
                                        to={"name": o["contact"].get("name") or "Alıcı", "phone": str(o["contact"].get("phone") or "")[3:], "city": to["city"], "town": to.get("district") or "", "address": address})
                info |= {"barcode": got["barcode"], "cargo_ref": got["id"], "cargo": got["fee"] or info["cargo"]}
            await _save(owner, order_id, "order", info, due=now())
            state, tries = "order", 0
        if state == "order":
            choice = ", ".join(x["value"] for x in (o["terms"] or {}).get("choice") or [])
            note = " · ".join(filter(None, (choice, redact(" ".join(str(o["contact"].get("note") or "").split())))))
            done = await shop.order(sku=sku, qty=qty, barcode=info["barcode"], company=info["company"], cargo=c["service"], name=o["contact"].get("name") or "Alıcı", note=note, once="s-" + key)
            info |= {"no": done["no"], "paid": done["total"]}
            async with owner_tx(owner) as conn:
                await conn.execute("SELECT core.supply_sent(%s)", (order_id,))
            await _save(owner, order_id, "sent", info, due=now() + LOOK)
    except GateError as e:
        await _failed(owner, order_id, cargo, state, info, tries, e)


async def _address(conn: AsyncConnection, order_id: UUID) -> str:
    from app.agent import orders

    try:
        return (await orders.open_address(conn, order_id))["address"]["line"]
    except (FlowError, KeyError) as e:
        raise GateError("Siparişin adresi açılamadı. Alıcıdan iste.", "address") from e


async def _failed(owner: UUID, order_id: UUID, cargo: gates._Gate, state: str, info: dict, tries: int, e: GateError) -> None:
    due = datetime.now(timezone.utc) + timedelta(minutes=min(60, 2 ** (tries + 1)))
    if e.again and (tries < TRIES or state in ("label", "sent", "shipped", "stop")):      # barkodda sinir KEPT'tir
        return await _save(owner, order_id, state, info, due=due, error=f"{e} Kendiliğinden yeniden denenecek.", tries=min(tries + 1, 100))
    text = str(e)
    if state == "order" and e.again:         # siparisin acilip acilmadigi bilinmiyor: ayni anahtarla sormaya devam eder
        return await _save(owner, order_id, state, info, due=due, error=f"{e} Sipariş geçti mi belli değil; aynı numarayla sormaya devam ediyorum, elle ikinci kez girme.", tries=tries, tell="supply_send_held" if tries == TRIES else None)
    if state == "order" and "CARGO" in e.code:      # barkod bu sipariste kullanilamaz: yenisi alinir
        try:
            text += " " + (await _drop_label(cargo, info) or "Kargo barkodu iptal edildi.")
        except GateError:
            text += f" Barkodu ({info.get('barcode')}) {cargo.name} panelinden iptal et."
            _forget(info)
    if state == "label":                     # kesin ret: barkod acilmadi
        info.pop("label_at", None)
    log.info("siparis iletilemedi %s: %s", order_id, e.code)
    await _save(owner, order_id, "held", info, error=text, tell="supply_send_held")


async def _follow(owner: UUID, order_id: UUID, o: dict, shop: gates._Gate, cargo: gates._Gate, state: str, info: dict) -> None:
    """Gecilmis siparis: kargoya verilince aliciya haber gider, teslim olunca siparis tamamlanir."""
    from app.agent import orders

    now = datetime.now(timezone.utc)
    if not info.get("no"):                   # satici kargoyu kendisi girdi
        note = await _drop_label(cargo, info)
        return await _save(owner, order_id, "stop", info, error=note)
    if o["status"] == "fulfilled":
        return await _save(owner, order_id, "done", info)
    way = await cargo.track(info["cargo_ref"])
    if not o["shipment"]:
        at = await shop.status(info["no"])
        if at["state"] == "cancelled":
            note, no = await _drop_label(cargo, info), info.pop("no")
            return await _save(owner, order_id, "held", info, error=f"{shop.name} {no} numaralı siparişi iptal etti ya da iade aldı." + (f" {note}" if note else ""), tell="supply_send_held")
        if at["state"] == "barcode":
            first = info.get("asked") != "barcode"
            return await _save(owner, order_id, "sent", info | {"asked": "barcode"}, due=now + LOOK, tell="supply_send_held" if first else None,
                               error=f"{shop.name} kargo barkodunu kullanamadı. Panelinden {info['no']} numaralı siparişin barkodunu düzelt.")
        if at["state"] != "shipped" and way["state"] == "open":
            return await _save(owner, order_id, "sent", info, due=now + LOOK)
        async with owner_tx(owner) as conn:
            no = "".join(x for x in str(way["no"] or info["barcode"]) if x.isalnum() or x == "-")[:40]
            await orders.act(conn, owner, order_id, "shipped", verified=True, carrier=gates.company(info["company"]), tracking=no)
    if way["state"] == "delivered":
        async with owner_tx(owner) as conn:
            await orders.act(conn, owner, order_id, "fulfill", verified=True)
        return await _save(owner, order_id, "done", info)
    if way["state"] in ("back", "lost"):
        first = info.get("asked") != way["state"]
        return await _save(owner, order_id, "shipped", info | {"asked": way["state"]}, due=now + FOLLOW, tell="supply_send_held" if first else None,
                           error="Kargo alıcıya ulaşmadan geri dönüyor." if way["state"] == "back" else "Kargo firması gönderiyi kayıp bildirdi.")
    await _save(owner, order_id, "shipped", info, due=now + FOLLOW)


async def run(seconds: float, order_id: UUID | None = None) -> int:
    """Sirasi gelen iletimler; order_id verilirse yalniz o."""
    deadline, n = time.monotonic() + seconds, 0
    async with anon_tx() as conn:
        if not await installed(conn):
            return 0
    while time.monotonic() < deadline - (0 if order_id else _ONE):
        async with anon_tx() as conn:
            r = await (await conn.execute("SELECT * FROM core.supply_send_claim(%s)", (order_id,))).fetchone()
        if r is None:
            break
        try:
            await _step(r["order_id"], r["owner_id"])
        except Exception:                    # bir siparisin hatasi otekileri bekletmez
            log.exception("siparis iletimi islenemedi %s", r["order_id"])
            async with owner_tx(r["owner_id"]) as conn:
                await conn.execute("UPDATE core.supply_sends SET locked_at = NULL, tries = least(tries + 1, 100), due_at = now() + interval '10 minutes' WHERE order_id = %s", (r["order_id"],))
        n += 1
    return n


_running: set[asyncio.Task] = set()


def kick(order_id: UUID | None = None) -> None:
    """Istek bitince hemen basla; surec kapanirsa zamanli gorev surdurur."""
    t = asyncio.create_task(run(_ONE * 2, order_id))
    _running.add(t)
    t.add_done_callback(_running.discard)
