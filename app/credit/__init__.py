"""Hizmet kredisi (veritabani: 055_credit.sql; kural testi: db/tests/055_credit_test.sql).

Kapali devre hizmet kredisi: 1 kredi = 1 TL (KDV dahil), kurus tam sayi. Kredi yalniz platformun kendi
hizmetlerinde (ilan, sponsorlu yer, sonuc basina tanitim, eslesme ucreti) harcanir; kisiler arasi aktarim,
nakde cevirme, cuzdan ve emanet yoktur. Defter yalniz eklenir; her kural veritabaninda tek yerdedir.

Bu modul ince bir kabuktur:
  - okuma (bakiye, partiler, acik blokajlar, hareketler, odemeler, tanitim yetkileri) ve ekran icin bicimleme,
  - yukleme baslatma (cekirdek kaydi acar, sonra odeme kurulusunun sayfasina yonlendirilir),
  - odeme kurulusunun imzali bildirimi (dogrulama burada, kredi yazma cekirdekte: core.payment_settle),
  - karta iade istegi ve tanitim yetkisi (kalici onay, L3),
  - diger modullerin kullanacagi teklif (quote) ve harcama (charge) yardimcilari.

Tutar hicbir zaman istemciden alinmaz: fiyat kuralindan ve isin iceriginden cekirdek hesaplar; istemcinin
gordugu tutar yalniz "hala ayni mi" denetimi icin geri gelir (N3K04).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Literal, Mapping
from uuid import UUID

from psycopg import AsyncConnection, Rollback, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import deals, invoices, payments
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.cashbook import tl
from app.config import get_settings
from app.credit import gifts as gift_consents
from app.credit.packages import items, limit_text, rights, rights_note, terms
from app.db.pool import PaymentsDisabled, owner_tx, payments_tx
from app.payments import settings as pay_settings
from app.tools.dilim1 import normalize_tr_mobile
from app.tools.registry import PhoneRequired

log = logging.getLogger("n3.credit")
TZ = timezone(timedelta(hours=3))

KIND_LABELS = {
    "topup": "Yükleme", "bonus": "Hediye kredi", "hold": "Ayrıldı", "release": "Ayrılan geri döndü", "spend": "Harcandı",
    "refund": "Krediye iade", "card_refund": "Ödeme iadesi", "expire": "Süresi doldu", "adjust": "Düzeltme",
}
PAYMENT_LABELS = {"created": "Ödeme bekleniyor", "succeeded": "Ödendi", "failed": "Ödenmedi",
                  "expired": "Süresi geçti", "review": "İnceleniyor"}
TRANSFER_LABELS = {"created": "Havale bekleniyor", "failed": "Havale hesaba geçmedi"}      # psp = havale (074)
INVOICE_LABELS = {"none": "", "pending": "Fatura hazırlanıyor", "issued": "Fatura kesildi", "failed": "Fatura bekliyor",
                  "cancelled": "Fatura iptal edildi"}

# Cekirdegin hata kodlari (055 basligi) -> kullaniciya gosterilen cumle ve HTTP durumu.
_K08 = {"paket su an satista degil": "Bu paket şu an satışta değil.", "paket bu hesap turune kapali": "Bu paketi bu hesap türü alamaz.",
        "paket belgesi onayli hesaplara acik": "Bu paketi yalnız meslek belgesi onaylı hesaplar alabilir. Belgeni sohbette “belgemi onaylat” yazarak ücretsiz kontrol ettirebilirsin.",
        "paket yalniz ilk yuklemede alinir": "Bu paket yalnız ilk kredi yüklemesinde alınır.", "paket tukendi": "Bu paket tükendi.",
        "paket alim siniri doldu": "Bu paketi alabileceğin sayıya ulaştın.",
        "paket icin bekleyen odeme var": "Bu paket için bekleyen bir ödemen var. Önce onu tamamla ya da süresinin dolmasını bekle.",
        "kullanilan haklarin bedeli kalan krediden az degil":
            "Bu paketten kullandığın hakların bedeli kalan kredinden az değil; iade edilecek tutar kalmadı."}
_K06 = {"iade suresi gecti": "İade süresi geçti.", "aylik iade siniri doldu": "Bu ayki iade hakkın doldu."}
ERRORS = {
    "N3K01": ("Kredin yetmiyor. Önce kredi yükle.", 402),
    "N3K02": ("Bu kalem için geçerli onayın yok ya da aylık bütçen doldu.", 409),
    "N3K03": ("Bu kalemin fiyatı şu an açık değil.", 409),
    "N3K04": ("Fiyat değişti. Güncel tutarı görüp yeniden onayla.", 409),
    "N3K05": ("Kredi için telefonu doğrulanmış bir hesap gerekir.", 403),
    "N3K06": ("Yükleme üst sınırını aşıyor. Daha küçük bir paket seç.", 409),
    "N3K07": ("Kredi yükleme şu an kapalı.", 503),
}


def _err(e: errors.Error) -> FlowError:
    code = getattr(e, "sqlstate", None) or ""
    primary = (e.diag.message_primary or "") if getattr(e, "diag", None) else ""
    if code == "N3K06" and primary in _K06:
        return FlowError(_K06[primary], 409)
    if code == "N3K08":        # paketin satis ya da iade kosulu (091)
        return FlowError(_K08.get(primary, "Bu paket şu an alınamıyor."), 409)
    if code in ERRORS:
        msg, status = ERRORS[code]
        return FlowError(msg, status)
    if code == "P0002":
        if primary == "odeme istegi yok":
            return FlowError("Bu ödeme isteği artık açık değil: ödenmiş, süresi geçmiş ya da iptal edilmiş olabilir.", 404)
        return FlowError("Kayıt bulunamadı.", 404)
    if code in ("22023", "22P02", "23514"):
        return FlowError("Geçersiz istek.", 400)
    if code in ("42501", "28000"):
        return FlowError("Bu işlem için yetkin yok.", 403)
    raise e


async def _rows(conn: AsyncConnection, sql: str, params: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():          # hata kalan islemi bozmasin (savepoint)
            cur = await conn.execute(sql, params)
            return await cur.fetchall()
    except errors.Error as e:
        fe = _err(e)
        # Dogrulanmamis hesap: arayuz telefon dogrulama penceresini acip istegi yineler (X-N3-Need: phone)
        raise fe from (PhoneRequired(str(fe)) if getattr(e, "sqlstate", None) == "N3K05" else e)


async def _one(conn: AsyncConnection, sql: str, params: tuple = ()) -> dict | None:
    rows = await _rows(conn, sql, params)
    return rows[0] if rows else None


def _when(ts: datetime | str | None) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    return ts.astimezone(TZ).strftime("%d.%m.%Y %H:%M")


# ---------------------------------------------------------------------------
# Okuma
# ---------------------------------------------------------------------------
async def prices(conn: AsyncConnection) -> list[dict]:
    """Aktif fiyat kalemleri ve kurallarinin okunur ozeti (tutar kuraldan, model tahmin etmez)."""
    out = []
    for r in await _rows(conn, "SELECT * FROM core.credit_prices()"):
        out.append({"key": r["price_key"], "label": r["label"], "description": r["description"],
                    "version": r["version"], "mandate": r["mandate"], "rule": r["rule"],
                    "rule_text": rule_text(r["rule"])})
    return out


def rule_text(rule: dict | None) -> str:
    """Fiyat kuralinin insan okur hali (kart, Kredim ve Fiyatlar icin); ucretsiz hak varsa o da yazilir (090)."""
    if not rule:
        return ""
    text = _amount_text(rule)
    return f"{text}, her hesaba ilk {rule['free_first']} ücretsiz" if text and rule.get("free_first") else text


def _amount_text(rule: dict) -> str:
    k = rule.get("kind")
    if k == "fixed":
        return tl(rule["amount_kurus"])
    if k == "percent":
        bps = int(rule["bps"])
        pct = f"%{bps // 100}" + (f",{bps % 100:02d}".rstrip("0") if bps % 100 else "")
        lim = [f"en az {tl(rule['min_kurus'])}" if rule.get("min_kurus") else "",
               f"en çok {tl(rule['max_kurus'])}" if rule.get("max_kurus") else ""]
        lim = [x for x in lim if x]
        return f"İşin tutarının {pct}'i" + (f" ({', '.join(lim)})" if lim else "")
    if k == "by_key":
        amounts = rule.get("amounts") or {}
        vals = sorted(set(int(v) for v in amounts.values()))
        dflt = rule.get("default_kurus")
        if dflt is not None:
            vals = sorted(set(vals) | {int(dflt)})
        if not vals:
            return ""
        return tl(vals[0]) if len(vals) == 1 else f"İşin türüne göre {tl(vals[0])} – {tl(vals[-1])}"
    return ""


def _waiting(p: dict) -> bool:
    return p["status"] == "created" and p["expires_at"] > datetime.now(timezone.utc)


def _status_label(p: dict) -> str:
    if p["psp"] == "havale":
        if p["status"] == "created" and not _waiting(p):       # sure doldu ya da vazgecildi; isci sonra kapatir
            return PAYMENT_LABELS["expired"]
        if p["status"] in TRANSFER_LABELS:
            return TRANSFER_LABELS[p["status"]]
    return PAYMENT_LABELS.get(p["status"], p["status"])


async def overview(conn: AsyncConnection, want: int | None = None) -> dict:
    """Kredim ekrani: bakiye, partiler (iade suresi, fatura), paket haklari, acik blokajlar, son hareketler, odemeler,
    tanitim yetkileri ve aktif fiyatlar. want: baglantidaki paket (/kredim?paket=<kurus>); yalniz baglantiyla satilan
    paket ancak boyle gorunur (091)."""
    b = (await _one(conn, "SELECT core.credit_balance() AS b"))["b"]
    pr = await prices(conn)
    labels = {p["key"]: p["label"] for p in pr}
    mandates = await _rows(conn, "SELECT * FROM core.credit_mandates()")
    stmt = await statement(conn, None, 30, labels)
    pays = await _rows(conn, """SELECT id, merchant_oid, amount_kurus, purpose, status, invoice_status, invoice_no,
                                       refunded_kurus, created_at, settled_at, psp, expires_at, spend
                                  FROM core.payments ORDER BY created_at DESC LIMIT 10""")
    last = await _one(conn, "SELECT billing FROM core.payments ORDER BY created_at DESC LIMIT 1")
    by_transfer = {r["lot_id"] for r in await _rows(conn, """SELECT lot_id FROM core.payments
                                                              WHERE psp = 'havale' AND lot_id IS NOT NULL""")}
    # Hediye kredi (077) ayri partidir; ait oldugu yuklemenin satirinda gosterilir
    gifts = {str(r["lot_id"]): r for r in await _rows(conn, """
        SELECT p.lot_id, g.amount_kurus AS given, (SELECT sum(x.amount_kurus) FROM core.credit_ledger x WHERE x.lot_id = g.lot_id) AS remaining
          FROM core.credit_ledger g JOIN core.payments p ON p.id = g.payment_id WHERE g.entry_kind = 'bonus'""")}
    offer = (await _one(conn, "SELECT core.credit_offer() AS o"))["o"]
    asks = await requests_mine(conn)
    units = offer.get("right_units") or {}
    rich = "right_units" in offer                # 091 kurulu
    blocks = (await _one(conn, "SELECT core.credit_package_blocks() AS b"))["b"] if rich else {}
    limits = (await _one(conn, "SELECT to_regprocedure('core.fee_rights_list()') IS NOT NULL AS ok"))["ok"]      # 092 kurulu
    mine = await _rows(conn, f"SELECT * FROM core.{'fee_rights_list' if limits else 'fee_rights'}()") if rich else []
    # Iadede dusulecek tutar: o yuklemenin paketinden kullanilmis haklarin bedeli
    used = {str(r["lot_id"]): int(r["used"]) for r in await _rows(conn, """
        SELECT lot_id, core.fee_rights_used(id) AS used FROM core.payments WHERE lot_id IS NOT NULL AND package ? 'rights'""")} if rich else {}
    now = datetime.now(timezone.utc)
    lots = []
    for x in b["lots"]:
        until = datetime.fromisoformat(x["refundable_until"]) if x.get("refundable_until") else None
        cut = used.get(str(x["lot_id"]), 0)
        lots.append({"id": x["lot_id"], "rights_used": tl(cut) if cut else None, "refund": tl(max(0, x["remaining_kurus"] - cut)), "remaining": tl(x["remaining_kurus"]), "remaining_kurus": x["remaining_kurus"],
                     "topup": tl(x["topup_kurus"]),
                     "bonus": tl(g["given"]) if (g := gifts.get(str(x["lot_id"]))) else None,
                     "bonus_remaining": tl(int(g["remaining"])) if g and g["remaining"] else None, "on": _when(x["created_at"]), "expires": _when(x.get("expires_at")),
                     "refundable": bool(until and until > now and x["remaining_kurus"] > cut),
                     "refundable_until": _when(until),
                     "transfer": UUID(str(x["lot_id"])) in by_transfer,      # iade karta degil, gonderen hesaba
                     "invoice": INVOICE_LABELS.get(x.get("invoice_status") or "none", ""),
                     "invoice_no": x.get("invoice_no")})
    holds = [{"op_id": h["op_id"], "label": labels.get(h["price_key"], h["price_key"]), "amount": tl(h["amount_kurus"]),
              "until": _when(h["expires_at"]), "ref_kind": h["ref_kind"]} for h in b["holds"]]
    return {
        "available": tl(b["available_kurus"]), "available_kurus": b["available_kurus"],
        "held": tl(b["held_kurus"]), "held_kurus": b["held_kurus"],
        # Politika acik ama odeme kurulusu bagli degilse (basvuru incelemede) adimlar yurunur, odeme alinmaz
        "topup_open": bool(b["topup_open"]), "payment_ready": (await pay_settings.load(conn)).ready,
        "packages": [{"amount_kurus": p["amount_kurus"], "bonus_kurus": p["bonus_kurus"], "hidden": bool(p.get("hidden")),
                      "label": (p["name"] + " · " if p.get("name") else "") + tl(p["amount_kurus"])
                               + (f" + {tl(p['bonus_kurus'])} hediye" if p["bonus_kurus"] else ""),
                      "for": p.get("for"), "badge": p.get("badge"), "highlight": bool(p.get("highlight")), "intro": p.get("intro"),
                      "rights": rights(p, units), "terms": [*terms(p), *([n] if (n := rights_note(p)) else [])],
                      "block": _K08.get(blocks.get(str(p["amount_kurus"])))}
                     for p in items(offer) if not p.get("hidden") or p["amount_kurus"] == want],
        "rights": [{"text": f"{r['kalan']} {r['unit']}{limit_text(r.get('max_kurus'))}", "total": r["total"], "package": r["package"], "until": _when(r["expires_at"])}
                   for r in mine],
        "refund_days": b.get("refund_window_days") or 0, "terms_version": b.get("terms_version"),
        "requests": asks,                                  # yoneticinin gonderdigi odeme istekleri (134)
        "billing": last["billing"] if last else None,       # son fatura bilgisi: form dolu acilir
        "gift": await gift_consents.mine(conn),
        "lots": lots, "holds": holds, "statement": stmt,
        "payments": [{"id": p["id"], "amount": tl(p["amount_kurus"]), "status": p["status"],
                      "status_label": _status_label(p),
                      "transfer": p["merchant_oid"] if p["psp"] == "havale" and _waiting(p) else None,
                      "by_transfer": p["psp"] == "havale",
                      "purpose": p["purpose"], "label": labels.get((p["spend"] or {}).get("price_key"))
                      or (("Elle kayıt" if p["psp"] == "havale" else "Ödeme isteği") if p["purpose"] == "request" else None),
                      "invoice": INVOICE_LABELS.get(p["invoice_status"], ""),
                      "invoice_no": p["invoice_no"],
                      "invoice_url": f"/v1/credit/payments/{p['merchant_oid']}/fatura" if p["invoice_status"] == "issued" else None,
                      "refunded": tl(p["refunded_kurus"]) if p["refunded_kurus"] else None,
                      "on": _when(p["created_at"])} for p in pays],
        "mandates": [{"price_key": m["price_key"], "label": m["label"] or m["price_key"], "rule_text": rule_text(m["rule"]),
                      "budget": tl(m["monthly_budget_kurus"]), "budget_kurus": m["monthly_budget_kurus"],
                      "used": tl(m["used_this_month_kurus"]), "until": _when(m["valid_until"]),
                      "price_changed": m["price_changed"], "approved": _when(m["approved_at"])} for m in mandates],
        "prices": pr,
    }


async def statement(conn: AsyncConnection, before: datetime | None, limit: int = 50,
                    labels: dict | None = None) -> list[dict]:
    if labels is None:
        labels = {p["key"]: p["label"] for p in await prices(conn)}
    rows = await _rows(conn, "SELECT * FROM core.credit_statement(%s, %s)", (before, max(1, min(limit, 200))))
    return [{"op_id": r["op_id"], "kind": r["entry_kind"], "kind_label": KIND_LABELS.get(r["entry_kind"], r["entry_kind"]),
             "amount": tl(r["amount_kurus"], sign=True), "amount_kurus": r["amount_kurus"],
             "label": labels.get(r["price_key"], r["price_key"]) if r["price_key"] else None,
             "reason": r["reason"], "on": _when(r["created_at"]), "at": r["created_at"].isoformat()} for r in rows]


async def requests_mine(conn: AsyncConnection) -> list[dict]:
    """Bu hesabin (dogruladigi numaraya) yoneticinin gonderdigi acik odeme istekleri (134 kurulmamissa bos)."""
    if not (await _one(conn, "SELECT to_regprocedure('core.payment_requests_mine()') IS NOT NULL AS ok"))["ok"]:
        return []
    rows = (await _one(conn, "SELECT core.payment_requests_mine() AS r"))["r"]
    return [{"id": r["id"], "amount_kurus": r["amount_kurus"], "amount": tl(r["amount_kurus"]), "note": r["note"],
             "until": _when(r["expires_at"])} for r in rows]


async def summary(conn: AsyncConnection) -> dict | None:
    """Panelim icin kisa ozet: yalniz kredisi ya da odemesi olan hesapta."""
    b = (await _one(conn, "SELECT core.credit_balance() AS b"))["b"]
    if not b["lots"] and not b["holds"]:
        return None
    return {"available": tl(b["available_kurus"]), "held": tl(b["held_kurus"]) if b["held_kurus"] else None}


async def facts(conn: AsyncConnection) -> dict | str:
    """Vekilin "kredim bitti mi", "neye harcadım", "faturam kesildi mi" sorularina cevabi icin kisinin kendi kaydi."""
    v = await overview(conn)
    if not (v["statement"] or v["payments"] or v["held_kurus"]):
        return "kredi yüklenmemiş, hareket ve fatura yok"
    return {"kullanilabilir": v["available"], **({"ayrilan": v["held"]} if v["held_kurus"] else {}),
            "son_hareketler": [{"tarih": s["on"], "tutar": s["amount"], "ne": " · ".join(x for x in (s["kind_label"], s["label"], s["reason"]) if x)}
                               for s in v["statement"][:10]],
            "odemeler": [{k: x for k, x in (("tarih", p["on"]), ("tutar", p["amount"]), ("durum", p["status_label"]), ("fatura", p["invoice"]),
                                            ("iade", p["refunded"])) if x} for p in v["payments"][:5]]}


# ---------------------------------------------------------------------------
# Diger modullerin harcama yardimcilari (kullanici onayindan sonra; genel bir "harca" ucu yoktur)
# ---------------------------------------------------------------------------
async def quote(conn: AsyncConnection, price_key: str, basis: dict | None = None) -> dict:
    """Onay kartinda gosterilecek tutar (cekirdekten). Kart bu tutari onayda geri gonderir."""
    r = await _one(conn, "SELECT * FROM core.credit_quote(%s, %s::jsonb)",
                   (price_key, json.dumps(basis) if basis is not None else None))
    return {"price_key": r["price_key"], "amount_kurus": r["amount_kurus"], "amount": tl(r["amount_kurus"]),
            "version": r["version"], "label": r["label"]}


async def charge(conn: AsyncConnection, *, price_key: str, expected_kurus: int, ref_kind: str, ref_id: UUID,
                 key: str, mode: Literal["spend", "hold"] = "spend", intent_id: UUID | None = None,
                 basis: dict | None = None) -> UUID:
    """Onayli harcama ya da sonuca bagli ayirma. Ayni key ikinci kez gelirse ilk islem doner."""
    r = await _one(conn, "SELECT core.credit_charge(%s, %s, %s, %s, %s, %s, %s, %s::jsonb) AS op",
                   (price_key, expected_kurus, ref_kind, ref_id, key, mode, intent_id,
                    json.dumps(basis) if basis is not None else None))
    return r["op"]


# ---------------------------------------------------------------------------
# Tanitim yetkisi (kalici onay): kalemin kurali ve surumu, aylik butce, istege bagli bitis
# ---------------------------------------------------------------------------
class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MandateIn(_In):
    price_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    version: int = Field(ge=1)
    monthly_budget_kurus: int = Field(ge=100, le=100_000_000)
    valid_days: int | None = Field(default=None, ge=1, le=365)


async def mandate_set(conn: AsyncConnection, body: MandateIn) -> dict:
    until = datetime.now(timezone.utc) + timedelta(days=body.valid_days) if body.valid_days else None
    r = await _one(conn, "SELECT core.credit_mandate_set(%s, %s, %s, %s) AS id",
                   (body.price_key, body.version, body.monthly_budget_kurus, until))
    return {"id": r["id"]}


async def mandate_end(conn: AsyncConnection, price_key: str) -> dict:
    r = await _one(conn, "SELECT core.credit_mandate_end(%s) AS ok", (price_key,))
    if not r["ok"]:
        raise FlowError("Bu kalem için açık onayın yok.", 404)
    return {"ended": True}


# ---------------------------------------------------------------------------
# Yukleme (odeme kurulusu sayfasi) ve karta iade
# ---------------------------------------------------------------------------
class Billing(_In):
    """Fatura bilgisi (e-Arsiv faturasi icin): ad, e-posta, adres, ilce, il, cep telefonu. Bireyde TCKN istenmez; kurumda
    unvan + 10 haneli VKN + vergi dairesi. Telefon fatura kesilince kayittan silinir (139)."""
    kind: Literal["person", "company"] = "person"
    name: str = Field(min_length=2, max_length=200)
    email: str = Field(max_length=100, pattern=r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
    tax_id: str | None = Field(default=None, pattern=r"^\d{10}$")
    tax_office: str | None = Field(default=None, min_length=2, max_length=80)
    address: str = Field(min_length=5, max_length=300)
    district: str | None = Field(default=None, min_length=2, max_length=60)
    city: str = Field(min_length=2, max_length=60)
    phone: str | None = Field(default=None, max_length=20)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalize_tr_mobile(v) if v and v.strip() else None

    @field_validator("name", "tax_office", "address", "district", "city")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        _check_text(v)
        return v or None

    @model_validator(mode="after")
    def _company(self) -> "Billing":
        if self.kind == "company" and not (self.tax_id and self.tax_office):
            raise ValueError("kurumsal faturada vergi numarası ve vergi dairesi gerekir")
        if self.kind == "person":
            self.tax_id = self.tax_office = None
        return self


class TopupIn(_In):
    amount_kurus: int = Field(gt=0, le=100_000_000)
    billing: Billing
    # Odeme kurulusuna ve faturayla entegratore gider; bizde yalniz fatura kesilene kadar durur (139).
    phone: str = Field(min_length=10, max_length=20)
    accept_terms: Literal[True]          # on bilgilendirme + mesafeli satis + kredi kosullari okundu
    # Odeme sekli (app/payments/settings.py METHODS). Bos: yalniz ozet ve acik sekiller doner, odeme baslamaz.
    method: str | None = Field(default=None, pattern=r"^[a-z]{2,20}$")
    # Dogrudan havalede gonderen hesabin sahibi (yonetici gelen parayi bununla ve kodla eslestirir). Bos: fatura adi.
    payer: str | None = Field(default=None, min_length=2, max_length=140)
    gift_ok: bool = False                # istege bagli hediye izni (app/credit/gifts.py)

    @field_validator("payer")
    @classmethod
    def _payer(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        _check_text(v)
        if len(v) < 2:
            raise ValueError("gonderen adi kisa")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_tr_mobile(v)


class PayIn(TopupIn):
    """Bir isin ucretini dogrudan odeme (076). amount_kurus: ekranda gorulen ucret; guncelligini cekirdek denetler."""
    accept_visibility: bool = False      # gorunurluk sartlari (rol basina bir kez)


# Odenecek ucreti hazirlar (core.payment_start p_spend + ekran adi "label"); odeme kaydiyla ayni islemde cagrilir.
Prepare = Callable[[AsyncConnection], Awaitable[dict]]


async def _spend(conn: AsyncConnection, prepare: Prepare | None) -> tuple[str | None, str | None]:
    if prepare is None:
        return None, None
    s = dict(await prepare(conn))
    label = s.pop("label", None)
    return json.dumps(s, ensure_ascii=False), label


PENDING_MSG = ("Ödeme altyapısı onay sürecinde. Ödeme alınmadı, sipariş oluşmadı, kredi yüklenmedi; yazdığın fatura "
               "bilgileri de kaydedilmedi. Onay tamamlanınca bu adımdan ödeyebileceksin.")
TRANSFER_PENDING_MSG = ("Havale / EFT henüz açılmadı: alıcı hesap tanımlanınca IBAN ve açıklama kodun burada görünecek. "
                        "Sipariş oluşmadı, kredi yüklenmedi; şimdilik havale gönderme.")


def withholding_check(body: TopupIn) -> None:
    """Kurumsal alicida KDV dahil tutar tevkifat sinirinin ustundeyse fatura tevkifatli (625, 3/10) kesilmeli ve alici
    KDV'nin 3/10'unu kendisi oder. Otomatik fatura ve odeme bunu yapmaz: siparis hic acilmaz (kart ve havale)."""
    limit = get_settings().withholding_limit_kurus
    if limit > 0 and body.billing.kind == "company" and body.amount_kurus > limit:
        from app.legal import company, is_placeholder
        mail = company().get("eposta") or ""
        ask = f" Daha büyük kurumsal alım için {mail} adresine yaz." if not is_placeholder(mail) else " Daha büyük kurumsal alım için bizimle iletişime geç."
        raise FlowError(f"Kurumsal faturada {tl(limit)} (KDV dahil) üstündeki tutarlara KDV tevkifatı uygulanır; bu tür fatura "
                        f"şu an sitede kesilemiyor. Tek seferde en çok {tl(limit)} yükleyebilirsin.{ask} Ödeme alınmadı, "
                        "sipariş oluşmadı.", 422)


async def gift_note(conn: AsyncConnection, owner_id: UUID, body: TopupIn) -> None:
    """Hediye kutusu isaretliyse izni siparisle ayni islemde yazar."""
    if body.gift_ok:
        await gift_consents.give(conn, owner_id, {**body.billing.model_dump(exclude_none=True), "phone": body.phone})


def _methods(ps, request: UUID | None) -> list[dict]:
    """Acik odeme sekilleri. Yoneticinin odeme isteginde (134) dogrudan havale yok: tutar paketten gelmez,
    havale siparisi yalniz paketle acilir (074); kart ve kurulusun EFT'si acik."""
    return [m for m in ps.methods() if not (request and m["direct"])]


