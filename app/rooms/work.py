"""Islemin icinden yazisma (115): siparisin, randevunun ve kiralamanin iki tarafi ayni konusmayi acar. 147: kazanan teklif (deal) ve
ilana ilgi (interest) de boyledir; bu ikisinde numara, e-posta ve baglanti gecmez (`leaks`), iletisim ve kayit sitede kalir.
deal konusmasinda is de yurur: kosul onerisi ve cevabi (`offer`, `answer`), adim onayi (`step`), siranin kimde oldugu.

Oda = (kaydin turu, kaydin kimligi); ayrica acilmaz ve iki tarafin da hesabi vardir, baglanti gerekmez. Mesaj kurallari
is sohbetiyle aynidir (app/rooms: scan, uyari seridi); numara burada zaten islemin parcasidir, yeniden sorulmaz.
Kaydin adimlari (odendi, kargoda, iade, onaylandi) konusmada satir olarak durur ve kaydin kendisinden okunur."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from pydantic import BaseModel, ConfigDict, Field

from app.rooms import MessageIn, ReportIn, RoomError, _one, leaks, reader_warning, scan

Kind = Literal["order", "booking", "deal", "interest"]
IST = ZoneInfo("Europe/Istanbul")
PAID = ("Bu siparişin parası kartla ödendi. Bu konuşmada senden ayrıca ödeme ya da kapora istenirse gönderme, "
        "“Şikâyet et” ile bize bildir.")
INSIDE = ("deal", "interest")      # numara paylasilmaz
STAYS = ("Gönderilmedi: numara, e-posta ve bağlantı bu konuşmadan geçmez. Burada yazışınca kimin ne söylediği kayıtlı kalır, "
         "anlaşmazlıkta kanıtın olur.")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OfferIn(_In):
    terms: dict[str, str | int] = Field(min_length=1, max_length=6)


class AnswerIn(_In):
    offer: UUID
    yes: bool


class FailIn(_In):
    why: str = Field(pattern=r"^[a-z][a-z0-9_]{1,29}$")


class ShareIn(_In):
    kurus: int = Field(ge=1)


class StepIn(_In):
    step: str = Field(pattern=r"^[a-z][a-z0-9_]{1,29}$")


async def _record(conn: AsyncConnection, kind: str, ref: UUID) -> dict:
    """Taraflardan birinin gordugu kayit (RLS)."""
    if kind in INSIDE:
        cur = await conn.execute(f"SELECT core.{kind}_record(%s) AS x", (ref,))
        r = await cur.fetchone()
        if not r or not r["x"]:
            raise RoomError("Konuşma bulunamadı.", 404)
        return r["x"]
    table = {"order": "core.shop_orders", "booking": "core.bookings"}[kind]
    cur = await conn.execute(f"SELECT to_jsonb(x) - 'contact' AS x, now() > hold_until AS late FROM {table} x WHERE id = %s", (ref,))
    r = await cur.fetchone()
    if r is None:
        raise RoomError("Konuşma bulunamadı.", 404)
    return {**r["x"], "late": r["late"]}


def _lines(kind: str, r: dict) -> list[tuple[str | None, str]]:
    """Kaydin adimlari: (zaman, metin). Metin iki tarafa da aynidir."""
    if kind == "interest":
        return [(r["at"], f"“{r['title']}” ilanıyla ilgilenildi" + (f": “{r['note']}”" if r.get("note") else "."))]
    if kind == "deal":
        return _deal_lines(r)
    st, ended = r["status"], r.get("decided_at")
    if kind == "booking":
        what = "Kiralama" if r.get("kind") == "rental" else "Randevu"
        return [(r["created_at"], f"{what} istendi."),
                (ended, {"confirmed": f"{what} onaylandı.", "declined": f"{what} isteği reddedildi.", "cancelled": f"{what} iptal edildi."}.get(st, ""))]
    paid, ship, ret = "ship_days" in (r.get("terms") or {}), r.get("shipment"), r.get("return_req")
    return [(r["created_at"], "Sipariş kartla ödendi." if paid else "Sipariş istendi."),
            (ended if not paid else None, "Sipariş onaylandı." if st == "accepted" else ""),
            (ship and ship.get("at"), f"Kargoya verildi: {ship['carrier']}, takip no {ship['no']}." if ship else ""),
            (ret and ret.get("at"), "Alıcı iade istedi." if ret else ""),
            (ret and ret.get("rejected_at"), f"Satıcı iadeyi reddetti: {ret.get('why')}" if ret else ""),
            (ended, {"fulfilled": "Teslim edildi.", "returned": "İade tamamlandı.", "cancelled": "Sipariş iptal edildi.",
                     "declined": "Sipariş isteği reddedildi."}.get(st, ""))]


def _deal_lines(r: dict) -> list[tuple[str | None, str]]:
    """Anlasmanin kaydi: kazanma, oneriler, cevaplar, onaylar, kapanis. Kim yaptigi iki tarafa da ayni sozcukle yazar."""
    from app.agent import bidding

    who = {"requester": bidding.words(r)["Owner"], "provider": "Kazanan"}
    label = {s["id"]: s["label"] for s in (r.get("steps") or {}).get("steps") or []}
    out = [(r.get("won_at"), f"{bidding.tl(r['amount'])} ile kazanan belli oldu.")]
    for x in r.get("log") or []:
        if x.get("claim"):
            out.append((x["at"], f"{who[x['side']]}: “{x['claim']}”." if x["kind"] == "deal_offer" else f"{who[x['side']]} {'bunu doğruladı' if x['yes'] else 'buna katılmadı'}."))
            continue
        out.append((x["at"], f"{who[x['side']]} önerdi: {bidding._said(bidding.term_lines(r.get('agree'), x['terms']))}." if x["kind"] == "deal_offer"
                    else f"{who[x['side']]} öneriyi {'kabul etti' if x['yes'] else 'kabul etmedi'}."))
    out += [(x["at"], f"{who[x['side']]} onayladı: {label.get(x['step'], x['step'])}.") for x in r.get("done") or []]
    end = {"sold": "İş tamamlandı.", "dropped": "Bu anlaşma tamamlanmadı."}.get(r["status"], "")
    if f := r.get("fail"):
        end = f"İş kapandı: “{f['label']}”." + {"split": " Tarafların sözleri çelişti.", "silent": " Karşı taraf cevap vermedi.", "open": " Söze cevap verilmedi."}.get(f["how"], "")
        return [*out, (f["at"], end)]
    if r.get("lapsed"):
        end = {"confirm": "Öteki taraf cevap vermedi; iş, onaylayan tarafın sözüyle kapandı.", "reply": "Kazanan hiç cevap vermediği için anlaşma düştü."}.get(
            r["lapsed"], "Sonucu iki taraf da bildirmedi; iş kapandı.")
    return [*out, (r.get("decided_at"), end)]


def _about(kind: str, r: dict) -> str:
    """Konusmanin neyle ilgili oldugu: tek satir."""
    if kind in INSIDE:
        return r["title"]
    if kind == "order":
        from app.agent.orders import qty_text

        parts = [", ".join(qty_text(i) for i in r["items"])]
        return " · ".join(parts + ([f"{r['total_try']:,} TL".replace(",", ".")] if r.get("total_try") else []))
    at = datetime.fromisoformat(r["starts_at"]).astimezone(IST)
    return " + ".join(s["name"] for s in r["services"]) + " · " + at.strftime("%d.%m.%Y" if r.get("kind") == "rental" else "%d.%m.%Y %H:%M")


def _chips(kind: str, r: dict, side: str, said: str) -> list[dict]:
    """Hazir cevaplar kuraldir; dokununca kutuya yazilir, gonderen kisidir."""
    mine = side == "provider"
    if kind == "interest":
        out = ["Hâlâ duruyor, ne öğrenmek istersin?"] if mine else ["Hâlâ geçerli mi?"]
    elif kind == "deal":
        sells = mine if r["best"] == "low" else not mine      # veren taraf: ters ihalede kazanan, acik artirmada ilan sahibi
        why = (r.get("turn") or {}).get("why")
        out = ["Yola çıktım.", "Biraz gecikeceğim."] if why in ("wait", "done") else \
            ["Merhaba, ne zaman uygunsun?", "Nereye teslim edeyim?" if sells else "Ne zaman verebilirsin?"]
    elif kind == "booking":
        out = ["Biraz gecikeceğim.", "Görüşmek üzere."] if mine else ["Biraz gecikeceğim.", "Yeri tarif eder misin?"]
    elif r.get("return_req"):
        out = ["İaden bana ulaşınca hemen tamamlayacağım."] if mine else ["İadeyi hangi kargoyla göndereyim?"]
    elif r["status"] in ("pending", "accepted") and not r.get("shipment"):
        sent = "city" in (r.get("delivery") or {})
        out = ["Siparişini hazırlıyorum."] + (["Bugün kargoya veriyorum."] if sent else ["Hazır, gelip alabilirsin."]) if mine \
            else ["Ne zaman kargoya verilir?" if sent else "Ne zaman hazır olur?"]
    else:
        out = ["Ürün eline ulaştı mı?"] if mine else ["Ürünle ilgili bir sorum var."]
    return [{"text": t} for t in out if t.lower() not in said]


async def view(conn: AsyncConnection, kind: Kind, ref: UUID) -> dict:
    r = await _one(conn, "SELECT core.work_room_view(%s, %s) AS r", (kind, ref))
    rec = await _record(conn, kind, ref)
    msgs = r["items"]
    paid = kind == "order" and "ship_days" in (rec.get("terms") or {})
    for it in msgs:
        flags = it.pop("flags", None) or []
        if paid and r["side"] == "requester" and {"iban", "prepay"} & set(flags):
            it["warn"] = PAID
        elif w := reader_warning([f for f in flags if f in ("iban", "prepay", "link")]):
            it["warn"] = w
    lines = [{"type": "record", "at": at, "text": t} for at, t in _lines(kind, rec) if at and t]
    said = " ".join(m["text"] for m in msgs).lower()
    more = {"deal": await _deal(conn, rec, r["side"])} if kind == "deal" else {}
    return {"room": {**more, **{k: v for k, v in r.items() if v is not None}, "closed": not r["open"] and not r["blocked"], "about": _about(kind, rec),
                     "items": sorted([*lines, *msgs], key=lambda i: _at(i["at"]))},
            "chips": _chips(kind, rec, r["side"], said) if r["open"] else []}


def _at(v: str) -> float:
    return datetime.fromisoformat(v).timestamp()


async def _deal(conn: AsyncConnection, rec: dict, side: str) -> dict:
    """Konusmanin ustundeki anlasma: siradaki adim, iki onayli kosullar, bekleyen oneri, onay dugmesi."""
    from app.agent import bidding

    v = await bidding.view(conn, UUID(rec["listing_id"])) or {}
    talk, steps = v.get("talk") or {}, rec.get("steps") or {}
    cur = next((s for s in steps.get("steps") or [] if s["id"] == steps.get("current")), None)
    live = rec["status"] == "won" and bool(talk.get("turn"))
    o = talk.get("offer") if live else None
    due = await bidding.share_ask(conn, v) if live else None
    return {**({"share": due} if due else {"paid": p} if (p := bidding.share_said(v)) else {}),
            "say": bidding.deal_say(v) if live else "", "agreed": bidding.term_lines(v.get("agree"), talk.get("agreed")),
            **({"fields": v.get("agree") or [], "fails": talk.get("fails") or [], "split": bool(talk.get("split"))} if live else {}),
            **({"offer": {"id": o["id"], "mine": o["side"] == side, **({"claim": o["claim"]} if o.get("claim") else {}), "lines": bidding.term_lines(v.get("agree"), o["terms"])}} if o else {}),
            **({"step": {"id": cur["id"], "label": cur["label"], "now": talk["turn"]["why"] in ("done", "confirm")}} if live and not due and cur and not cur[side] and cur["confirm"] in ("both", "self" if side == "requester" else "counterpart") else {})}


async def _seen(conn: AsyncConnection, me: UUID, ref: UUID) -> None:
    """Kisi adimi kendisi atti: ayni durum ona haber olmaz."""
    from app.agent import bidding

    rec = await _record(conn, "deal", ref)
    await bidding.mark(conn, me, UUID(rec["listing_id"]))


async def offer(conn: AsyncConnection, me: UUID, ref: UUID, body: OfferIn) -> dict:
    """Kosul onerisi: gun, yer, tutar, sart (islem kaydindaki liste). Oteki kabul edene kadar baglamaz."""
    if any(leaks(x) for x in body.terms.values() if isinstance(x, str) and not _is_time(x)):
        raise RoomError(STAYS, 422)
    await _one(conn, "SELECT core.deal_offer(%s, %s) AS r", (ref, Jsonb(body.terms)))
    await _seen(conn, me, ref)
    return await view(conn, "deal", ref)


def _is_time(v: str) -> bool:
    try:
        return bool(datetime.fromisoformat(v))
    except ValueError:
        return False


async def answer(conn: AsyncConnection, me: UUID, ref: UUID, body: AnswerIn) -> dict:
    await _one(conn, "SELECT core.deal_answer(%s, %s, %s) AS r", (ref, body.offer, body.yes))
    await _seen(conn, me, ref)
    return await view(conn, "deal", ref)


async def fail(conn: AsyncConnection, me: UUID, ref: UUID, body: FailIn) -> dict:
    """"Olmadi" sozu (148): sebep islem kaydindaki listeden; oteki dogru, oyle degil ya da yeni gun der (`answer`, `offer`)."""
    await _one(conn, "SELECT core.deal_claim(%s, %s) AS r", (ref, body.why))
    await _seen(conn, me, ref)
    return await view(conn, "deal", ref)


async def share(conn: AsyncConnection, me: UUID, ref: UUID, body: ShareIn) -> dict:
    """Islem ucretindeki payini ayirir (149); ilk sozden once gerekir. kurus: ekranda gordugu tutar."""
    await _one(conn, "SELECT core.deal_share(%s, %s) AS r", (ref, body.kurus))
    return await view(conn, "deal", ref)


async def part(conn: AsyncConnection, me: UUID, ref: UUID) -> dict:
    """Sozleri celisenler isi anlasmazlikla kapatir: kimsenin kaydina gecmez."""
    await _one(conn, "SELECT core.deal_part(%s) AS r", (ref,))
    await _seen(conn, me, ref)
    return await view(conn, "deal", ref)


async def step(conn: AsyncConnection, me: UUID, ref: UUID, body: StepIn, *, verified: bool) -> dict:
    """Siradaki adimi konusmadan onaylar; ikisi de onaylayinca is kapanir."""
    from app.agent import bidding, outcomes
    from app.agent.flow import FlowError

    rec = await _record(conn, "deal", ref)
    try:
        if rec.get("intent_id"):
            await outcomes.step_confirm(conn, me, UUID(rec["intent_id"]), body.step)
        else:
            await bidding.confirm(conn, me, verified=verified, listing_id=UUID(rec["listing_id"]), step=body.step, decision="confirm")
    except (FlowError, outcomes.OutcomeError) as e:
        raise RoomError(str(e), getattr(e, "status", 409)) from e
    return await view(conn, "deal", ref)


async def post(conn: AsyncConnection, kind: Kind, ref: UUID, body: MessageIn) -> dict:
    if kind in INSIDE and leaks(body.text):
        raise RoomError(STAYS, 422)
    await _one(conn, "SELECT core.work_room_post(%s, %s, %s, %s) AS r", (kind, ref, body.text, Jsonb(scan(body.text))))
    return await view(conn, kind, ref)


async def report(conn: AsyncConnection, kind: Kind, ref: UUID, body: ReportIn) -> dict:
    return {"ok": True, "id": str(await _one(conn, "SELECT core.work_room_report(%s, %s, %s, %s) AS r", (kind, ref, body.reason, body.note)))}


async def mark(conn: AsyncConnection, kind: Kind, rows: list[dict]) -> list[dict]:
    """Liste satirlarina `unread`: konusmasi olan kayitta sayi (0 da olur). 115 kurulmamissa hicbirinde yoktur."""
    if rows:
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT * FROM core.work_room_counts(%s, %s)", (kind, [UUID(r["id"]) for r in rows]))
                n = {str(x["ref"]): x["unread"] for x in await cur.fetchall()}
        except errors.UndefinedFunction:
            return rows
        for r in rows:
            if r["id"] in n:
                r["unread"] = n[r["id"]]
    return rows


async def inbox(conn: AsyncConnection) -> list[dict]:
    """Okunmamis konusmalarim, yenisi once."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT kind, ref::text AS ref, name, unread, last_text FROM core.work_room_inbox()")
            return [dict(r) for r in await cur.fetchall()]
    except errors.UndefinedFunction:
        return []
