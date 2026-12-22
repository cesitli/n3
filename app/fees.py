"""Islemin ucretli adimi (072): sozlukte `price` tasiyan adim (or. ilan yayinlanmadan once "İlan ücretini öde").

Hangi islemin ucretli oldugu ve hangi fiyat kaleminden alinacagi action_schema'dadir (db/seed/actions.json); tutar
fiyat sozlugundedir ve iki finans yoneticisi acar (055, 069, 070). Kod ne islem adi ne tutar bilir.
- Fiyat acik degilse (ya da bu tur icin yoksa) adim gorunur ama ucretsizdir.
- Kredi yetiyorsa ucret yayinla ayni islemde (transaction) krediden duser: odenip yayinlanmamis ya da yayinlanip
  odenmemis kayit olmaz. Yetmiyorsa paket gerekmez: yalniz bu ucret kartla ya da havaleyle odenir ve odeme gelince
  ilan ayni islemde yayina girer (076: order(), app/agent/match.py prepare_payment).
- Odenen sure icinde kaldirip yeniden yayinlamak ucretsizdir.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection

from app import actions, credit
from app.agent.flow import FlowError
from app.cashbook import tl
from app.payments import settings as pay_settings

FREE_NOTE = "Şu an ücretsiz; bu adımda ödeme alınmaz."


def basis(constraints: dict | None) -> dict:
    return {"type_key": (constraints or {}).get("type")}


async def open_keys(conn: AsyncConnection) -> set[str]:
    """Satisa acik fiyat kalemleri. Kredi defteri kurulu degilse bos."""
    cur = await conn.execute("SELECT to_regprocedure('core.credit_prices()') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return set()
    cur = await conn.execute("SELECT price_key FROM core.credit_prices()")
    return {r["price_key"] for r in await cur.fetchall()}


async def quote(conn: AsyncConnection, kind: str | None, constraints: dict | None) -> dict | None:
    """Ucretli adim ve tutari: {"label", "price_key", "amount_kurus"|None, "amount"}; adim yoksa None."""
    s = actions.paid_step(kind)
    if s is None:
        return None
    out = {"label": s.get("label") or "Ücreti öde", "short": s.get("short") or "Ücret", "price_key": s["price"], "amount_kurus": None, "amount": None}
    if s["price"] in await open_keys(conn):
        try:
            q = await credit.quote(conn, s["price"], basis(constraints))
            out |= {"amount_kurus": q["amount_kurus"], "amount": q["amount"]}
        except FlowError:      # bu tur icin fiyat yok: ucretsiz
            pass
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


async def _waiting(conn: AsyncConnection, intent_id: UUID) -> dict | None:
    """Bu isin ucreti icin acilmis, parasi beklenen havale siparisi."""
    from app.credit import transfer
    cur = await conn.execute(
        """SELECT merchant_oid FROM core.payments
            WHERE owner_id = core.current_owner() AND psp = 'havale' AND status = 'created' AND expires_at > now()
              AND spend ->> 'ref_id' = %s ORDER BY payer_sent_at DESC NULLS LAST, created_at DESC LIMIT 1""", (str(intent_id),))
    r = await cur.fetchone()
    return {"merchant_oid": r["merchant_oid"], "transfer": await transfer.details(conn, r["merchant_oid"])} if r else None


async def waiting_for(conn: AsyncConnection, intent_ids: list) -> set[str]:
    """Ucreti icin havale beklenen isler (is listesinin durum satiri)."""
    cur = await conn.execute(
        """SELECT DISTINCT spend ->> 'ref_id' AS id FROM core.payments
            WHERE owner_id = core.current_owner() AND psp = 'havale' AND status = 'created' AND expires_at > now()
              AND spend ->> 'ref_id' = ANY(%s)""", ([str(i) for i in intent_ids],))
    return {r["id"] for r in await cur.fetchall()}


async def order(conn: AsyncConnection, q: dict, intent_id: UUID, constraints: dict | None) -> dict:
    """Ucretin dogrudan odenmesi icin core.payment_start'in p_spend'i: odeme gelince bu ucret duser, ilan yayina girer.
    Anahtar settle() ile aynidir: ayni ucret hem krediden hem odemeden iki kez alinmaz (fazla gelen kredi olarak kalir)."""
    return {"price_key": q["price_key"], "expected_kurus": q["amount_kurus"], "ref_kind": "intent", "ref_id": str(intent_id),
            "basis": basis(constraints), "publish": True,
            "key": f"step:{q['price_key']}:{intent_id}:{await _count(conn, intent_id, q['price_key'])}"}


async def view(conn: AsyncConnection, kind: str | None, intent_id: UUID, constraints: dict | None,
               days: int) -> dict | None:
    """Yayin kartindaki ucret adimi. state: free | paid | due."""
    q = await quote(conn, kind, constraints)
    if q is None:
        return None
    if q["amount_kurus"] is None:
        return {**q, "state": "free", "note": FREE_NOTE}
    paid = await _payments(conn, intent_id, q["price_key"])
    if paid and (until := paid[0] + timedelta(days=days)) > datetime.now(timezone.utc):
        return {**q, "state": "paid", "paid_until": until.isoformat()}
    b = (await credit._one(conn, "SELECT core.credit_balance() AS b"))["b"]
    have = int(b["available_kurus"] or 0)
    short = max(0, q["amount_kurus"] - have)
    return {**q, "state": "due", "days": days, "available": tl(have), "enough": short == 0,
            "topup_open": bool(b["topup_open"]), "payment_ready": (await pay_settings.load(conn)).ready,
            "waiting": await _waiting(conn, intent_id)}


async def settle(conn: AsyncConnection, kind: str | None, intent_id: UUID, constraints: dict | None, days: int,
                 expected_kurus: int | None) -> datetime | None:
    """Yayindan hemen once: gerekiyorsa ucreti alir. Donus: odenen surenin sonu (ucretsizse None).
    Kullanici tutari gormeden (expected_kurus) ucret alinmaz."""
    v = await view(conn, kind, intent_id, constraints, days)
    if v is None or v["state"] == "free":
        return None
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
        f"{q['amount']}, yayından hemen önce ödenir" if q["amount"] else FREE_NOTE), "shared": False}
