"""Siparis istegi (pazaryeri tarafi; db/migrations/012_orders.sql).

Isletme sayfasinda "order" yetenegi aciksa musteri adet ve teslim sekli secip siparis ISTEGI birakir.
Isletme onaylayinca adet stoktan duser; bekleyen istek en cok 24 saat stok tutar. Bedel dogrudan saticiya odenir.
Urun ilani (order.terms) ise kartla satilir (app/deals.py; 7.21): odeme gecince siparis kendiliginden kesinlesir, iptal
ve iadede para karta doner; kargo, cayma ve iade siparisin icindedir (114). Teslim sekli adres istiyorsa (veri: kind='delivery_kind', 113)
acik adres sorulur, sifreli saklanir ve isletmeye yalniz onaydan sonra gorunur (8.7).
Fiyat yalniz isletmenin yazdigi fiyattir; toplam veritabaninda sayfanin kendi listesinden hesaplanir.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import profile
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.llm.redact import redact
from app.privacy import seal
from app.tools.registry import ToolContext, ToolDenied, run_tool

DELIVERY_LABELS = {"pickup": "Gelip alma", "delivery": "Adrese teslim", "cargo": "Kargo"}
STATUS = ("pending", "accepted", "declined", "cancelled", "fulfilled", "returned")
KINDS_REFRESH_SECONDS = 300
log = logging.getLogger("n3.orders")
_kinds: tuple[float, dict] | None = None


async def delivery_kinds(conn: AsyncConnection) -> dict[str, dict]:
    """Teslim sekilleri: {anahtar: {"label", "address"}}. Adres isteyip istemedigi veridedir. 113 kurulmamissa ya da
    sifreleme anahtari yoksa hicbiri adres istemez: acik adres sifresiz saklanmaz."""
    global _kinds
    if _kinds is None or time.monotonic() - _kinds[0] >= KINDS_REFRESH_SECONDS:
        cur = await conn.execute("""SELECT name, attributes FROM core.nodes
                                     WHERE owner_id IS NULL AND kind = 'delivery_kind' AND status = 'active'""")
        _kinds = (time.monotonic(), {r["name"]: r["attributes"] or {} for r in await cur.fetchall()})
    can = seal.ready()
    return {k: {"label": (_kinds[1].get(k) or {}).get("label") or DELIVERY_LABELS.get(k, k),
                "address": can and bool((_kinds[1].get(k) or {}).get("address"))} for k in {**DELIVERY_LABELS, **_kinds[1]}}


def db_error(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.ExclusionViolation) and "stok" in msg:
        name = msg.split(":", 1)[1].strip() if ":" in msg else ""
        return FlowError(f"Stok yetmiyor{': ' + name if name else ''}. Adedi azalt ya da başka bir şey seç.", 409)
    if isinstance(e, errors.NoDataFound):
        if "satici" in msg:
            return FlowError("Bu satıcı şu an sipariş almıyor.", 409)
        return FlowError("Sipariş bulunamadı veya sayfa yayında değil.", 404)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bu sayfada cevap bekleyen 2 siparişin var. Önce onların cevabını bekle.", 429)
    if isinstance(e, errors.InvalidParameterValue):
        if "kargoda" in msg:
            return FlowError("Siparişin kargoya verildi. Ürün gelince iade edebilirsin.", 409)
        if "kargo" in msg:
            return FlowError("Kargo firmasını ve takip numarasını kontrol et.", 422)
        if "gerekce" in msg:
            return FlowError("Reddetme gerekçeni yaz; alıcı bunu görür.", 422)
        if "cayma" in msg:
            return FlowError("Cayma süresi doldu. Ürün kusurlu ya da yanlışsa iade isteyebilirsin.", 409)
        if "iptal" in msg or "degistirilemez" in msg:
            return FlowError("Bu sipariş artık değiştirilemez.", 409)
        return FlowError("Bilgiler kabul edilmedi. Ad, numara, adet ve teslim şeklini kontrol et.", 422)
    raise e


def qty_text(i: dict) -> str:
    """Siparis satiri: "2 kg Bal", "3 × 100 gr Kuruyemiş", birimi yoksa "2 × Kek"."""
    u = i.get("unit") or ""
    return f"{i.get('qty')} {u} {i.get('name')}" if u and not u[0].isdigit() else f"{i.get('qty')} × {u + ' ' if u else ''}{i.get('name')}"


async def public_order(conn: AsyncConnection, listing_id: UUID, attrs: dict) -> dict | None:
    """Sayfanin ya da urun ilaninin siparis yuzu: kalemler (fiyat, birim, su an alinabilecek adet), teslim sekilleri,
    satici ve kosullar. Urun ilani (order.terms) yalniz satisi acikken doner (sellers.closed)."""
    from app.agent import sellers

    o = attrs.get("order")
    terms = o.get("terms") if isinstance(o, dict) else None
    if not isinstance(o, dict) or (terms is None and "order" not in (attrs.get("capabilities") or [])):
        return None
    seller = await sellers.public(conn, listing_id) if terms is not None else None
    if terms is not None and await sellers.closed(conn, seller):
        return None
    avail: dict[str, int | None] = {}
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.order_available(%s)", (listing_id,))
            avail = {r["name"]: r["available"] for r in await cur.fetchall()}
    except errors.Error:   # 012 kurulmamis: stok bilgisi sayfadaki gibi
        avail = {i["name"]: i.get("stock") for i in o.get("items", [])}
    items = []
    for i in o.get("items", []):
        x = {k: i[k] for k in ("name", "unit", "price_try") if k in i}
        a = avail.get(i["name"], i.get("stock"))
        if a is not None:
            x["available"] = a
        items.append(x)
    kinds = await delivery_kinds(conn)
    out = {"items": items, "delivery": []}
    for d in o.get("delivery", []):
        k = kinds.get(d.get("kind")) or {}
        out["delivery"].append({**d, "label": k.get("label") or d.get("kind"), **({"needs_address": True} if k.get("address") else {})})
    if terms is not None:      # kim oldugu; adres ve telefon satin alma karti acilinca istenir (deals.view), herkese acik kayda girmez
        out["seller"] = {"title": seller["title"], "verified": True}
        ex = next((e for e in await sellers.exempts(conn) if e["id"] == terms.get("exempt")), None)
        out["terms"] = sellers.terms_rows({**terms, "exempt": ex and ex["label"],
                                           "return_days": sellers.RETURN_DAYS if ex is None or ex["withdraw"] else None})
        out["options"] = [x for x in ((attrs.get("product") or {}).get("options") or []) if len(x["values"]) > 1]
    return out


def clean_address(a: dict | None) -> dict:
    """Siparisin adresi: acik adres, il ve ilce. Hesaptaki adreslerle ayni kural (app/profile.py), ilce de gerekli."""
    if not a:
        raise FlowError("Bu teslim şekli için adresini yazman gerekiyor. Alan görünmüyorsa sayfayı yenile.", 422)
    try:
        out = {k: v for k, v in profile._address(a).items() if k != "label"}
        for v in out.values():
            _check_text(v)
    except (profile.ProfileError, ValueError) as e:
        raise FlowError(str(e) if isinstance(e, profile.ProfileError) else "Adreste bağlantı olamaz.", 422) from e
    if len(out["line"]) < 10 or not out.get("district"):
        raise FlowError("Açık adresi (cadde, sokak, numara) ve ilçeyi yaz.", 422)
    return out


async def request(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, items: list[dict],
                  delivery: str, name: str, phone_e164: str, note: str, intent_id: UUID | None,
                  address: dict | None = None, choice: dict[str, str] | None = None, seen_total: int | None = None,
                  tool: str = "create_order") -> dict:
    """Musterinin siparis istegi (L2). Isletme onaylayana kadar adet en cok 24 saat tutulur. seen_total: alicinin ekranda
    gordugu kargo dahil toplam; fiyat ya da ucret o arada degistiyse siparis olusmaz (7.21 b)."""
    # Adres yalniz teslim sekli gerektiriyorsa alinir; gerekmeyen sipariste gonderilse de saklanmaz (8.7 a)
    needs = bool(((await delivery_kinds(conn)).get(delivery) or {}).get("address"))
    addr = clean_address(address) if needs else None
    if intent_id is not None:
        cur = await conn.execute("SELECT 1 FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
        if not await cur.fetchone():
            intent_id = None
    contact = {"name": " ".join(name.split())[:60], "phone": phone_e164, "note": redact(note.strip())[:280]}
    _check_text(contact["name"])
    _check_text(contact["note"])
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, intent_id=intent_id, verified=verified,
                      actor="user")
    try:
        oid = await run_tool(ctx, tool, {"listing_id": listing_id, "items": items, "delivery": delivery,
                                         "contact": contact, "intent_id": intent_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    await _check_seen(conn, oid, listing_id, choice or {}, seen_total, paid=tool == "start_purchase")
    if addr is not None:
        # Arac kaydindan (events tool_called) bilerek gecmez: adres olay gunlugune ve modele hic girmez
        try:
            await conn.execute("SELECT core.order_address_set(%s, %s, %s, %s)",
                               (oid, seal.seal(json.dumps(addr, ensure_ascii=False), str(oid)), addr["city"], addr["district"]))
        except errors.Error as e:
            raise db_error(e) from e
    return {"ok": True, "order_id": str(oid), "status": "pending"}


async def _check_seen(conn: AsyncConnection, oid: UUID, listing_id: UUID, choice: dict[str, str], seen_total: int | None,
                      *, paid: bool) -> None:
    """Urun ilani yalniz kartla satilir: secenekler tam mi, toplam alicinin gordugu tutar mi. Uymazsa siparis olusmaz."""
    from app.agent import sellers

    cur = await conn.execute("""SELECT o.total_try, n.attributes FROM core.shop_orders o, core.nodes n
                                 WHERE o.id = %s AND n.id = %s AND n.visibility = 'public'""", (oid, listing_id))
    r = await cur.fetchone()
    if r is None:
        return
    if (r["attributes"].get("order") or {}).get("terms") is None:
        return
    if not paid:
        raise FlowError("Bu ürün kartla satın alınıyor. Sayfayı yenile.", 409)
    if seen_total != r["total_try"]:
        raise FlowError("Fiyat ya da kargo ücreti az önce değişti. Sayfayı yenileyip yeni toplama bak.", 409)
    if picks := sellers.check_choice(r["attributes"], choice):
        await conn.execute("SELECT core.order_choice_set(%s, %s)", (oid, Jsonb(picks)))


async def open_address(conn: AsyncConnection, order_id: UUID) -> dict:
    """Siparisin acik adresi. Isletme yalniz onayladiktan sonra gorur ve her acisi musterinin kaydina duser (113)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.order_address_open(%s) AS v", (order_id,))
            v = (await cur.fetchone())["v"]
    except errors.InsufficientPrivilege as e:
        raise FlowError("Adres, siparişi onayladıktan sonra görünür.", 403) from e
    except errors.Error as e:
        raise db_error(e) from e
    if v is None:
        raise FlowError("Bu siparişin adresi silindi.", 410)
    try:
        return {"address": json.loads(seal.unseal(v, str(order_id)))}
    except seal.SealError as e:
        log.error("siparis adresi acilamadi: %s", e)
        raise FlowError("Adres şu an açılamıyor. Alıcıdan iste.", 503) from e