async def billing_json(conn: AsyncConnection, billing: Billing, phone: str | None = None) -> str:
    """Kayda yazilan fatura bilgisi. Odemede yazilan cep telefonu da eklenir: entegratordeki musteri kaydina gider.
    139 kurulmamissa ilce ve telefon yazilmaz, odeme eskisi gibi yurur."""
    b = billing.model_dump(exclude_none=True)
    if phone:
        b["phone"] = phone
    if not await gift_consents.installed(conn):
        b = {k: v for k, v in b.items() if k not in ("district", "phone")}
    return json.dumps(b, ensure_ascii=False)


async def _open(conn: AsyncConnection, psp: str, oid: str, body: TopupIn, spend: str | None, request: UUID | None) -> dict:
    billing = await billing_json(conn, body.billing, body.phone)
    if request:
        return await _one(conn, "SELECT core.payment_request_start(%s, %s, %s, %s, %s::jsonb) AS id",
                          (request, psp, oid, body.amount_kurus, billing))
    return await _one(conn, "SELECT core.payment_start(%s, %s, %s, %s::jsonb, %s::jsonb) AS id",
                      (psp, oid, body.amount_kurus, billing, spend))


async def topup_preview(owner_id: UUID, body: TopupIn, prepare: Prepare | None = None, request: UUID | None = None) -> dict:
    """Odeme adiminin ozeti ve acik odeme sekilleri. Cekirdek gercekle ayni denetimleri yapar (hesap, paket, fatura
    bilgisi, ust sinir) ama kayit geri alinir: siparis, kredi ya da fatura bilgisi saklanmaz."""
    from app.legal import vat_split

    async with owner_tx(owner_id) as conn:
        async with conn.transaction() as tx:
            spend, label = await _spend(conn, prepare)
            r = await _open(conn, "onizleme", payments.new_merchant_oid(), body, spend, request)
            pay = await _one(conn, "SELECT bonus_kurus, to_jsonb(p) -> 'package' AS package FROM core.payments p WHERE id = %s", (r["id"],))
            bonus, pack = pay["bonus_kurus"], pay["package"] or {}
            raise Rollback(tx)
        offer = (await _one(conn, "SELECT core.credit_offer() AS o"))["o"]
        rate = float(offer.get("vat_rate") or 0)
        ps = await pay_settings.load(conn)
    net, vat = vat_split(body.amount_kurus, rate)
    return {"checkout": None, "summary": {"total": tl(body.amount_kurus), "net": tl(net), "vat": tl(vat),
                                          **({"bonus": tl(bonus)} if bonus else {}),
                                          **({"package": pack["name"]} if pack.get("name") else {}),
                                          **({"rights": rights(pack, offer.get("right_units")), "rights_note": rights_note(pack)} if pack.get("rights") else {}), **({"label": label} if label else {})},
            "methods": _methods(ps, request)}


