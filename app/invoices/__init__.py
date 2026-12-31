"""Fatura entegratoru adaptorleri (059). Ilk entegrator: BirFatura (e-Arsiv / e-Fatura).

Kredi yuklemesi on odemedir: fatura yuklemede kesilir (KDV o anda dogar). Her basarili odeme icin 055 bir
invoice_issue isi acar; odeme iscisi (app.credit.worker) bu isi entegratore gonderir.

Her adaptor uc is yapar:
  issue(req)            -> faturayi verilen ETTN ile keser (ETTN gonderimden once kayitlidir, hic degismez)
  find(ettn)            -> bu ETTN ile kesilmis fatura var mi (yanitsiz kalan gonderimden sonra cift fatura olmasin)
  pdf_link(ettn, sys)   -> kullanicinin faturayi gorecegi baglanti

N3_INVOICE=off iken fatura isleri sirada bekler; entegrator acilinca kesilir (VUK 231/5: 7 gun icinde).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.config import get_settings

NAMES = ("birfatura", "fake")


class InvoicingOff(RuntimeError):
    """N3_INVOICE=off ya da entegrator ayarlari eksik: fatura isleri bekler."""


class InvoiceError(RuntimeError):
    """Entegratore ulasilamadi ya da beklenmeyen yanit (gecici)."""


@dataclass(frozen=True)
class InvoiceRequest:
    ettn: UUID                 # faturanin kimligi; gonderimden once kayitli, yeniden denemede ayni
    order_no: str              # bizim siparis numaramiz (merchant_oid)
    paid_at: datetime          # odeme zamani (siparis tarihi)
    amount_kurus: int          # KDV dahil
    net_kurus: int             # KDV haric
    vat_kurus: int
    vat_rate: float            # 0.20
    kind: str                  # person | company
    name: str
    email: str
    address: str
    city: str
    tax_id: str | None = None  # kurumda 10 haneli VKN
    tax_office: str | None = None
    district: str = ""
    phone: str = ""            # +905xxxxxxxxx; entegratordeki musteri kaydi icin


@dataclass(frozen=True)
class InvoiceResult:
    ok: bool
    invoice_no: str | None = None
    system: str | None = None  # EARSIV | EFATURA
    error: str | None = None
    final: bool = False        # True: bilgi hatasi, yinelemek duzeltmez (finans bakar)


class Invoicer(Protocol):
    name: str

    async def issue(self, req: InvoiceRequest) -> InvoiceResult: ...

    async def find(self, ettn: UUID) -> InvoiceResult | None: ...

    async def pdf_link(self, ettn: UUID, system: str) -> str | None: ...


def money(kurus: int) -> float:
    """Kurus -> entegratorun ondalik tutari (iki hane)."""
    return round(kurus / 100, 2)


def invoicer(name: str | None = None) -> Invoicer:
    s = get_settings()
    name = (name or s.invoice or "off").lower()
    if name == "fake":
        from app.invoices.fake import FakeInvoicer
        return FakeInvoicer()
    if name == "birfatura":
        from app.invoices.birfatura import BirFaturaInvoicer
        return BirFaturaInvoicer(s.birfatura_api_key, s.birfatura_secret_key, s.birfatura_integration_key,
                                 base_url=s.birfatura_base_url, item_name=s.invoice_item_name,
                                 item_code=s.invoice_item_code, person_tax_no=s.invoice_person_tax_no)
    raise InvoicingOff(f"fatura entegratoru kapali ya da bilinmiyor: {name}")


def enabled() -> bool:
    try:
        invoicer()
    except InvoicingOff:
        return False
    return True