# Kargo, teslim, cayma ve iade (114): eylem -> (cagri, parametre)
_STEPS = {
    "return": ("core.order_return(%s, 'fault', %s)", ("note",)), "withdraw": ("core.order_return(%s, 'withdraw', %s)", ("note",)),
    "shipped": ("core.order_shipped(%s, %s, %s)", ("carrier", "tracking")), "return_reject": ("core.order_return_reject(%s, %s)", ("note",)),
    "return_drop": ("core.order_return_drop(%s)", ()), "return_done": ("core.order_return_done(%s)", ()),
}


async def _step(conn: AsyncConnection, order_id: UUID, action: str, note: str, carrier: str, tracking: str) -> dict:
    sql, args = _STEPS[action]
    given = {"note": redact(" ".join(note.split()))[:280], "carrier": " ".join(carrier.split()), "tracking": "".join(tracking.split())}
    try:
        for v in given.values():
            _check_text(v)
        async with conn.transaction():
            cur = await conn.execute(f"SELECT {sql} AS st", (order_id, *(given[a] for a in args)))
            return {"ok": True, "status": (await cur.fetchone())["st"]}
    except ValueError as e:
        raise FlowError("Notta bağlantı olamaz.", 422) from e
    except errors.UndefinedFunction as e:   # 114 kurulmamis
        raise FlowError("Bu işlem şu an kapalı.", 503) from e
    except errors.Error as e:
        raise db_error(e) from e