async def topup_start(owner_id: UUID, body: TopupIn, user_ip: str, prepare: Prepare | None = None,
                      request: UUID | None = None) -> dict:
    """Kredi yukleme ya da (prepare varsa) tek bir ucretin odenmesi: odeme gelince kredi yazilir ve ucret hemen duser.
    Odeme sekli secilmemisse ozet (topup_preview). Secilmisse:
    1) cekirdek odeme kaydini acar (paket, sinirlar, hesap dogrulamasi orada denetlenir) ve isler;
    2) sekli alabilecek kurulustan formun adresini alir. Kredi burada yazilmaz: yalniz imzali bildirimle.
    Kurulus henuz hazir degilse hicbir sey yazilmaz, acik mesaj doner.
    request: yoneticinin odeme istegi (134); tutar istekten gelir, paket denetlenmez, sinirlar aynidir."""
    withholding_check(body)
    if body.method is None:
        return await topup_preview(owner_id, body, prepare, request)
    async with owner_tx(owner_id) as conn:
        ps = await pay_settings.load(conn)
    if body.method not in {m["id"] for m in _methods(ps, request)}:
        raise FlowError("Bu ödeme şekli şu an açık değil. Başka bir şekil seç.", 409)
    pv = ps.provider(body.method)
    if pv is None:
        x = await topup_preview(owner_id, body, prepare, request)
        direct = next(m["direct"] for m in ps.methods() if m["id"] == body.method)
        return {**x, "message": TRANSFER_PENDING_MSG if direct else PENDING_MSG}
    if pv.name == "havale":
        from app.credit import transfer
        return await transfer.start(owner_id, body, prepare)
    ad = payments.adapter(pv.name, test_mode=pv.test_mode)
    oid = payments.new_merchant_oid()
    async with owner_tx(owner_id) as conn:
        spend, label = await _spend(conn, prepare)
        pid = (await _open(conn, ad.name, oid, body, spend, request))["id"]
        await gift_note(conn, owner_id, body)
    base = get_settings().public_base_url.rstrip("/")
    back = f"{base}/odeme-sonuc/{oid}"
    b = body.billing
    try:
        co = await ad.start(payments.StartRequest(
            merchant_oid=oid, amount_kurus=body.amount_kurus, buyer_id=str(owner_id), email=b.email, name=b.name,
            phone=body.phone, address=b.address, city=b.city, user_ip=user_ip,
            basket_label=f"{label or 'Hizmet kredisi'} {tl(body.amount_kurus)}", ok_url=back, fail_url=back,
            callback_url=f"{base}/v1/payments/callback/{ad.name}", method=body.method))
    except payments.PspError as e:
        # Kayit acik kalir ve suresi dolunca kapanir; kullanici yeniden dener.
        log.error("odeme formu acilamadi psp=%s sekil=%s oid=%s: %s", ad.name, body.method, oid, e)
        raise FlowError("Ödeme formu şu an açılamadı. Biraz sonra yeniden dene.", 502) from e
    return {"payment_id": pid, "merchant_oid": oid, "checkout": {"kind": co.kind, "url": co.url}}


