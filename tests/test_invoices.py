"""Fatura entegratoru (BirFatura OutEBelgeV2): istek bicimi, e-Arsiv / e-Fatura secimi, cift fatura onlemi
(ayni ETTN sorulur), hata siniflari, PDF baglantisi. Ag yok: istekler httpx.MockTransport ile karsilanir."""
import json
from datetime import datetime, timezone
from uuid import UUID

import httpx
import pytest

from app import invoices
from app.invoices.birfatura import BirFaturaInvoicer

ETTN = UUID("0f8fad5b-d9cb-469f-a165-70867728950e")
PERSON = invoices.InvoiceRequest(
    ettn=ETTN, order_no="N3ABCDEF0123456789", paid_at=datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc),
    amount_kurus=25000, net_kurus=20833, vat_kurus=4167, vat_rate=0.2, kind="person", name="Ayşe Yılmaz",
    email="ayse@ornek.com", address="Atatürk Cad. No 1", city="Samsun")
COMPANY = invoices.InvoiceRequest(
    ettn=ETTN, order_no="N3ABCDEF0123456789", paid_at=datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc),
    amount_kurus=100000, net_kurus=83333, vat_kurus=16667, vat_rate=0.2, kind="company", name="Örnek Ltd. Şti.",
    email="muhasebe@ornek.com", address="Sanayi Mah. 5", city="Ankara", tax_id="1234567801", tax_office="Çankaya")


def bf(handler):
    return BirFaturaInvoicer("ak", "sk", "ik", client=httpx.AsyncClient(
        base_url="https://uygulama.edonustur.com", transport=httpx.MockTransport(handler)))


def ok(result, code=200):
    return httpx.Response(code, json={"Success": True, "Message": "OK", "Code": "200", "Result": result})


def fail(msg, code=400):
    return httpx.Response(code, json={"Success": False, "Message": msg, "Code": str(code), "Result": None})


async def test_person_earsiv_request():
    seen = []

    def h(req: httpx.Request):
        seen.append(req)
        return ok({"invoiceNo": "N3A2026000000001", "pdfLink": "https://x/pdf"})
    res = await bf(h).issue(PERSON)
    assert res.ok and res.invoice_no == "N3A2026000000001" and res.system == "EARSIV"
    assert len(seen) == 1                                     # bireyde etiket sorgusu yok
    r = seen[0]
    assert r.url.path == "/api/OutEBelgeV2/SendBasicInvoiceFromModel"
    assert r.headers["X-Api-Key"] == "ak" and r.headers["X-Secret-Key"] == "sk" and r.headers["X-Integration-Key"] == "ik"
    inv = json.loads(r.content)["invoice"]
    assert inv["ettn"] == str(ETTN) and inv["isDocumentNoAuto"] is True and "receiverTag" not in inv
    assert inv["taxNo"] == "11111111111" and "taxOffice" not in inv            # TCKN alinmaz
    assert inv["orderDate"] == "2027-01-01"                                    # Istanbul saatiyle
    assert inv["totalPaidTaxExcluding"] == 208.33 and inv["totalPaidTaxIncluding"] == 250.0
    line = inv["orderDetails"][0]
    assert line["vatRate"] == 20 and line["productQuantity"] == 1
    assert line["productUnitPriceTaxExcluding"] == 208.33 and line["productUnitPriceTaxIncluding"] == 250.0
    assert line["productCode"] == "N3-KREDI"


async def test_customer_record_gets_district_and_phone():
    """Entegratordeki musteri kaydi: ilce ve telefon gider; yazilmadiysa alan hic gitmez."""
    from dataclasses import replace
    inv = bf(lambda r: ok({})).payload(replace(PERSON, district="İlkadım", phone="+905321112233"), None)["invoice"]
    assert inv["billingTown"] == "İlkadım" and inv["billingMobilePhone"] == "05321112233" and inv["billingCity"] == "Samsun"
    assert not {"billingTown", "billingMobilePhone"} & set(bf(lambda r: ok({})).payload(PERSON, None)["invoice"])


async def test_company_efatura_when_registered():
    seen = []

    def h(req: httpx.Request):
        seen.append(req.url.path.rsplit("/", 1)[-1])
        if req.url.path.endswith("GetUserPK"):
            assert json.loads(req.content) == {"kn": "1234567801"}
            return ok([{"identifier": "urn:mail:gb@ornek.com", "pkGbTurKod": "GB"},
                       {"identifier": "urn:mail:defaultpk@ornek.com", "pkGbTurKod": "PK"}])
        inv = json.loads(req.content)["invoice"]
        assert inv["receiverTag"] == "urn:mail:defaultpk@ornek.com"
        assert inv["taxNo"] == "1234567801" and inv["taxOffice"] == "Çankaya"
        return ok({"invoiceNo": "N3A2026000000002"})
    res = await bf(h).issue(COMPANY)
    assert res.ok and res.system == "EFATURA" and seen == ["GetUserPK", "SendBasicInvoiceFromModel"]


