"""Islemin kartla odemesi (6493 sayili Kanun, tuketici mevzuati; veritabani: 114_seller_orders.sql, core.deal_payments).

Odeme adimi urune ya da siparise ozel degildir: neyin odendigi (ref_kind, ref_id) cekirdekte yazilir, sonucu
core.deal_apply isler. Bugun tek islem urun siparisidir; kapora, kiralama ve hizmet ayni yola yeni bir ref_kind ile girer.

- Form, kredi yuklemedeki kurulusundur (app/payments); kart bilgisi bize gelmez.
- Sonucu yalniz kurulusun dogrulanmis bildirimi yazar (app/credit settle -> deal_settle). Odeme gecince siparis
  kendiliginden kesinlesir, satici o an haber alir; odenmeyen siparis saticida hic gorunmez.
- Iptalde, iadede ve karsilanamayan sipariste para ayni karta doner; istegi odeme iscisi gonderir (app/credit/worker.py).
"""
from __future__ import annotations

import logging
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import payments, profile
from app.agent.flow import FlowError
from app.cashbook import tl
from app.config import get_settings
from app.db.pool import owner_tx
from app.payments import settings as pay_settings
from app.tools.dilim1 import normalize_tr_mobile

log = logging.getLogger("n3.deals")
METHOD = "card"
LABELS = {"created": "Ödeme bekleniyor", "paid": "Ödendi", "failed": "Ödenmedi", "expired": "Süresi geçti",
          "review": "Ödemen inceleniyor", "refunding": "Para kartına dönüyor", "refunded": "Para kartına döndü"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddressIn(_In):
    line: Annotated[str, Field(min_length=1, max_length=300)]
    city: Annotated[str, Field(min_length=2, max_length=40)]
    district: Annotated[str, Field(min_length=2, max_length=60)]


Pick = Annotated[str, Field(max_length=60)]


class BuyIn(_In):
    qty: Annotated[int, Field(ge=1, le=999)] = 1
    delivery: Literal["pickup", "delivery", "cargo"]          # core.request_order (012) ile ayni
    choice: Annotated[dict[Pick, Pick], Field(max_length=6)] = {}
    total_try: Annotated[int, Field(ge=1)]                    # alicinin gordugu toplam (7.21 b)
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: str = Field(min_length=7, max_length=24)
    # Odeme kurulusu Turkce karakterli e-posta kabul etmez
    email: str = Field(max_length=100, pattern=r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
    address: AddressIn | None = None                          # yalniz adres isteyen teslim seklinde
    note: Annotated[str, Field(max_length=280)] = ""
    intent_id: UUID | None = None                             # sohbetten alindiysa isi
    consent: Literal[True]                                    # on bilgilendirme ve mesafeli satis kosullari

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_tr_mobile(v)


async def ready(conn: AsyncConnection) -> bool:
    """Kartla odeme su an alinabiliyor mu (kredi yuklemedeki ayarin aynisi)."""
    return (await pay_settings.load(conn)).provider(METHOD) is not None


async def view(conn: AsyncConnection, listing_id: UUID) -> dict:
    """Satin alma kartinin verisi: her yerde (sohbet, ilan, arama sonucu) ayni kart."""
    from app.agent import orders, sellers

    cur = await conn.execute("""SELECT name, attributes FROM core.nodes WHERE id = %s AND kind = 'listing' AND visibility = 'public'
                                   AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz > now()""", (listing_id,))
    n = await cur.fetchone()
    o = await orders.public_order(conn, listing_id, n["attributes"]) if n else None
    if o is None or "terms" not in o:
        raise FlowError("Bu ürün şu an satın alınamıyor.", 409)
    return {"listing_id": str(listing_id), "title": n["name"], "photo": (n["attributes"].get("photos") or [None])[0], "order": o,
            "seller": sellers.facts(await sellers.public(conn, listing_id))}


async def buy(owner_id: UUID, listing_id: UUID, body: BuyIn, user_ip: str, *, keep: bool = False) -> dict:
    """Ilandan satin al: siparisi ve odeme kaydini acar, kurulusun formunun adresini dondurur. Telefon dogrulamasi
    istenmez: odenmeden saticiya bir sey gitmez. keep: eksik bilgiler hesaba yazilir (misafirde yazilmaz). Form acilamazsa siparis hemen kapanir, adet bos kalir."""
    from app.agent import orders

    oid = payments.new_merchant_oid()
    addr = body.address.model_dump() if body.address else None
    async with owner_tx(owner_id) as conn:
        pv = (await pay_settings.load(conn)).provider(METHOD)
        v = await view(conn, listing_id)
        o = v["order"]
        await conn.execute("SELECT core.order_unpaid_drop(%s)", (listing_id,))      # yarim kalan eski deneme
        r = await orders.request(conn, owner_id, verified=True, tool="start_purchase", listing_id=listing_id,
                                 items=[{"name": o["items"][0]["name"], "qty": body.qty}], delivery=body.delivery, name=body.name,
                                 phone_e164=body.phone, note=body.note, intent_id=body.intent_id, address=addr,
                                 choice=body.choice, seen_total=body.total_try)
        try:
            cur = await conn.execute("SELECT core.deal_start(%s, %s, 'order', %s) AS k", (pv.name, oid, r["order_id"]))
            amount = (await cur.fetchone())["k"]
        except errors.Error as e:
            raise orders.db_error(e) from e
        if keep:
            await _remember(conn, owner_id, body, addr)
    base = get_settings().public_base_url.rstrip("/")
    back = f"{base}/odeme-sonuc/{oid}"
    where = addr or {"line": next((d["label"] for d in o["delivery"] if d["kind"] == body.delivery), "Elden teslim"), "city": "Türkiye"}
    try:
        co = await payments.adapter(pv.name, test_mode=pv.test_mode).start(payments.StartRequest(
            merchant_oid=oid, amount_kurus=amount, buyer_id=str(owner_id), email=body.email, name=body.name, phone=body.phone,
            address=where["line"], city=where["city"], user_ip=user_ip, basket_label=v["title"][:80], ok_url=back, fail_url=back,
            callback_url=f"{base}/v1/payments/callback/{pv.name}", method=METHOD))
    except payments.PspError as e:
        log.error("odeme formu acilamadi psp=%s oid=%s: %s", pv.name, oid, e)
        async with owner_tx(owner_id) as conn:
            await conn.execute("SELECT core.order_unpaid_drop(%s)", (listing_id,))
        raise FlowError("Ödeme formu şu an açılamadı. Biraz sonra yeniden dene.", 502) from e
    return {"order_id": r["order_id"], "ref": oid, "amount": tl(amount), "checkout": {"kind": co.kind, "url": co.url}}


async def buyer(conn: AsyncConnection, owner_id: UUID, verified: bool) -> dict:
    """Bir daha sorulmayacaklar: hesaptaki bilgi, yoksa son siparisteki."""
    have = await profile.values(conn, owner_id) if verified else {}
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT contact FROM core.shop_orders WHERE customer_id = %s AND contact ? 'phone'
                                         ORDER BY created_at DESC LIMIT 1""", (owner_id,))
            last = ((await cur.fetchone()) or {}).get("contact") or {}
    except errors.UndefinedTable:
        last = {}
    tel = str(last.get("phone") or "")
    out = {"verified": verified, "name": have.get("name") or last.get("name"), "email": have.get("email"),
           "phone": "0" + tel[3:] if tel.startswith("+90") else None}
    return {k: v for k, v in out.items() if v is not None}


async def _remember(conn: AsyncConnection, owner_id: UUID, body: BuyIn, addr: dict | None) -> None:
    """Hesapta olmayan ad, e-posta ve ilk adres kaydedilir: bir sonraki satin alma sormaz. Olani degistirmez."""
    have = await profile.values(conn, owner_id)
    new = {k: v for k, v in (("name", body.name), ("email", body.email)) if not have.get(k)}
    if addr and not have.get("addresses"):
        new["addresses"] = [addr]
    if not new:
        return
    try:
        async with conn.transaction():
            await profile.save(conn, owner_id, new)
    except profile.ProfileError as e:
        log.info("satin alma bilgisi hesaba yazilmadi: %s", e)


async def status(conn: AsyncConnection, ref: str) -> dict | None:
    """Odemenin durumu; odeyen gorur (RLS). None: bu numarayla bir islem odemesi yok (kredi odemesi olabilir)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT status, amount_kurus, ref_kind, ref_id FROM core.deal_payments
                                         WHERE merchant_oid = %s AND owner_id = core.current_owner()""", (ref,))
            r = await cur.fetchone()
    except errors.UndefinedTable:      # 114 kurulmamis
        return None
    return r and {"status": r["status"], "status_label": LABELS[r["status"]], "amount": tl(r["amount_kurus"]),
                  "amount_kurus": r["amount_kurus"], "ref_kind": r["ref_kind"], "ref_id": str(r["ref_id"])}


async def settle(conn: AsyncConnection, cb: payments.CallbackResult, ok: bool | None = None, why: str | None = None) -> str:
    """Kurulusun dogrulanmis sonucu (n3_payments). Kredi odemesi olmayan numara icin app/credit settle cagirir."""
    ok = cb.ok if ok is None else ok
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.deal_settle(%s, %s, %s, %s, %s) AS r",
                                     (cb.merchant_oid, ok, cb.paid_kurus if ok else None, cb.psp_ref, why or cb.failure))
            return (await cur.fetchone())["r"]
    except errors.UndefinedFunction:
        return "not_found"


# ---------------------------------------------------------------------------
# Odeme iscisinin payi (app/credit/worker.py cagirir)
# ---------------------------------------------------------------------------
async def installed(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regclass('core.deal_payments') IS NOT NULL AS ok")
    return (await cur.fetchone())["ok"]


async def refunds(worker: str, limit: int = 20) -> dict[str, int]:
    """Karta iadeler. Belirsiz yanit ve kesin hata yinelenmez: denetim (deal_stuck) gosterir, finans elle bakar."""
    from app.db.pool import payments_tx

    out = {"done": 0, "retry": 0, "failed": 0}
    async with payments_tx() as conn:
        if not await installed(conn):
            return out
        jobs = await (await conn.execute("SELECT * FROM core.deal_claim_refunds(%s, %s)", (worker, limit))).fetchall()
    for j in jobs:
        try:
            r = await payments.adapter(j["psp"]).refund(j["merchant_oid"], j["psp_ref"], j["amount_kurus"], j["payment_id"].hex)
        except payments.PaymentsOff as e:
            r = payments.RefundResult(ok=False, error=str(e), final=False)
        st = "done" if r.ok else "failed" if r.uncertain or r.final or j["attempts"] >= j["max_attempts"] else "retry"
        async with payments_tx() as conn:
            await conn.execute("SELECT core.deal_refund_finish(%s, %s, %s, %s)", (j["job_id"], st, r.psp_ref, r.error))
        if st == "failed":
            log.error("islem iadesi yapilamadi (elle bakilmali) psp=%s oid=%s: %s", j["psp"], j["merchant_oid"], r.error)
        out[st] += 1
    return out
