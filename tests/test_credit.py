"""Hizmet kredisi: veritabani gerektirmeyen kurallar. Defter kurallari: db/tests/055_credit_test.sql;
uctan uca: tests/test_credit_db.py (N3_TEST_ADMIN_URL ile)."""
import pytest
from pydantic import ValidationError

from app import credit, payments
from app.payments import settings
from app.payments.fake import FakeAdapter, sign

SECRET = "s" * 40


def test_rule_text():
    assert credit.rule_text({"kind": "fixed", "amount_kurus": 2500}) == "25 TL"
    assert credit.rule_text({"kind": "percent", "bps": 500, "min_kurus": 1000, "max_kurus": 20000}) == \
        "İşin tutarının %5'i (en az 10 TL, en çok 200 TL)"
    assert credit.rule_text({"kind": "percent", "bps": 250}) == "İşin tutarının %2,5'i"
    assert credit.rule_text({"kind": "by_key", "field": "type_key", "amounts": {"berber": 3000, "dis": 15000},
                             "default_kurus": 5000}) == "İşin türüne göre 30 TL – 150 TL"
    assert credit.rule_text({"kind": "by_key", "field": "source", "amounts": {"a": 3000}}) == "30 TL"
    assert credit.rule_text(None) == "" and credit.rule_text({"kind": "x"}) == ""


ADR = {"email": "a@ornek.com", "address": "Atatürk Cad. No 1", "city": "Samsun"}


def test_billing():
    b = credit.Billing(name="  Ayşe   Yılmaz ", tax_id="1234567890", tax_office="Kadıköy", **ADR)
    assert b.name == "Ayşe Yılmaz" and b.tax_id is None and b.tax_office is None   # bireyde vergi bilgisi tutulmaz
    c = credit.Billing(kind="company", name="Örnek Ltd. Şti.", tax_id="1234567890", tax_office="Kadıköy", **ADR)
    assert c.tax_id == "1234567890"
    for bad in ({"kind": "company", "name": "Örnek Ltd"},                                   # VKN yok
                {"kind": "company", "name": "Örnek", "tax_id": "123", "tax_office": "X Y"},  # VKN 10 hane
                {"name": "x"}, {"name": "<b>Ayşe</b>"}, {"name": "Ayşe", "email": "yok"},
                {"name": "Ayşe", "email": "ayşe@ornek.com"},                                 # kurulus Turkce harf almaz
                {"name": "Ayşe", "address": None}, {"name": "Ayşe", "city": ""},
                {"name": "Ayşe", "tckn": "11111111111"}):                                    # TCKN istenmez
        with pytest.raises(ValidationError):
            credit.Billing(**{**ADR, **bad})
    t = credit.TopupIn(amount_kurus=25000, billing={"name": "Ayşe", **ADR}, phone="0532 111 22 33", accept_terms=True)
    assert t.phone == "+905321112233"
    with pytest.raises(ValidationError):   # kosullar onaylanmadan odeme baslamaz
        credit.TopupIn(amount_kurus=25000, billing={"name": "Ayşe", **ADR}, phone="05321112233", accept_terms=False)
    with pytest.raises(ValidationError):   # kurulus cep numarasi ister
        credit.TopupIn(amount_kurus=25000, billing={"name": "Ayşe", **ADR}, phone="0212 111 22 33", accept_terms=True)


async def test_fake_adapter_signature():
    ad = FakeAdapter(SECRET, "https://test/")
    form = ad.signed_form("N3ABCDEF12", "success", 25000)
    r = await ad.verify_callback(form, {})
    assert r.ok and r.paid_kurus == 25000 and r.merchant_oid == "N3ABCDEF12" and r.ack == "OK" and r.test_mode
    for k, v in (("total_amount", "26000"), ("status", "failed"), ("hash", "0" * 64), ("merchant_oid", "N3ABCDEF13")):
        with pytest.raises(payments.InvalidCallback):
            await ad.verify_callback({**form, k: v}, {})
    with pytest.raises(payments.InvalidCallback):
        await ad.verify_callback({**form, "merchant_oid": "N3-1;x"}, {})
    f = ad.signed_form("N3ABCDEF12", "failed", 25000)
    assert not (await ad.verify_callback(f, {})).ok
    assert sign("baska" * 8, "N3ABCDEF12", "success", 25000) != form["hash"]
    with pytest.raises(payments.PaymentsOff):     # kisa anahtarla deneme kurulusu acilmaz
        FakeAdapter("kisa", "https://test")


def test_adapter_selection(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("N3_PSP", "off")
    get_settings.cache_clear()
    st = settings.from_env()
    assert not st.ready and [m["id"] for m in st.methods()] == ["card", "eft"]
    monkeypatch.setenv("N3_PSP", "fake")
    monkeypatch.setenv("N3_PSP_FAKE_SECRET", SECRET)
    get_settings.cache_clear()
    st = settings.from_env()
    assert st.ready and st.provider("card").name == "fake" and payments.adapter("fake").name == "fake"
    o = payments.new_merchant_oid()
    assert o.isalnum() and len(o) == 32 and o != payments.new_merchant_oid()
    get_settings.cache_clear()


async def test_callback_rejected_without_writing(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("N3_PSP", "fake")
    monkeypatch.setenv("N3_PSP_FAKE_SECRET", SECRET)
    monkeypatch.setenv("N3_PAYMENTS_DATABASE_URL", "")
    monkeypatch.setenv("N3_PAYTR_MERCHANT_ID", "")
    get_settings.cache_clear()
    good = FakeAdapter(SECRET, "https://test").signed_form("N3ABCDEF12", "success", 100)
    with pytest.raises(credit.CallbackRejected) as e:          # anahtari girilmemis kurulus
        await credit.handle_callback("paytr", good, {})
    assert e.value.status == 404
    with pytest.raises(credit.CallbackRejected) as e:          # bilinmeyen kurulus
        await credit.handle_callback("baska", good, {})
    assert e.value.status == 404
    with pytest.raises(credit.CallbackRejected) as e:          # bozuk imza: veritabanina hic gidilmez
        await credit.handle_callback("fake", {**good, "hash": "0" * 64}, {})
    assert e.value.status == 400
    with pytest.raises(credit.CallbackRejected) as e:          # baglanti ayari yok: kurulus yeniden dener
        await credit.handle_callback("fake", good, {})
    assert e.value.status == 503
    get_settings.cache_clear()


def test_error_mapping():
    class _Diag:
        def __init__(self, m):
            self.message_primary = m

    class _E(Exception):
        def __init__(self, code, m=""):
            self.sqlstate, self.diag = code, _Diag(m)

    assert credit._err(_E("N3K01")).status == 402
    assert credit._err(_E("N3K04")).status == 409
    assert credit._err(_E("N3K05")).status == 403
    assert str(credit._err(_E("N3K06", "iade suresi gecti"))) == "İade süresi geçti."
    assert credit._err(_E("P0002")).status == 404 and credit._err(_E("22023")).status == 400
    with pytest.raises(_E):
        credit._err(_E("XX000"))
