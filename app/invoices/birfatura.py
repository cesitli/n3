"""BirFatura (E-Donustur) OutEBelgeV2 ile e-Arsiv / e-Fatura (059). Kaynak: developers.birfatura.com,
"OutEBelgeV2 API" (2026-10; alan listesi: developers-api.birfatura.com/api/portal/dokumanlar/outebelgev2-api).

Kimlik: her istekte X-Api-Key, X-Secret-Key, X-Integration-Key basliklari. Taban: https://uygulama.edonustur.com
Yanit zarfi: {"Success": bool, "Message": str, "Code": str, "Result": ...}.

Akis (bir odeme = bir fatura, tek satir "Hizmet kredisi"):
  1) Kurumsal alicida GetUserPK {"kn": VKN}: alici e-Fatura mukellefiyse PK etiketi doner -> e-Fatura (receiverTag);
     degilse e-Arsiv. Bireysel alici her zaman e-Arsiv; TCKN alinmaz, nihai tuketici numarasi gider.
  2) SendBasicInvoiceFromModel {"invoice": {...}}: ettn bizim verdigimiz kimlik (odeme kaydinda gonderimden once
     yazili). Belge numarasini entegrator verir (isDocumentNoAuto). Yanit: invoiceNo, pdfLink.
  3) Gonderim yanitsiz kalirsa ya da reddedilirse GetOutBoxDocumentByUUID ile ayni ETTN sorulur: fatura oradaysa
     kesilmis sayilir (cift fatura olmaz).
  PDF: GetPDFLinkByUUID {"uuids": [...], "systemType": "EARSIV"|"EFATURA"}; link resmilesmeden birkac dakika
  sonra acilir.

Canliya cikmadan once test hesabiyla (entegrasyon@birfatura.com) bir e-Arsiv ve bir e-Fatura kesilip yanit
alanlari (ozellikle GetOutBoxDocumentByUUID'deki belge numarasi alani) dogrulanmalidir.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from app.invoices import InvoiceError, InvoiceRequest, InvoiceResult, InvoicingOff, money

log = logging.getLogger("n3.invoices.birfatura")
TR = ZoneInfo("Europe/Istanbul")
SYSTEMS = ("EARSIV", "EFATURA")
# GIB belge numarasi: 3 harf/rakam on ek + yil + 9 haneli sira (ornek ABC2026000000001).
_GIB_NO = re.compile(r"^[A-Z0-9]{3}20\d{2}\d{9}$")
_NO_KEYS = ("invoiceNo", "InvoiceNo", "documentId", "DocumentId", "documentNo", "DocumentNo", "invoiceNumber",
            "InvoiceNumber", "eInvoiceId", "EInvoiceId", "documentNumber", "DocumentNumber")


def _get(d: Any, key: str) -> Any:
    """Zarf alanlari bazen kucuk harfle gelir (Success / success)."""
    if not isinstance(d, dict):
        return None
    if key in d:
        return d[key]
    low = key[:1].lower() + key[1:]
    return d.get(low)


def _invoice_no(doc: Any) -> str | None:
    """Belge numarasi: bilinen alan adlarindan, yoksa GIB bicimine uyan herhangi bir alandan."""
    if not isinstance(doc, dict):
        return None
    for k in _NO_KEYS:
        v = doc.get(k)
        if isinstance(v, str) and _GIB_NO.match(v.strip()):
            return v.strip()
    for v in doc.values():
        if isinstance(v, str) and _GIB_NO.match(v.strip()):
            return v.strip()
    return None


class BirFaturaInvoicer:
    name = "birfatura"

    def __init__(self, api_key: str, secret_key: str, integration_key: str, *,
                 base_url: str = "https://uygulama.edonustur.com", item_name: str = "Hizmet kredisi (ön ödeme)",
                 item_code: str = "N3-KREDI", person_tax_no: str = "11111111111",
                 client: httpx.AsyncClient | None = None):
        if not (api_key and secret_key and integration_key):
            raise InvoicingOff("BirFatura icin N3_BIRFATURA_API_KEY, N3_BIRFATURA_SECRET_KEY, "
                               "N3_BIRFATURA_INTEGRATION_KEY gerekli")
        self.headers = {"X-Api-Key": api_key, "X-Secret-Key": secret_key, "X-Integration-Key": integration_key,
                        "Content-Type": "application/json", "Accept": "application/json"}
        self.item_name, self.item_code, self.person_tax_no = item_name, item_code, person_tax_no
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=60.0)

    async def _post(self, method: str, body: dict[str, Any]) -> tuple[int, dict]:
        """(HTTP durumu, zarf). Ulasilamazsa ya da yanit okunamazsa InvoiceError (gecici)."""
        try:
            r = await self._client.post(f"/api/OutEBelgeV2/{method}", json=body, headers=self.headers)
        except httpx.HTTPError as e:
            raise InvoiceError(f"birfatura {method}: {type(e).__name__}") from e
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            if r.status_code >= 500 or r.status_code in (401, 403, 408, 429):
                raise InvoiceError(f"birfatura {method}: HTTP {r.status_code}")
            data = {"Success": False, "Message": f"HTTP {r.status_code}"}
        return r.status_code, data

    # --- alici ------------------------------------------------------------------------------------------
    async def receiver_tag(self, tax_id: str) -> str | None:
        """Kurumsal alici e-Fatura mukellefi mi: PK etiketi (yoksa None -> e-Arsiv)."""
        status, data = await self._post("GetUserPK", {"kn": tax_id})
        if status >= 500:
            raise InvoiceError(f"birfatura GetUserPK: HTTP {status}")
        if not _get(data, "Success"):
            return None
        tags = [x for x in (_get(data, "Result") or []) if isinstance(x, dict) and x.get("identifier")]
        pk = [x for x in tags if str(x.get("pkGbTurKod") or x.get("type2") or "").upper().startswith("PK")]
        chosen = (pk or tags or [None])[0]
        return str(chosen["identifier"]) if chosen else None

    def payload(self, req: InvoiceRequest, receiver_tag: str | None, today: datetime | None = None) -> dict[str, Any]:
        today = (today or datetime.now(timezone.utc)).astimezone(TR)
        net, gross = money(req.net_kurus), money(req.amount_kurus)
        company = req.kind == "company"
        inv: dict[str, Any] = {
            "orderCode": req.order_no,
            "orderDate": req.paid_at.astimezone(TR).date().isoformat(),
            "invoiceDate": today.date().isoformat(),
            "invoiceExplanation": ("Platform hizmetlerinde kullanılacak hizmet kredisi ön ödemesi. "
                                   f"Sipariş no: {req.order_no}"),
            "isDocumentNoAuto": True,
            "ettn": str(req.ettn),
            "billingName": req.name[:200],
            "billingAddress": req.address[:300],
            "billingCity": req.city[:60],
            "taxNo": (req.tax_id if company else self.person_tax_no) or self.person_tax_no,
            "email": req.email,
            "paymentType": "Kredi Kartı",
            "currency": "TRY",
            "currencyRate": 1,
            "totalPaidTaxExcluding": net,
            "totalPaidTaxIncluding": gross,
            "productsTotalTaxExcluding": net,
            "productsTotalTaxIncluding": gross,
            "orderDetails": [{
                "productCode": self.item_code,
                "productName": self.item_name,
                "productQuantityType": "Adet",
                "productQuantity": 1,
                "vatRate": int(round(req.vat_rate * 100)),
                "productUnitPriceTaxExcluding": net,
                "productUnitPriceTaxIncluding": gross,
            }],
        }
        # Entegratordeki musteri kaydi: ilce ve cep telefonu (05xx...). Yazilmadiysa alan hic gitmez.
        if req.district:
            inv["billingTown"] = req.district[:60]
        if req.phone:
            inv["billingMobilePhone"] = "0" + req.phone.removeprefix("+90")
        if company and req.tax_office:
            inv["taxOffice"] = req.tax_office[:80]
        if receiver_tag:
            inv["receiverTag"] = receiver_tag
        return {"invoice": inv}

    # --- kesme ------------------------------------------------------------------------------------------
    async def issue(self, req: InvoiceRequest) -> InvoiceResult:
        tag = None
        if req.kind == "company" and req.tax_id:
            try:
                tag = await self.receiver_tag(req.tax_id)
            except InvoiceError as e:
                return InvoiceResult(ok=False, error=str(e))
        system = "EFATURA" if tag else "EARSIV"
        try:
            status, data = await self._post("SendBasicInvoiceFromModel", self.payload(req, tag))
        except InvoiceError as e:
            # Gitmis olabilir: sonraki deneme once ayni ETTN'yi sorar.
            return InvoiceResult(ok=False, error=str(e))
        if _get(data, "Success"):
            res = _get(data, "Result") or {}
            return InvoiceResult(ok=True, invoice_no=_invoice_no(res), system=system)
        msg = str(_get(data, "Message") or _get(data, "Result") or "")[:200]
        # Reddedildi: ayni ETTN ile daha once kesilmis olabilir (yanitsiz kalan onceki gonderim).
        try:
            found = await self.find(req.ettn)
        except InvoiceError:
            found = None
        if found:
            return found
        log.error("BirFatura fatura reddi ettn=%s HTTP %s: %s", req.ettn, status, msg)
        if status >= 500:
            return InvoiceResult(ok=False, error=f"HTTP {status}: {msg}")
        return InvoiceResult(ok=False, error=msg or f"HTTP {status}", final=True)

    async def find(self, ettn: UUID) -> InvoiceResult | None:
        for system in SYSTEMS:
            status, data = await self._post("GetOutBoxDocumentByUUID", {"uuid": str(ettn), "systemType": system})
            if status >= 500:
                raise InvoiceError(f"birfatura GetOutBoxDocumentByUUID: HTTP {status}")
            res = _get(data, "Result")
            if _get(data, "Success") and res:
                doc = res[0] if isinstance(res, list) else res
                return InvoiceResult(ok=True, invoice_no=_invoice_no(doc), system=system)
        return None

    async def pdf_link(self, ettn: UUID, system: str) -> str | None:
        status, data = await self._post("GetPDFLinkByUUID", {"uuids": [str(ettn)], "systemType": system})
        if not _get(data, "Success"):
            return None
        for x in _get(data, "Result") or []:
            link = _get(x, "pdfLink")
            if isinstance(link, str) and link.startswith("https://"):
                return link
        return None
