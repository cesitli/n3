"""Deneme fatura entegratoru (yalniz gelistirme ve test; N3_INVOICE=fake). Kestigi faturayi bellekte tutar."""
from __future__ import annotations

from uuid import UUID

from app.invoices import InvoiceRequest, InvoiceResult

_ISSUED: dict[UUID, InvoiceResult] = {}


class FakeInvoicer:
    name = "fake"

    async def issue(self, req: InvoiceRequest) -> InvoiceResult:
        if req.ettn in _ISSUED:
            return InvoiceResult(ok=False, error="ayni ETTN ile fatura zaten var", final=True)
        system = "EFATURA" if req.kind == "company" and (req.tax_id or "").endswith("01") else "EARSIV"
        res = InvoiceResult(ok=True, invoice_no=f"DNM{2026}{len(_ISSUED) + 1:09d}", system=system)
        _ISSUED[req.ettn] = res
        return res

    async def find(self, ettn: UUID) -> InvoiceResult | None:
        return _ISSUED.get(ettn)

    async def pdf_link(self, ettn: UUID, system: str) -> str | None:
        return f"https://deneme.invalid/fatura/{ettn}.pdf" if ettn in _ISSUED else None