async def payment_status(conn: AsyncConnection, merchant_oid: str) -> dict:
    """Kullanici odeme sayfasindan donunce: durum yalniz bildirimden gelir; donus adresi hicbir sey yazmaz."""
    r = await _one(conn, """SELECT status, amount_kurus, invoice_status, psp, expires_at, spend, spend_result FROM core.payments
                             WHERE merchant_oid = %s""", (merchant_oid,))
    if not r:
        raise FlowError("Ödeme bulunamadı.", 404)
    out = {"status": r["status"], "status_label": _status_label(r), "amount": tl(r["amount_kurus"])}
    if (r["spend"] or {}).get("publish"):
        from app import fees       # bir isin ucreti (076): odendi mi, yayina girdi mi
        out |= {"intent_id": r["spend"]["ref_id"], "published": r["spend_result"] == "spent",
                "words": fees.words_for(r["spend"].get("price_key"))}
    if r["psp"] == "havale" and _waiting(r):
        from app.credit import transfer
        out["transfer"] = await transfer.details(conn, merchant_oid)
    return out


async def invoice_link(conn: AsyncConnection, merchant_oid: str) -> str:
    """Kesilmis faturanin PDF baglantisi (entegratorden; resmilesmeden birkac dakika sonra acilir)."""
    r = await _one(conn, """SELECT invoice_status, invoice_uuid, invoice_system FROM core.payments
                             WHERE merchant_oid = %s""", (merchant_oid,))
    if not r:
        raise FlowError("Ödeme bulunamadı.", 404)
    if r["invoice_status"] != "issued" or not r["invoice_uuid"] or not r["invoice_system"]:
        raise FlowError("Fatura henüz hazır değil.", 409)
    try:
        link = await invoices.invoicer().pdf_link(r["invoice_uuid"], r["invoice_system"])
    except (invoices.InvoicingOff, invoices.InvoiceError) as e:
        log.warning("fatura baglantisi alinamadi oid=%s: %s", merchant_oid, e)
        link = None
    if not link:
        raise FlowError("Fatura şu an açılamıyor; birkaç dakika sonra yeniden dene. Fatura e-postana da gönderilir.", 503)
    return link


