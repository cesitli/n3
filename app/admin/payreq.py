"""Yonetim › musteri odemeleri (veritabani: 134_payment_requests.sql). Yalniz finans yoneticisi.

- Odeme istegi: yonetici musterinin cep numarasini, tutari ve aciklamayi yazar. Numara saklanmaz (yalniz ozeti).
  Bu numarayi dogrulamis hesap Kredim'de istegi gorur ve odeme kurulusunun formuyla kendisi oder; kredi ve fatura
  her zamanki gibi yazilir. Baglanti yoneticiye verilir, o da musteriye WhatsApp ya da e-postayla iletir.
  SMS gonderilmez: SMS hatti (Netgsm OTP) yalniz dogrulama kodu icindir.
- Elle odeme kaydi: nakit ya da bankaya dogrudan gelen para. Bir finans yoneticisi onerir, baska biri onaylar;
  hesap sahibi kendi kaydina karar veremez. Onayda kredi yazilir ve fatura isi acilir.
Model cagrilmaz; tutar yoneticinin yazdigidir."""
from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import Field, field_validator

from app.admin import _err as admin_err
from app.admin import _Reason
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.cashbook import tl
from app.config import get_settings
from app.credit import Billing, _when
from app.tools.dilim1 import normalize_tr_mobile, phone_hmac

METHODS = {"nakit": "Nakit", "havale": "Banka havalesi / EFT"}
LINK_STATUS = {"open": "Bekliyor", "paid": "Ödendi", "cancelled": "İptal edildi", "late": "Süresi geçti"}
MANUAL_STATUS = {"proposed": "Onay bekliyor", "approved": "Onaylandı, kredi yüklendi", "rejected": "Reddedildi"}
Why = Annotated[str, Field(min_length=3, max_length=300)]
Amount = Annotated[int, Field(gt=0, le=100_000_000)]

_MSG = {
    "acik istek siniri": ("Bu numaraya açık 5 ödeme isteği var. Önce birini iptal et ya da ödenmesini bekle.", 409),
    "hesap yok": ("Bu numarayla telefonu doğrulanmış bir hesap yok. Müşteri önce bu numarayla siteye giriş yapmalı.", 404),
    "kendi hesabina": ("Kendi hesabına elle ödeme yazamazsın ve kendi hesabının kaydına karar veremezsin; bunu başka bir finans yöneticisi yapmalı.", 403),
    "ikinci onay": ("Bu kaydı sen önerdin; onayı başka bir finans yöneticisi vermeli.", 403),
    "gecersiz metin": ("Açıklamayı ve gönderenin adını düz yazıyla yaz.", 422),
    "fatura bilgisi": ("Fatura bilgisi eksik: kurumsalda vergi numarası (10 hane) ve vergi dairesi gerekir.", 422),
    "bekleyen kayit yok": ("Bu kayıt bulunamadı ya da başka bir yönetici karar verdi.", 404),
    "acik istek yok": ("Bu istek artık açık değil: ödenmiş ya da iptal edilmiş.", 404),
}
_CODES = {"N3K05": ("Bu hesap kredi kullanamıyor (telefonu doğrulanmamış ya da kapalı).", 409),
          "N3K06": ("Tutar yükleme üst sınırını aşıyor (tek yükleme, günlük, aylık ya da hesaptaki en çok kredi). "
                    "Daha küçük tutar yaz ya da sınırı Kredi politikasından değiştir.", 409),
          "N3K07": ("Kredi yükleme kapalı. Önce kredi politikası açılmalı.", 409)}


