"""Dogrudan havale/EFT (veritabani: 074_bank_transfer.sql). Odeme kurulusu yoktur: kullanici sirketin banka hesabina
kendi bankasindan gonderir, finans yoneticisi parayi hesapta gorunce onaylar ve kredi o zaman yazilir.

- Hesap bilgisi (IBAN, alici, banka, bankanin verdigi karekod) onayli odeme ayarindan gelir; kodda ve .env'de durmaz.
- Her siparisin ayri aciklama kodu vardir; gelen para onunla eslestirilir.
- Kullanicinin "gonderdim" demesi hicbir sey yuklemez, yalniz yoneticiye is olarak gorunur.
- Odeme karekodunu platform uretmez: TR Karekod'u yalniz odeme hizmeti saglayicilari uretir. Ekranda bankanin hesap
  icin verdigi karekodun goruntusu durur."""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field

from app import payments
from app.admin import _q, _Reason
from app.cashbook import tl
from app.db.pool import owner_tx


def iban_text(iban: str) -> str:
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


async def start(owner_id: UUID, body, prepare=None) -> dict:
    """Siparisi acar (ayni bilgilerle bekleyen varsa onu dondurur) ve odeme bilgisini verir."""
    from app.credit import _one, _spend, billing_json, gift_note
    async with owner_tx(owner_id) as conn:
        spend, _ = await _spend(conn, prepare)
        r = await _one(conn, "SELECT core.transfer_start(%s, %s, %s::jsonb, %s, %s::jsonb) AS oid",
                       (payments.new_merchant_oid(), body.amount_kurus,
                        await billing_json(conn, body.billing, body.phone),
                        body.payer or body.billing.name[:140], spend))
        await gift_note(conn, owner_id, body)
        return {"merchant_oid": r["oid"], "checkout": {"kind": "transfer"}, "transfer": await details(conn, r["oid"])}


async def details(conn: AsyncConnection, merchant_oid: str) -> dict:
    """Bekleyen havalenin odeme bilgisi. closed: hesap bu arada kapatildi, para gonderilmemeli."""
    from app.credit import _one, _when
    p = await _one(conn, """SELECT amount_kurus, pay_code, payer_name, payer_sent_at, expires_at FROM core.payments
                             WHERE merchant_oid = %s AND psp = 'havale'""", (merchant_oid,))
    a = (await _one(conn, "SELECT core.transfer_account() AS a"))["a"]
    out = {"amount": tl(p["amount_kurus"]), "amount_plain": f"{p['amount_kurus'] // 100},{p['amount_kurus'] % 100:02d}",
           "code": p["pay_code"], "payer": p["payer_name"], "sent": _when(p["payer_sent_at"]), "until": _when(p["expires_at"])}
    if not a:
        return {**out, "closed": True}
    return {**out, "closed": False, "holder": a["holder"], "bank": a["bank"], "iban": iban_text(a["iban"]), "qr": a["qr"]}


class MarkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent: Annotated[bool, Field(strict=True)]      # true: "gonderdim"; false: "vazgectim"


async def mark(conn: AsyncConnection, merchant_oid: str, body: MarkIn) -> dict:
    from app.credit import _one
    await _one(conn, "SELECT core.transfer_mark(%s, %s) AS x", (merchant_oid, body.sent))
    return {"ok": True}


# --- Yonetim (finance) --------------------------------------------------------
class DecideIn(_Reason):
    received: Annotated[bool, Field(strict=True)]
    amount_kurus: int | None = Field(default=None, gt=0, le=100_000_000)      # bankada gorulen tutar
    reason: Annotated[str | None, Field(max_length=300)] = None


class RefundIn(_Reason):
    sent: Annotated[bool, Field(strict=True)]
    reason: Annotated[str, Field(min_length=3, max_length=300)]


async def waiting(conn: AsyncConnection) -> dict:
    x = (await _q(conn, "SELECT core.admin_transfers() AS x"))[0]["x"]
    for r in (*x["waiting"], *x["refunds"]):
        r["amount"] = tl(r["amount_kurus"])
    return x


async def decide(conn: AsyncConnection, payment_id: UUID, body: DecideIn) -> dict:
    r = await _q(conn, "SELECT core.admin_transfer_decide(%s, %s, %s, %s) AS st",
                 (payment_id, body.received, body.amount_kurus, body.reason))
    return {"ok": True, "status": r[0]["st"]}


async def refund(conn: AsyncConnection, op_id: UUID, body: RefundIn) -> dict:
    r = await _q(conn, "SELECT core.admin_transfer_refund(%s, %s, %s) AS st", (op_id, body.sent, body.reason))
    return {"ok": True, "status": r[0]["st"]}
