"""Odeme iscisi (058, 059, 114): karta iade (kredi ve siparis), fatura kesme, mutabakat, zamanlanmis gorevler, denetim.

Calistirma (birkac dakikada bir; systemd timer ya da cron):
  cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.credit.worker
Baglanti: N3_PAYMENTS_DATABASE_URL (n3_payments rolu). Tek tur calisir ve cikar; ayni anda iki kopya zarar
vermez (isler SKIP LOCKED ile alinir, odeme sonucu cekirdekte bir kez yazilir).
"""
from __future__ import annotations

import asyncio
import logging
import socket

from app import deals, invoices, payments
from app.credit import CallbackRejected, accepts, settle
from app.db.pool import close_pool, payments_tx

log = logging.getLogger("n3.credit.worker")
WORKER = f"pay-{socket.gethostname()[:40]}"


async def refunds(limit: int = 20) -> dict[str, int]:
    """Karta iade isleri. Basarili: card_refund_settle(ok). Kesin hata ya da son deneme: settle(false) -> kredi
    ayni partiye geri yazilir. Gecici hata: geri cekilerek yeniden."""
    out = {"done": 0, "retry": 0, "failed": 0, "uncertain": 0}
    async with payments_tx() as conn:
        jobs = await (await conn.execute("SELECT * FROM core.payments_claim_refunds(%s, %s)", (WORKER, limit))).fetchall()
    for j in jobs:
        try:
            ad = payments.adapter(j["psp"])
            r = await ad.refund(j["merchant_oid"], j["psp_ref"], j["amount_kurus"], str(j["op_id"]).replace("-", ""))
        except payments.PaymentsOff as e:
            r = payments.RefundResult(ok=False, error=str(e), final=False)
        last = j["attempts"] >= j["max_attempts"]
        async with payments_tx() as conn:
            if r.uncertain:
                # Istek gitti, sonuc bilinmiyor: yinelemek cift iade, kredi geri yazmak cift odeme olabilir.
                # Is kapanir, iade acik kalir; denetim (payments_refunds_stuck) gosterir, finans elle bakar.
                await conn.execute("SELECT core.payments_job_finish(%s, 'failed', %s)",
                                   (j["job_id"], f"belirsiz, elle bakilmali: {r.error}"))
                log.error("karta iade belirsiz (elle bakilmali) psp=%s oid=%s: %s", j["psp"], j["merchant_oid"], r.error)
                out["uncertain"] += 1
            elif r.ok:
                await conn.execute("SELECT core.card_refund_settle(%s, true, %s)", (j["op_id"], r.psp_ref))
                await conn.execute("SELECT core.payments_job_finish(%s, 'done', NULL)", (j["job_id"],))
                out["done"] += 1
            elif r.final or last:
                await conn.execute("SELECT core.card_refund_settle(%s, false, NULL)", (j["op_id"],))
                await conn.execute("SELECT core.payments_job_finish(%s, 'failed', %s)", (j["job_id"], r.error))
                log.error("karta iade yapilamadi, kredi geri yazildi psp=%s oid=%s: %s", j["psp"], j["merchant_oid"], r.error)
                out["failed"] += 1
            else:
                await conn.execute("SELECT core.payments_job_finish(%s, 'retry', %s)", (j["job_id"], r.error))
                out["retry"] += 1
    return out