async def act(conn: AsyncConnection, owner_id: UUID, order_id: UUID, action: str, *, verified: bool, note: str = "",
              carrier: str = "", tracking: str = "") -> dict:
    """Isletme: accept / decline / fulfill, kargo ve iade; alici: withdraw / return / return_drop; iki taraf: cancel."""
    if action in _STEPS:
        return await _step(conn, order_id, action, note, carrier, tracking)
    tool = {"accept": "accept_order", "decline": "decline_order", "fulfill": "fulfill_order",
            "cancel": "cancel_order"}.get(action)
    if tool is None:
        raise FlowError("geçersiz işlem", 422)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user",
                      user_confirmed=True)  # isletmenin "Onayla" dokunusu (L3 acik onay)
    try:
        st = await run_tool(ctx, tool, {"order_id": order_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "status": st}


def _row(o: dict, me: UUID) -> dict:
    st = o["status"]
    if st == "pending" and o["hold_until"] <= datetime.now(timezone.utc):
        st = "expired"
    mine_business = o["owner_id"] == me
    out = {
        "id": str(o["id"]), "listing_id": str(o["listing_id"]), "business": o.get("business"),
        "items": [{k: i[k] for k in ("name", "qty", "unit", "price_try") if k in i} for i in o["items"]],
        "delivery": {**o["delivery"], "label": DELIVERY_LABELS.get(o["delivery"].get("kind"), "")},
        "total_try": o["total_try"], "status": st, "created_at": o["created_at"].isoformat(),
        "can_cancel": st in ("pending", "accepted"),
    }
    if mine_business:   # ad ve numarayi musteri yalniz isletmeye birakti
        out["contact"] = o["contact"]
        if "ship_days" in (o.get("terms") or {}) and o.get("owner_intent_id"):   # urun ilaninin siparisi: yeri ilanin isi
            out["job_id"] = str(o["owner_intent_id"])
        if s := o.get("supply"):      # katalog urunu (116): tedarikciye iletilecek
            out["supply"] = {"host": s.get("host"), "sent_at": s.get("sent_at"), "can_send": st == "accepted" and not o.get("shipment")}
    _trade(out, o, st, mine_business)
    return out


def _trade(out: dict, o: dict, st: str, mine: bool) -> None:
    """Urun ilaninin siparisi (114): satici ve kosullar, odeme, kargo ve iade. Isletme sayfasinin siparisinde bunlar yok."""
    from app.agent import sellers
    from app.deals import LABELS

    t, ret = o.get("terms") or {}, o.get("return_req")
    if "ship_days" not in t:
        return
    if not mine:
        out["seller"] = {**sellers.facts(t), "terms": sellers.terms_rows(t)}
    if t.get("choice"):
        out["choice"] = ", ".join(f"{c['label']}: {c['value']}" for c in t["choice"])
    if m := o.get("money"):
        out["money"], out["money_label"] = m, LABELS[m]
    if ship := o.get("shipment"):
        out["shipment"] = ship
    out["can_cancel"] = st == "accepted" and (mine or not ship)      # parasi karta doner
    live = st in ("accepted", "fulfilled")
    if mine and st == "accepted" and o["delivery"].get("city"):
        out["can_ship"] = True
    if ret:
        no = "rejected_at" in ret
        out["return"] = {**{k: ret[k] for k in ("kind", "note", "at", "why") if k in ret}, **({"rejected": True} if no else {})}
        if live and mine:
            out["can_finish_return"] = True
            out["can_reject"] = not no
        elif live and not no:
            out["can_drop_return"] = True
    elif live and not mine:
        days = t.get("return_days")
        late = days is not None and st == "fulfilled" and o["decided_at"] < datetime.now(timezone.utc) - timedelta(days=days)
        out["can_return"] = ["return"] if days is None or late else ["withdraw", "return"]


# Listelerde son 30 gun ve bitmemis isler: teslim ya da iade bekleyen, iade suresi suren siparis kaybolmaz
_RECENT = """(o.created_at > now() - interval '30 days' OR o.status = 'accepted'
              OR (o.status IN ('fulfilled', 'returned', 'cancelled') AND o.decided_at > now() - interval '30 days'))"""


async def _source(conn: AsyncConnection) -> str:
    """Siparisler ve kartla odenenin durumu. Kartla satilan ilanin odenmemis siparisi hicbir listede yoktur (114)."""
    cur = await conn.execute("SELECT to_regclass('core.deal_payments') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return "(SELECT x.*, NULL::text AS money FROM core.shop_orders x)"
    return """(SELECT x.*, m.status AS money FROM core.shop_orders x
                LEFT JOIN LATERAL (SELECT p.status FROM core.deal_payments p WHERE p.ref_kind = 'order' AND p.ref_id = x.id
                                      AND p.status IN ('paid', 'refunding', 'refunded', 'review') ORDER BY p.created_at DESC LIMIT 1) m ON true
               WHERE NOT coalesce(x.terms ? 'ship_days', false) OR m.status IS NOT NULL)"""


async def business_orders(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None, limit: int = 50) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(
                f"""SELECT o.*, NULL AS business FROM {await _source(conn)} o
                    WHERE o.owner_id = %s AND (%s::uuid IS NULL OR o.listing_id = %s)
                      AND {_RECENT}
                    ORDER BY (o.status = 'pending' AND o.hold_until > now()) DESC, (o.status = 'accepted') DESC,
                             o.created_at DESC LIMIT %s""", (owner_id, listing_id, listing_id, limit))
            rows = [_row(o, owner_id) for o in await cur.fetchall()]
    except errors.UndefinedTable:   # 012 kurulmamis
        return []
    return await _with_results(conn, await _with_address(conn, rows))


async def job_orders(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, limit: int = 50) -> list[dict]:
    """Bir isin (urun ilaninin) siparisleri. Ilan yeniden yayinlaninca adresi degisir, isi ayni kalir (114)."""
    cur = await conn.execute(
        f"""SELECT o.*, NULL AS business FROM {await _source(conn)} o WHERE o.owner_id = %s AND o.owner_intent_id = %s AND {_RECENT}
             ORDER BY (o.status = 'pending' AND o.hold_until > now()) DESC, (o.return_req IS NOT NULL AND o.status IN ('accepted', 'fulfilled')) DESC,
                      (o.status = 'accepted') DESC, o.created_at DESC LIMIT %s""", (owner_id, intent_id, limit))
    rows = [_row(o, owner_id) for o in await cur.fetchall()]
    if any(r.get("supply") for r in rows):      # katalog siparisi: tedarikciye iletim durumu (121)
        from app.supply import send

        await send.attach(conn, rows)
    return await _with_results(conn, await _with_address(conn, rows))


async def my_orders(conn: AsyncConnection, owner_id: UUID, limit: int = 20) -> list[dict]:
    """Musteri olarak verdigim siparisler (yenisi once)."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                f"""SELECT o.*, (SELECT n.name FROM core.nodes n WHERE n.id = o.listing_id) AS business
                     FROM {await _source(conn)} o
                    WHERE o.customer_id = %s AND {_RECENT}
                    ORDER BY o.created_at DESC LIMIT %s""", (owner_id, limit))
            rows = [_row(o, owner_id) for o in await cur.fetchall()]
    except errors.UndefinedTable:
        return []
    return await _with_results(conn, await _with_address(conn, rows))


async def _with_address(conn: AsyncConnection, rows: list[dict]) -> list[dict]:
    """Adresi hala duran siparisler isaretlenir (adresin kendisi degil). Isletmeye yalniz onaydan sonra acilir."""
    if not rows:
        return rows
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT order_id FROM core.order_addresses WHERE order_id = ANY(%s)",
                                     ([UUID(r["id"]) for r in rows],))
            have = {str(r["order_id"]) for r in await cur.fetchall()}
    except errors.UndefinedTable:   # 113 kurulmamis
        return rows
    for r in rows:
        if r["id"] in have:
            r["address"] = "open" if "contact" not in r or r["status"] not in ("pending", "expired") else "after_accept"
    return rows


async def _with_results(conn: AsyncConnection, rows: list[dict]) -> list[dict]:
    """Sonuc kaydi (056): kaynak rozeti, yeni musteri, teslim cevabi."""
    from app import results
    from app.rooms import work

    found = await results.views(conn, "order", [r["id"] for r in rows])
    for r in rows:
        if (v := found.get(r["id"])) is not None:
            r["result"] = v
    return await work.mark(conn, "order", rows)


def overlay_stock(setup: dict, live_attrs: dict | None) -> dict:
    """Kurulum formuna yayindaki sayfanin guncel stogu (onaylanan siparisler dustu). Form eski sayiyla
    kaydedilip stogu geri yukseltmesin diye."""
    items = {i["name"]: i.get("stock") for i in ((live_attrs or {}).get("order") or {}).get("items", [])}
    if not items:
        return setup
    out = []
    for s in setup.get("services", []):
        s = dict(s)
        if s.get("variants"):
            s["variants"] = [{**v, **({"stock": items[f"{s['name']} · {v['name']}"]}
                                     if items.get(f"{s['name']} · {v['name']}") is not None else {})}
                             for v in s["variants"]]
        elif items.get(s["name"]) is not None:
            s["stock"] = items[s["name"]]
        out.append(s)
    return {**setup, "services": out}