async def _q(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall()
    except errors.UndefinedFunction as e:      # 134 kurulmamis
        raise FlowError("Müşteri ödemeleri henüz kurulmadı (134).", 503) from e
    except errors.Error as e:
        msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
        if (code := getattr(e, "sqlstate", None)) in _CODES:
            raise FlowError(*_CODES[code]) from e
        for k, v in _MSG.items():
            if k in msg:
                raise FlowError(*v) from e
        raise admin_err(e) from e


async def installed(conn: AsyncConnection) -> bool:
    return bool((await _q(conn, "SELECT to_regprocedure('core.admin_pay_requests()') IS NOT NULL AS ok"))[0]["ok"])


def link_url(request_id: UUID | str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/kredim?istek={request_id}"


def message(amount_kurus: int, note: str, request_id: UUID | str) -> str:
    """Musteriye gidecek metin (yonetici WhatsApp ya da e-postayla gonderir)."""
    return (f"Merhaba, {note} için {tl(amount_kurus)} ödeme isteği gönderdik. Bu numarayla giriş yapıp kartla "
            f"ödeyebilirsin; faturan e-postana gelir: {link_url(request_id)}")


async def view(conn: AsyncConnection) -> dict | None:
    """Ekranin musteri odemeleri bolumu (finance). 134 kurulmamissa None."""
    if not await installed(conn):
        return None
    x = (await _q(conn, "SELECT core.admin_pay_requests() AS x"))[0]["x"]
    links = []
    for r in x["links"]:
        st = "late" if r["late"] else r["status"]
        links.append({"id": str(r["id"]), "amount": tl(r["amount_kurus"]), "amount_kurus": r["amount_kurus"], "note": r["note"],
                      "status": st, "status_label": LINK_STATUS[st], "open": bool(r["open"]), "account": bool(r["account"]),
                      "by": r["by_name"] or "Adı yazılmamış yönetici", "mine": bool(r["mine"]), "on": _when(r["created_at"]),
                      "until": _when(r["expires_at"]), "paid_on": _when(r.get("paid_at")),
                      **({"link": link_url(r["id"]), "text": message(r["amount_kurus"], r["note"], r["id"])} if r["open"] else {})})
    manual = [{"id": str(r["id"]), "amount": tl(r["amount_kurus"]), "note": r["note"], "status": r["status"],
               "status_label": MANUAL_STATUS[r["status"]], "method": METHODS[r["method"]],
               "received_on": date.fromisoformat(r["received_on"]).strftime("%d.%m.%Y"), "reference": r["reference"],
               "payer": r["payer"], "billing_name": r["billing_name"],
               "billing_kind": "Kurumsal" if r["billing_kind"] == "company" else "Bireysel",
               "account": r["account_name"] or "Adı yazılmamış hesap", "by": r["by_name"] or "Adı yazılmamış yönetici",
               "mine": bool(r["mine"]), "own": bool(r["own"]), "on": _when(r["created_at"]), "code": r["code"],
               "decided_by": r["decided_name"], "decided_on": _when(r["decided_at"]), "decide_reason": r["decide_reason"]}
              for r in x["manual"]]
    return {"links": links, "manual": manual, "waiting": sum(1 for m in manual if m["status"] == "proposed" and not m["mine"] and not m["own"])}


def _phone(v: str) -> str:
    try:
        return normalize_tr_mobile(v)
    except ValueError as e:
        raise ValueError("müşterinin cep numarasını 05… diye yaz") from e


class CreateIn(_Reason):
    phone: Annotated[str, Field(min_length=10, max_length=20)]
    amount_kurus: Amount
    note: Annotated[str, Field(min_length=3, max_length=200)]
    days: Annotated[int, Field(ge=1, le=30)] = 7

    @field_validator("phone")
    @classmethod
    def _ph(cls, v: str) -> str:
        return _phone(v)


class CancelIn(_Reason):
    reason: Why


class ManualIn(_Reason):
    phone: Annotated[str, Field(min_length=10, max_length=20)]
    amount_kurus: Amount
    method: Literal["nakit", "havale"]
    received_on: date
    reference: Annotated[str | None, Field(max_length=100)] = None
    payer: Annotated[str, Field(min_length=2, max_length=140)]
    billing: Billing
    note: Annotated[str, Field(min_length=3, max_length=200)]

    @field_validator("phone")
    @classmethod
    def _ph(cls, v: str) -> str:
        return _phone(v)

    @field_validator("payer", "reference")
    @classmethod
    def _plain(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v


class DecideIn(_Reason):
    accept: bool
    reason: Annotated[str | None, Field(max_length=300)] = None


def _withholding(amount_kurus: int, billing: Billing | None) -> str | None:
    """Kurumsal faturada tevkifat siniri (app.credit.withholding_check ile ayni kural)."""
    limit = get_settings().withholding_limit_kurus
    if limit > 0 and amount_kurus > limit and (billing is None or billing.kind == "company"):
        return f"{tl(limit)} (KDV dahil) üstündeki kurumsal faturaya KDV tevkifatı uygulanır; site bu faturayı kesemez."
    return None


async def create(conn: AsyncConnection, body: CreateIn) -> dict:
    r = (await _q(conn, "SELECT core.admin_pay_request_create(%s, %s, %s, %s) AS r",
                  (phone_hmac(body.phone), body.amount_kurus, body.note, body.days)))[0]["r"]
    text = message(body.amount_kurus, " ".join(body.note.split()), r["id"])
    warn = _withholding(body.amount_kurus, None)
    return {"ok": True, "id": str(r["id"]), "account": bool(r["account"]), "link": link_url(r["id"]), "text": text,
            "wa": f"https://wa.me/{body.phone[1:]}?text={quote(text)}",
            "warning": f"{warn} Müşteri kurumsal fatura isterse ödeyemez; bireysel fatura ile ödeyebilir." if warn else None}


async def cancel(conn: AsyncConnection, request_id: UUID, body: CancelIn) -> dict:
    await _q(conn, "SELECT core.admin_pay_request_cancel(%s, %s) AS st", (request_id, body.reason))
    return {"ok": True}


async def propose(conn: AsyncConnection, body: ManualIn) -> dict:
    if warn := _withholding(body.amount_kurus, body.billing):
        raise FlowError(warn + " Bu kaydı bireysel fatura ile ya da daha küçük tutarlarla yaz.", 422)
    b = json.dumps(body.billing.model_dump(exclude_none=True), ensure_ascii=False)
    r = await _q(conn, "SELECT core.admin_manual_propose(%s, %s, %s, %s, %s, %s, %s::jsonb, %s) AS id",
                 (phone_hmac(body.phone), body.amount_kurus, body.method, body.received_on, body.reference,
                  body.payer, b, body.note))
    return {"ok": True, "id": str(r[0]["id"])}


async def decide(conn: AsyncConnection, request_id: UUID, body: DecideIn) -> dict:
    r = await _q(conn, "SELECT core.admin_manual_decide(%s, %s, %s) AS st", (request_id, body.accept, body.reason))
    return {"ok": True, "status": r[0]["st"]}