async def issue_invoices(limit: int = 20) -> dict[str, int]:
    """Fatura isleri (059). ETTN gonderimden once kayitlidir; yeniden denemede once entegratore sorulur, fatura
    oradaysa yalniz sonuc yazilir (cift fatura olmaz). Gecici hata: geri cekilerek yeniden (sinirsiz; denetim 6.
    gunde uyarir). Bilgi hatasi: odeme 'fatura kesilemedi' olur, is kapanir; finans duzeltip
    core.payments_invoice_requeue ile yeniden kuyruga alir ya da panelden kesip sonucu yazar."""
    out = {"issued": 0, "retry": 0, "failed": 0}
    try:
        inv = invoices.invoicer()
    except invoices.InvoicingOff:
        return out                                   # kapali: isler sirada bekler
    async with payments_tx() as conn:
        jobs = await (await conn.execute("SELECT * FROM core.payments_claim_invoices(%s, %s)", (WORKER, limit))).fetchall()
    for j in jobs:
        if j["invoice_status"] == "issued":
            async with payments_tx() as conn:
                await conn.execute("SELECT core.payments_job_finish(%s, 'done', 'zaten kesilmis')", (j["job_id"],))
            continue
        b = j["billing"] or {}
        req = invoices.InvoiceRequest(
            ettn=j["ettn"], order_no=j["merchant_oid"], paid_at=j["settled_at"], amount_kurus=j["amount_kurus"],
            net_kurus=j["net_kurus"], vat_kurus=j["vat_kurus"], vat_rate=float(j["vat_rate"]),
            kind=b.get("kind") or "person", name=b.get("name") or "", email=b.get("email") or "",
            address=b.get("address") or "", city=b.get("city") or "",
            district=b.get("district") or "", phone=b.get("phone") or "", tax_id=b.get("tax_id"),
            tax_office=b.get("tax_office"))
        try:
            res = await inv.find(req.ettn) if j["attempts"] > 1 else None
            if res is None:
                res = await inv.issue(req)
        except invoices.InvoiceError as e:
            res = invoices.InvoiceResult(ok=False, error=str(e))
        async with payments_tx() as conn:
            if res.ok:
                await conn.execute("SELECT core.payment_invoice_record(%s, true, %s, %s)",
                                   (j["payment_id"], res.invoice_no, res.system))
                await conn.execute("SELECT core.payments_job_finish(%s, 'done', NULL)", (j["job_id"],))
                out["issued"] += 1
            elif res.final:
                await conn.execute("SELECT core.payment_invoice_record(%s, false, NULL, NULL)", (j["payment_id"],))
                await conn.execute("SELECT core.payments_job_finish(%s, 'failed', %s)", (j["job_id"], res.error))
                log.error("fatura kesilemedi (finans bakmali) oid=%s: %s", j["merchant_oid"], res.error)
                out["failed"] += 1
            else:
                await conn.execute("SELECT core.payments_job_finish(%s, 'retry', %s)", (j["job_id"], res.error))
                out["retry"] += 1
    return out


async def reconcile(limit: int = 50) -> dict[str, int]:
    """Bildirimi gelmemis odemeleri kurulusa sor; sonuc varsa cekirdege yaz (ayni bildirim gibi; bir kez yazilir)."""
    out = {"settled": 0, "open": 0, "error": 0}
    async with payments_tx() as conn:
        rows = await (await conn.execute("SELECT * FROM core.payments_unsettled(%s)", (limit,))).fetchall()
        if await deals.installed(conn):
            rows += await (await conn.execute("SELECT * FROM core.deal_unsettled(%s)", (limit,))).fetchall()
    for p in rows:
        if not accepts(p["psp"]):
            out["error"] += 1
            continue
        try:
            res = await payments.adapter(p["psp"]).query(p["merchant_oid"])
        except payments.PspError as e:
            log.warning("mutabakat sorgusu basarisiz psp=%s oid=%s: %s", p["psp"], p["merchant_oid"], e)
            out["error"] += 1
            continue
        if res is None:
            out["open"] += 1
            continue
        try:
            await settle(p["psp"], res)
            out["settled"] += 1
        except CallbackRejected:
            out["error"] += 1
    return out


async def timers() -> dict[str, int]:
    async with payments_tx() as conn:
        rel = (await (await conn.execute("SELECT core.credit_release_expired() AS n")).fetchone())["n"]
        exp = (await (await conn.execute("SELECT core.credit_expire_due() AS n")).fetchone())["n"]
        stale = (await (await conn.execute("SELECT core.payment_expire_stale() AS n")).fetchone())["n"]
        if await deals.installed(conn):
            stale += (await (await conn.execute("SELECT core.deal_expire() AS n")).fetchone())["n"]
    return {"holds_released": rel, "lots_expired": exp, "payments_expired": stale}


async def audit() -> list[dict]:
    async with payments_tx() as conn:
        rows = await (await conn.execute("SELECT * FROM core.credit_audit()")).fetchall()
        rows += await (await conn.execute("SELECT * FROM core.payments_refunds_stuck()")).fetchall()
        if await deals.installed(conn):
            rows += await (await conn.execute("SELECT * FROM core.deal_stuck()")).fetchall()
    for r in rows:
        log.error("kredi denetimi: %s %s %s", r["check_name"], r["ref"], r["detail"])
    return rows


async def run_once() -> dict:
    out = {"refunds": await refunds(), "deal_refunds": await deals.refunds(WORKER), "reconcile": await reconcile(), "invoices": await issue_invoices(),
           "timers": await timers()}
    out["audit_issues"] = len(await audit())
    log.info("odeme iscisi: %s", out)
    return out


async def _main() -> None:
    try:
        await run_once()
    finally:
        await close_pool()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(_main())