async def test_company_earsiv_when_not_registered():
    def h(req: httpx.Request):
        if req.url.path.endswith("GetUserPK"):
            return ok([])
        assert "receiverTag" not in json.loads(req.content)["invoice"]
        return ok({"invoiceNo": "N3A2026000000003"})
    res = await bf(h).issue(COMPANY)
    assert res.ok and res.system == "EARSIV"


async def test_rejected_but_already_issued_is_found():
    """Onceki gonderim yanitsiz kalmisti; ayni ETTN ikinci kez reddedilir, fatura bulunur: cift fatura yok."""
    calls = []

    def h(req: httpx.Request):
        m = req.url.path.rsplit("/", 1)[-1]
        calls.append(m)
        if m == "SendBasicInvoiceFromModel":
            return fail("Bu ETTN ile belge mevcut")
        body = json.loads(req.content)
        if body["systemType"] == "EARSIV":
            return ok([{"uuid": str(ETTN), "documentId": "N3A2026000000004"}])
        return ok([])
    res = await bf(h).issue(PERSON)
    assert res.ok and res.invoice_no == "N3A2026000000004" and res.system == "EARSIV"
    assert calls == ["SendBasicInvoiceFromModel", "GetOutBoxDocumentByUUID"]


async def test_rejected_data_error_is_final():
    def h(req: httpx.Request):
        if req.url.path.endswith("SendBasicInvoiceFromModel"):
            return fail("billingCity zorunlu")
        return ok([])
    res = await bf(h).issue(PERSON)
    assert not res.ok and res.final and "billingCity" in res.error


async def test_server_error_and_timeout_retry():
    def h500(req: httpx.Request):
        if req.url.path.endswith("SendBasicInvoiceFromModel"):
            return fail("hata", 500)
        return ok([])
    res = await bf(h500).issue(PERSON)
    assert not res.ok and not res.final

    def htimeout(req: httpx.Request):
        raise httpx.ReadTimeout("zaman asimi", request=req)
    res = await bf(htimeout).issue(PERSON)
    assert not res.ok and not res.final                       # sonraki deneme once ETTN'yi sorar

    def hauth(req: httpx.Request):
        return httpx.Response(401, text="Unauthorized")
    res = await bf(hauth).issue(PERSON)
    assert not res.ok and not res.final                       # anahtar duzeltilince yeniden


async def test_find_and_pdf_link():
    def h(req: httpx.Request):
        m = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content)
        if m == "GetOutBoxDocumentByUUID":
            return ok([{"InvoiceNumber": "N3A2026000000005"}]) if body["systemType"] == "EFATURA" else ok([])
        assert m == "GetPDFLinkByUUID" and body == {"uuids": [str(ETTN)], "systemType": "EFATURA"}
        return ok([{"uuid": str(ETTN), "pdfLink": "https://pdf.edonustur.com/x.pdf", "success": "true"}])
    inv = bf(h)
    found = await inv.find(ETTN)
    assert found.ok and found.system == "EFATURA" and found.invoice_no == "N3A2026000000005"
    assert await inv.pdf_link(ETTN, "EFATURA") == "https://pdf.edonustur.com/x.pdf"

    def none(req: httpx.Request):
        return ok([])
    assert await bf(none).find(ETTN) is None

    def down(req: httpx.Request):
        return httpx.Response(503, text="bakim")
    with pytest.raises(invoices.InvoiceError):
        await bf(down).find(ETTN)


def test_settings_gate(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("N3_INVOICE", "birfatura")
    monkeypatch.setenv("N3_BIRFATURA_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert not invoices.enabled()
        monkeypatch.setenv("N3_BIRFATURA_API_KEY", "a")
        monkeypatch.setenv("N3_BIRFATURA_SECRET_KEY", "b")
        monkeypatch.setenv("N3_BIRFATURA_INTEGRATION_KEY", "c")
        get_settings.cache_clear()
        assert invoices.enabled() and invoices.invoicer().name == "birfatura"
        monkeypatch.setenv("N3_INVOICE", "off")
        get_settings.cache_clear()
        assert not invoices.enabled()
    finally:
        get_settings.cache_clear()
