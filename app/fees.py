"""Islemin ucretli adimi (072): sozlukte `price` tasiyan adim (or. ilan yayinlanmadan once "İlan ücretini öde").

Hangi islemin ucretli oldugu ve hangi fiyat kaleminden alinacagi action_schema'dadir (db/seed/actions.json); tutar
fiyat sozlugundedir ve iki finans yoneticisi acar (055, 069, 070). Kod ne islem adi ne tutar bilir.
- Fiyat acik degilse (ya da bu tur icin yoksa) adim gorunur ama ucretsizdir.
- Ucret yayinla ayni islemde (transaction) alinir: odenip yayinlanmamis ya da yayinlanip odenmemis kayit olmaz.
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
    packs = sorted(int(k) for k in b["packages_kurus"])
    return {**q, "state": "due", "days": days, "available": tl(have), "enough": short == 0,
            "topup_open": bool(b["topup_open"]), "payment_ready": (await pay_settings.load(conn)).ready,
            # eksigi karsilayan en kucuk paket (yoksa en buyugu)
            "package_kurus": next((k for k in packs if k >= short), packs[-1] if packs else None) if short else None}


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
        f"{q['amount']}, yayından hemen önce kredinden ödenir" if q["amount"] else FREE_NOTE), "shared": False}
