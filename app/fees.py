"""Islemin ucretli adimi (072): sozlukte `price` tasiyan adim (or. ilan yayinlanmadan once "İlan ücretini öde").

Hangi islemin ucretli oldugu ve hangi fiyat kaleminden alinacagi action_schema'dadir (db/seed/actions.json); tutar
fiyat sozlugundedir ve iki finans yoneticisi acar (055, 069, 070). Kod ne islem adi ne tutar bilir.
- Fiyat acik degilse (ya da bu tur icin yoksa) adim gorunur ama ucretsizdir.
- Kredi yetiyorsa ucret yayinla ayni islemde (transaction) krediden duser: odenip yayinlanmamis ya da yayinlanip
  odenmemis kayit olmaz. Yetmiyorsa paket gerekmez: yalniz bu ucret kartla ya da havaleyle odenir ve odeme gelince
  ilan ayni islemde yayina girer (076: order(), app/agent/match.py prepare_payment).
- Kuralda `free_first` varsa (090) hesabin bu kalemden ilk X ucreti alinmaz: kullanilan hak cekirdekte sayilir
  (core.fee_waive) ve odenen ucret gibi ayni sureyi kapsar.
- Odenen sure icinde kaldirip yeniden yayinlamak ucretsizdir.
- Isletme sayfasinda iki kalem vardir (082): sayfanin yayini ve sayfadaki form (randevu, kiralama). Formun adimi `opens`
  tasir (actions.opening_step): odenmeden sayfa yayina girer, form kapali durur (app/agent/booking.py).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection

from app import actions, catalog, credit
from app.agent.flow import FlowError
from app.cashbook import tl
from app.payments import settings as pay_settings
from app.places.tr import tr_lower

CLOSED_NOTE = "Bu meslekten ücret almıyoruz."      # turun kisiti (106)
FREE_NOTE = "Şu an ücretsiz; bu adımda ödeme alınmaz."


def basis(constraints: dict | None) -> dict:
    c = constraints or {}
    return {"type_key": c.get("type") or (c.get("booking") or c.get("booking_draft") or {}).get("business_type")}


def words(kind: str | None, step: dict) -> dict:
    """Odemenin ekranda anlatilan sonucu: ilan, sayfa ya da sayfadaki form."""
    if step.get("opens"):
        name = tr_lower(step.get("short") or "form")
        return {"then": f"{name} sayfanda açılır", "done": f"{name[:1].upper()}{name[1:]} sayfanda açık.", "once": "form açılınca",
                "retry": "formu kredinle açabilirsin",
                "verb": "aç", "go": "Sayfama git"}
    if actions.is_setup(kind):
        return {"then": "sayfan yayına girer", "done": "Sayfan yayında.", "once": "sayfa yayına girince",
                "retry": "sayfanı kredinle yayınlayabilirsin", "verb": "yayınla", "go": "Sayfama git"}
    return {"then": "ilanın yayına girer", "done": "İlanın yayında.", "once": "ilan yayına girince",
            "retry": "ilanını kredinle yayınlayabilirsin", "verb": "yayınla", "go": "İlanıma git"}


def words_for(price_key: str | None) -> dict:
    kind, step = actions.priced_step(price_key) or (None, {})
    return words(kind, step)


async def open_rules(conn: AsyncConnection) -> dict[str, dict]:
    """Satisa acik fiyat kalemleri ve kurallari. Kredi defteri kurulu degilse bos."""
    cur = await conn.execute("SELECT to_regprocedure('core.credit_prices()') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return {}
    cur = await conn.execute("SELECT price_key, rule FROM core.credit_prices()")
    return {r["price_key"]: r["rule"] for r in await cur.fetchall()}


async def _waivers(conn: AsyncConnection, price_key: str, intent_id: UUID | None = None) -> list[datetime]:
    """Hesabin bu kalemde kullandigi ucretsiz haklarin zamani, yeniden eskiye. intent_id: yalniz bu is icin, paketten
    gelen haklar (091) dahil; verilmezse yalniz herkese verilen ucretsiz hak (090)."""
    cur = await conn.execute("SELECT to_regclass('core.fee_waivers') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return []
    cur = await conn.execute(
        """SELECT created_at FROM core.fee_waivers w
            WHERE owner_id = core.current_owner() AND price_key = %s
              AND CASE WHEN %s::uuid IS NULL THEN to_jsonb(w) ->> 'grant_id' IS NULL ELSE intent_id = %s END
            ORDER BY created_at DESC""", (price_key, intent_id, intent_id))
    return [r["created_at"] for r in await cur.fetchall()]


async def package_rights(conn: AsyncConnection, price_key: str, b: dict) -> tuple[int, int | None]:
    """Bu yayinda kullanilabilecek paket hakki (091, 092) ve kalan haklarin en yuksek fiyat siniri (yoksa None)."""
    cur = await conn.execute("""SELECT to_regprocedure('core.fee_rights_for(text, jsonb)') IS NOT NULL AS ok,
                                       to_regprocedure('core.fee_rights()') IS NOT NULL AS old""")
    have = await cur.fetchone()
    if have["ok"]:
        cur = await conn.execute("SELECT * FROM core.fee_rights_for(%s, %s::jsonb)", (price_key, json.dumps(b)))
        r = await cur.fetchone()
        return r["kalan"], r["limit_kurus"]
    if have["old"]:      # 092 kurulu degil: hak her turde gecer
        cur = await conn.execute("SELECT coalesce(sum(kalan), 0)::int AS n FROM core.fee_rights() WHERE price_key = %s", (price_key,))
        return (await cur.fetchone())["n"], None
    return 0, None


def package_note(left: int) -> str:
    return f"Paketindeki haktan kullanılır, ödeme alınmaz ({left} hakkın var)."


def limit_note(limit: int, amount: str) -> str:
    return f"Paketindeki hak, ücreti {tl(limit)}'ye kadar olan yayınlarda geçer; bu yayının ücreti {amount}."


def free_note(first: int, left: int) -> str:
    return f"Ücretsiz hakkından kullanılır, ödeme alınmaz ({first} haktan {first - left + 1}. kullanım)."


async def quote(conn: AsyncConnection, kind: str | None, constraints: dict | None, step: dict | None = None) -> dict | None:
    """Ucretli adim ve tutari: {"label", "price_key", "amount_kurus"|None, "amount", "words"}; adim yoksa None.
    step verilmezse yayindan onceki ucret adimi. Tutar yoksa neden ucretsiz oldugu `note`tadir; `priced`: kalemin bu tur
    icin fiyati acik, `free_left`: tutar yerine hesabin kalan ucretsiz hakki (090) ya da paket hakki (091) kullanilir."""
    s = step or actions.paid_step(kind)
    if s is None:
        return None
    out = {"label": s.get("label") or "Ücreti öde", "short": s.get("short") or "Ücret", "price_key": s["price"], "amount_kurus": None,
           "amount": None, "words": words(kind, s), "note": FREE_NOTE, "priced": False}
    key = basis(constraints)["type_key"]
    await catalog.fetch(conn, key)
    if "fee" in catalog.closed_in(key):
        return out | {"note": CLOSED_NOTE}
    rule = (await open_rules(conn)).get(s["price"])
    if rule is not None:
        try:
            q = await credit.quote(conn, s["price"], basis(constraints))
        except FlowError:      # bu tur icin fiyat yok: ucretsiz
            return out
        out["priced"] = True
        first = int(rule.get("free_first") or 0)
        left = first - len(await _waivers(conn, s["price"])) if first else 0
        if left > 0:
            return out | {"free_first": first, "free_left": left, "note": free_note(first, left)}
        left, limit = await package_rights(conn, s["price"], basis(constraints))
        if left:
            return out | {"free_left": left, "note": package_note(left)}
        out |= {"amount_kurus": q["amount_kurus"], "amount": q["amount"], "note": None}
        if limit:
            out["limit_note"] = limit_note(limit, q["amount"])
    return out


async def _payments(conn: AsyncConnection, intent_id: UUID, price_key: str) -> list[datetime]:
    """Bu is icin alinmis (iade edilmemis) ucretlerin zamani, yeniden eskiye."""
    cur = await conn.execute(
        """SELECT op_id, min(created_at) AS at,
                  EXISTS (SELECT 1 FROM core.credit_ledger r WHERE r.ref_op_id = l.op_id AND r.entry_kind = 'refund') AS back
             FROM core.credit_ledger l
            WHERE owner_id = core.current_owner() AND entry_kind = 'spend' AND intent_id = %s AND price_key = %s
            GROUP BY op_id ORDER BY 2 DESC""", (intent_id, price_key))
    return [r["at"] for r in await cur.fetchall() if not r["back"]]


async def _count(conn: AsyncConnection, intent_id: UUID, price_key: str) -> int:
    cur = await conn.execute(
        """SELECT count(DISTINCT op_id) AS n FROM core.credit_ledger
            WHERE owner_id = core.current_owner() AND entry_kind = 'spend' AND intent_id = %s AND price_key = %s""",
        (intent_id, price_key))
    return int((await cur.fetchone())["n"])


async def _waiting(conn: AsyncConnection, intent_id: UUID, price_key: str) -> dict | None:
    """Bu isin ucreti icin acilmis, parasi beklenen havale siparisi."""
    from app.credit import transfer
    cur = await conn.execute(
        """SELECT merchant_oid FROM core.payments
            WHERE owner_id = core.current_owner() AND psp = 'havale' AND status = 'created' AND expires_at > now()
              AND spend ->> 'ref_id' = %s AND spend ->> 'price_key' = %s
            ORDER BY payer_sent_at DESC NULLS LAST, created_at DESC LIMIT 1""", (str(intent_id), price_key))
    r = await cur.fetchone()
    return {"merchant_oid": r["merchant_oid"], "transfer": await transfer.details(conn, r["merchant_oid"])} if r else None


async def waiting_for(conn: AsyncConnection, intent_ids: list) -> set[str]:
    """Ucreti icin havale beklenen isler (is listesinin durum satiri)."""
    cur = await conn.execute(
        """SELECT DISTINCT spend ->> 'ref_id' AS id FROM core.payments
            WHERE owner_id = core.current_owner() AND psp = 'havale' AND status = 'created' AND expires_at > now()
              AND spend ->> 'ref_id' = ANY(%s)""", ([str(i) for i in intent_ids],))
    return {r["id"] for r in await cur.fetchall()}


def check_payable(f: dict | None, expected_kurus: int) -> None:
    """Ucret dogrudan odenebilir mi: gerekli, kredi yetmiyor ve kullanicinin gordugu tutar guncel."""
    if f is None or f["state"] != "due":
        raise FlowError("Şu an ücret gerekmiyor. İşine dönüp devam edebilirsin.", 409)
    if f["enough"]:
        raise FlowError("Kredin bu ücrete yetiyor. İşine dönüp kredinle ödeyebilirsin.", 409)
    if f["amount_kurus"] != expected_kurus:
        raise FlowError("Fiyat değişti. Güncel tutarı görüp yeniden onayla.", 409)


async def order(conn: AsyncConnection, q: dict, intent_id: UUID, constraints: dict | None) -> dict:
    """Ucretin dogrudan odenmesi icin core.payment_start'in p_spend'i: odeme gelince bu ucret duser, ilan yayina girer.
    Anahtar settle() ile aynidir: ayni ucret hem krediden hem odemeden iki kez alinmaz (fazla gelen kredi olarak kalir)."""
    return {"price_key": q["price_key"], "expected_kurus": q["amount_kurus"], "ref_kind": "intent", "ref_id": str(intent_id),
            "basis": basis(constraints), "publish": True,
            "key": f"step:{q['price_key']}:{intent_id}:{await _count(conn, intent_id, q['price_key'])}"}


async def view(conn: AsyncConnection, kind: str | None, intent_id: UUID, constraints: dict | None,
               days: int, step: dict | None = None, *, renew: bool = False) -> dict | None:
    """Yayin kartindaki ucret adimi. state: free | paid | due. renew: sure uzatma, odenmis sure yeni sureyi karsilamaz."""
    q = await quote(conn, kind, constraints, step)
    if q is None:
        return None
    if not q["priced"]:
        return {**q, "state": "free"}
    paid = [] if renew else await _payments(conn, intent_id, q["price_key"])
    free = [] if renew else await _waivers(conn, q["price_key"], intent_id)
    last = max([*paid[:1], *free[:1]], default=None)
    if last and (until := last + timedelta(days=days)) > datetime.now(timezone.utc):
        return {**q, "state": "paid", "paid_until": until.isoformat(), "waived": last in free[:1]}
    if q["amount_kurus"] is None:
        return {**q, "state": "free"}
    b = (await credit._one(conn, "SELECT core.credit_balance() AS b"))["b"]
    have = int(b["available_kurus"] or 0)
    short = max(0, q["amount_kurus"] - have)
    return {**q, "state": "due", "days": days, "available": tl(have), "available_kurus": have, "enough": short == 0,
            "topup_open": bool(b["topup_open"]), "payment_ready": (await pay_settings.load(conn)).ready,
            "waiting": await _waiting(conn, intent_id, q["price_key"])}


async def settle(conn: AsyncConnection, kind: str | None, intent_id: UUID, constraints: dict | None, days: int,
                 expected_kurus: int | None, step: dict | None = None, *, renew: bool = False) -> datetime | None:
    """Yayindan hemen once: gerekiyorsa ucreti alir ya da ucretsiz hakki kullanir. Donus: odenen surenin sonu (kalemin
    fiyati acik degilse None). Kullanici tutari gormeden (expected_kurus) ucret alinmaz."""
    v = await view(conn, kind, intent_id, constraints, days, step, renew=renew)
    if v is None:
        return None
    if v["state"] == "free":
        if not v.get("free_left"):
            return None
        r = await credit._one(conn, "SELECT core.fee_waive(%s, %s, %s, %s::jsonb) AS nth",
                              (v["price_key"], intent_id, 0 if renew else days, json.dumps(basis(constraints))))
        if r["nth"] is None:      # son hak ayni anda baska bir yayinda kullanildi
            raise FlowError("Ücretsiz hakkın bu arada doldu. Sayfayı yenileyip güncel tutarı gör.", 409)
        return datetime.now(timezone.utc) + timedelta(days=days)
    if v["state"] == "paid":
        return datetime.fromisoformat(v["paid_until"])
    if expected_kurus is None:
        raise FlowError(f"Yayından önce ücret adımı var: {v['amount']}. Tutarı görüp onayla.", 402)
    await credit.charge(conn, price_key=v["price_key"], expected_kurus=expected_kurus, ref_kind="intent", ref_id=intent_id,
                        key=f"step:{v['price_key']}:{intent_id}:{await _count(conn, intent_id, v['price_key'])}",
                        intent_id=intent_id, basis=basis(constraints))
    return datetime.now(timezone.utc) + timedelta(days=days)


def summary_row(q: dict | None) -> dict | None:
    """Ozet kartindaki satir: ucret onaydan once gorunur."""
    if q is None:
        return None
    return {"id": "fee", "label": q["short"], "value": (
        f"{q['amount']}, yayından hemen önce ödenir" if q["amount"] else q["note"]), "shared": False}
