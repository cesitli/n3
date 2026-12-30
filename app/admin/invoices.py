"""Yonetim › faturalar (veritabani: 133_admin_invoices.sql). Yalniz finans yoneticisi.

- Liste: ilgilenilmesi gerekenler (kesilemedi, sirada, panelde iptal edildi) ve son kesilenler.
- "Yeniden kes": kesilemeyen ya da iptal edilen faturayi yeniden siraya koyar; istenirse fatura bilgisi duzeltilir.
  Faturayi odeme iscisi keser (app.credit.worker); burada entegratore bir sey gonderilmez.
- "Panelde iptal ettim": entegrator panelinde iptal edilen faturayi burada da iptal yazar. Kesilmis e-Arsiv faturasi
  degistirilemez; iptal entegrator panelinde yapilir.
- Kendi odemesinin fatura bilgisini degistiremez (baska bir finans yoneticisi yapar)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection
from pydantic import Field

from app import invoices
from app.admin import _q, _Reason
from app.agent.flow import FlowError
from app.cashbook import tl
from app.config import get_settings
from app.credit import Billing, _when

STATUS = {"pending": "Sırada", "failed": "Kesilemedi", "cancelled": "Panelde iptal edildi", "issued": "Kesildi"}
SYSTEM = {"EARSIV": "e-Arşiv", "EFATURA": "e-Fatura"}
PSP = {"paytr": "Kart (PayTR)", "iyzico": "Kart (iyzico)", "havale": "Havale", "fake": "Deneme"}
Why = Annotated[str, Field(min_length=3, max_length=300)]


def mode() -> dict:
    """Sunucudaki fatura ayari: kapaliyken isler sirada bekler (kaybolmaz)."""
    m = (get_settings().invoice or "off").lower()
    note = {"off": "Fatura kesimi sunucuda kapalı (N3_INVOICE=off). Faturalar sırada bekliyor, açılınca kesilir.",
            "fake": "Fatura kesimi deneme modunda (N3_INVOICE=fake): gerçek fatura kesilmez."}.get(m)
    return {"mode": m, "note": note}


def _item(r: dict) -> dict:
    late = r.get("invoice_status") in ("pending", "failed") and r.get("settled_at") and \
        _age_days(r["settled_at"]) >= 6
    return {"id": str(r["id"]), "oid": r["merchant_oid"], "amount": tl(r["amount_kurus"]), "psp": PSP.get(r["psp"], r["psp"]),
            "paid_on": _when(r.get("settled_at")), "name": r.get("billing_name") or "",
            "kind": "Kurumsal" if r.get("billing_kind") == "company" else "Bireysel",
            "status": r.get("invoice_status") or "issued", "status_label": STATUS.get(r.get("invoice_status") or "issued", ""),
            "invoice_no": r.get("invoice_no"), "system": SYSTEM.get(r.get("invoice_system") or "", None),
            "invoiced_on": _when(r.get("invoiced_at")), "mine": bool(r.get("mine")), "late": bool(late),
            "refunded": tl(r["refunded_kurus"]) if r.get("refunded_kurus") else None}


def _age_days(ts) -> float:
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    return (datetime.now(timezone.utc) - ts).total_seconds() / 86400


async def installed(conn: AsyncConnection) -> bool:
    return bool((await _q(conn, "SELECT to_regprocedure('core.admin_invoices()') IS NOT NULL AS ok"))[0]["ok"])


async def view(conn: AsyncConnection) -> dict | None:
    """Ekranin fatura bolumu (finance). 133 kurulmamissa None: bolum hic gorunmez."""
    if not await installed(conn):
        return None
    x = (await _q(conn, "SELECT core.admin_invoices() AS x"))[0]["x"]
    open_ = []
    for r in x["open"]:
        it = _item(r)
        b = r.get("billing") or {}
        it.update({
            "billing": {k: b.get(k) for k in ("kind", "name", "email", "tax_id", "tax_office", "address", "city")},
            "error": (r.get("last_error") or None) if r["invoice_status"] == "failed" or r.get("job_status") in ("failed", "dead") else None,
            "queued": r.get("job_status") in ("pending", "running"),
            "next_try": _when(r.get("run_at")) if r.get("job_status") == "pending" and r.get("attempts") else None,
            "attempts": r.get("attempts") or 0})
        open_.append(it)
    return {**mode(), "open": open_, "recent": [_item(r) for r in x["recent"]], "counts": x["counts"]}


class RequeueIn(_Reason):
    reason: Why
    billing: Billing | None = None       # verilirse fatura bu bilgiyle kesilir


class CancelledIn(_Reason):
    reason: Why


async def requeue(conn: AsyncConnection, payment_id: UUID, body: RequeueIn) -> dict:
    b = json.dumps(body.billing.model_dump(exclude_none=True), ensure_ascii=False) if body.billing else None
    r = await _q(conn, "SELECT core.admin_invoice_requeue(%s, %s::jsonb, %s) AS st", (payment_id, b, body.reason))
    return {"ok": True, "status": r[0]["st"]}


async def cancelled(conn: AsyncConnection, payment_id: UUID, body: CancelledIn) -> dict:
    r = await _q(conn, "SELECT core.admin_invoice_cancelled(%s, %s) AS st", (payment_id, body.reason))
    return {"ok": True, "status": r[0]["st"]}


async def pdf_ref(conn: AsyncConnection, payment_id: UUID) -> dict:
    """Kesilmis faturanin ETTN'si ve turu; baglanti veritabani islemi bittikten sonra entegratorden alinir."""
    return (await _q(conn, "SELECT core.admin_invoice_pdf(%s) AS r", (payment_id,)))[0]["r"]


async def pdf_link(ref: dict) -> str:
    if not ref.get("system"):
        raise FlowError("Faturanın türü kayıtlı değil; PDF'e entegratör panelinden bak.", 409)
    try:
        link = await invoices.invoicer().pdf_link(UUID(str(ref["ettn"])), ref["system"])
    except invoices.InvoicingOff as e:
        raise FlowError("Fatura kesimi sunucuda kapalı; PDF'e entegratör panelinden bak.", 503) from e
    except invoices.InvoiceError:
        link = None
    if not link:
        raise FlowError("Fatura PDF'i şu an alınamadı; birkaç dakika sonra yeniden dene ya da entegratör panelinden bak.", 503)
    return link