async def refund_request(conn: AsyncConnection, lot_id: UUID) -> dict:
    """Kullanilmamis kredinin iadesi (cayma ve iade penceresi). Odeme kurulusuna istek isci isidir; havaleyle
    yuklenende finans yoneticisi parayi gonderen hesaba geri yollar (074)."""
    r = await _one(conn, "SELECT core.card_refund_request(%s) AS op", (lot_id,))
    return {"op_id": r["op"]}


# ---------------------------------------------------------------------------
# Odeme kurulusunun bildirimi (oturumsuz; yalniz imza dogrulanirsa yazilir)
# ---------------------------------------------------------------------------
class CallbackRejected(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status


def accepts(psp: str) -> bool:
    """Bu kurulusun bildirimi kabul edilir mi: anahtarlari girilmis her kurulus (asil degistirilince yarim kalan
    odemeler de kapanir). Deneme kurulusu yalniz N3_PSP=fake iken."""
    if psp not in payments.NAMES:
        return False
    if psp == "fake":
        return (get_settings().psp or "").lower() == "fake" and payments.configured("fake")
    return payments.configured(psp)


def browser_callback(psp: str) -> bool:
    """Sonucu kullanicinin tarayicisi mi getirir (iyzico callbackUrl). O zaman yanit yonlendirmedir."""
    return psp == "iyzico"


async def settle(psp: str, cb: payments.CallbackResult) -> str:
    """Dogrulanmis sonucu cekirdege yazar (n3_payments). Test bildirimi yalniz o kurulus test modundayken
    kabul edilir."""
    async with payments_tx() as conn:
        if cb.test_mode and psp != "fake" and not (await pay_settings.load(conn)).test_mode(psp):
            # Kurulusun test odemesi (magaza test modunda ya da canli modda deneme): para cekilmedi, kredi ve
            # fatura YAZILMAZ. Siparis "basarisiz" kapanir ve kurulusa OK donulur: yoksa kurulus dakikada bir
            # yeniden dener ve entegrasyonu "bildirim sorunu" sayar (PayTR canli moda gecisi test odemesinin
            # OK almasini bekler). Imza zaten dogrulandi; imzasi tutmayan bildirim buraya gelmez.
            cur = await conn.execute("SELECT core.payment_settle(%s, false, NULL, %s, %s) AS r",
                                     (cb.merchant_oid, cb.psp_ref, "test odemesi: kredi yazilmadi (canli mod)"))
            res = (await cur.fetchone())["r"]
            if res == "not_found":
                res = await deals.settle(conn, cb, ok=False, why="test odemesi (canli mod)")
            log.warning("canli modda test bildirimi: kredi yazilmadi, siparis kapandi psp=%s oid=%s sonuc=%s",
                        psp, cb.merchant_oid, res)
            return "test_ignored:" + res
        cur = await conn.execute("SELECT core.payment_settle(%s, %s, %s, %s, %s) AS r",
                                 (cb.merchant_oid, cb.ok, cb.paid_kurus, cb.psp_ref, cb.failure))
        res = (await cur.fetchone())["r"]
        if res == "not_found":              # kredi degil: bir islemin (siparis) odemesi (114)
            res = await deals.settle(conn, cb)
        elif res == "succeeded" and cb.test_mode and psp != "fake":
            # Test modunda kabul edilen test odemesi: para cekilmedi, gercek fatura kesilmez (132).
            # 132 kurulu degilse bildirim yine islenir (kredi kaybolmaz); fatura isi o zaman elle kapatilir.
            cur = await conn.execute("SELECT to_regprocedure('core.payment_mark_test(text)') IS NOT NULL AS ok")
            if (await cur.fetchone())["ok"]:
                await conn.execute("SELECT core.payment_mark_test(%s)", (cb.merchant_oid,))
                log.warning("test odemesi kredi yazdi, fatura kesilmeyecek psp=%s oid=%s", psp, cb.merchant_oid)
            else:
                log.error("test odemesi kredi yazdi ama 132 kurulu degil: fatura isi acik psp=%s oid=%s", psp, cb.merchant_oid)
    log.info("odeme sonucu psp=%s oid=%s sonuc=%s", psp, cb.merchant_oid, res)
    if res == "not_found":
        # Bizde olmayan siparis: kurulus tekrar denemesin diye yine onaylanir, gunlukte alarm olur.
        log.error("odeme bildirimi: siparis yok psp=%s oid=%s", psp, cb.merchant_oid)
    return res


async def handle_callback(psp: str, form: Mapping[str, str], headers: Mapping[str, str]) -> payments.CallbackResult:
    """Bildirimi dogrular (PayTR imza, iyzico sunucudan sorgu), sonucu cekirdege yazar (tekrar gelen bildirim bir
    sey yazmaz) ve sonucu dondurur: ack kurulusun bekledigi yanit, browser ise kullanicinin tarayicisi.
    Dogrulanamazsa hicbir sey yazilmaz."""
    if not accepts(psp):
        raise CallbackRejected(404, "bilinmeyen kurulus")
    ad = payments.adapter(psp)
    try:
        cb = await ad.verify_callback(form, headers)
    except payments.InvalidCallback as e:
        log.warning("odeme bildirimi reddedildi psp=%s neden=%s", psp, e)
        raise CallbackRejected(400, "gecersiz bildirim") from e
    except payments.PspError as e:
        log.error("odeme bildirimi dogrulanamadi psp=%s: %s", psp, e)
        raise CallbackRejected(503, "gecici") from e
    try:
        await settle(psp, cb)
    except PaymentsDisabled as e:
        # Kurulus yeniden dener (iyzico'da mutabakat sorar); kredi kaybolmaz. Ayar eksigi alarm olmali.
        log.error("odeme bildirimi islenemedi: N3_PAYMENTS_DATABASE_URL yok")
        raise CallbackRejected(503, "gecici") from e
    return cb
