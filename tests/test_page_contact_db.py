"""Sayfadaki iletisim ve yayin suresi (084): isletme yazdigi telefonu ve adresi acar, degistirir, gizler; sure bitince
iletisim ve formlar kapanir, yenileyince ayni adreste yeniden acilir."""
import uuid

import psycopg
import pytest

from app import catalog
from app.agent import booking, typebuild
from app.screens import compose
from tests.test_booking_db import SETUP
from tests.test_credit_db import client  # noqa: F401
from tests.test_flow_db import ADMIN
from tests.test_flow_db import client as _client  # noqa: F401
from tests.test_listing_fee_db import _callback, _pay, _q, _verify
from tests.test_page_fees_db import PAGE, _attrs, _face, _price, _save, _slots, _start, closed  # noqa: F401
from tests.test_sponsored_db import _topup

needs_db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
CONTACT = {"phone": "0362 123 45 67", "address": "Cumhuriyet Cad. No: 12/3"}
WITH = {**SETUP, "contact": CONTACT}


def _expire(lid, days: float):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', now() + make_interval(secs => %s)) WHERE id = %s",
                  (days * 86400, lid))


async def _view(cl, iid):
    return (await cl.get(f"/v1/jobs/{iid}/booking")).json()


# --- kurallar (veritabani yok) ------------------------------------------------------------------
@pytest.mark.parametrize(("said", "kept", "text"), [
    ("0532 123 45 67", "+905321234567", "0532 123 45 67"), ("+90 (362) 123 45 67", "+903621234567", "0362 123 45 67"),
    ("0850 123 45 67", "+908501234567", "0850 123 45 67"), ("444 1 234", "4441234", "444 1 234")])
def test_business_phone(said, kept, text):
    assert booking.business_phone(said) == kept and booking.phone_text(kept) == text


def test_contact_is_checked_and_hidden_parts_stay_private():
    for bad in ({"phone": "123"}, {"phone": "0900 123 45 67"}, {"address": "www.site.com yanı"}, {"address": "Ara: 0532 123 45 67"}):
        with pytest.raises(ValueError):
            booking.Contact.model_validate(bad)
    assert booking.Contact(**CONTACT, show_phone=False).shown() == {"address": CONTACT["address"]}
    s = booking.Setup.model_validate({**SETUP, "contact": {**CONTACT, "show_address": False}})
    row = {"role_name": "isletme", "role_label": "İşletme", "role_edge_id": uuid.uuid4(), "role_sensitive": False}
    attrs = booking._listing_attrs(s, row, None)
    assert attrs["contact"] == {"phone": "+903621234567"} and CONTACT["address"] not in str(attrs)   # gizlenen, kayitta hic yok
    assert s.config()["contact"]["address"] == CONTACT["address"]                     # formda durur
    assert "contact" not in booking._listing_attrs(s, {**row, "role_sensitive": True}, None)


def test_many_options_of_one_field_can_be_chosen_together():
    f = [catalog.FieldDef("boy", "Tırnak uzunluğu", "choice", options=("Uzun", "Kısa")), catalog.FieldDef("renk", "Renk", "text"),
         catalog.FieldDef("sure", "Kalıcılık", "number", unit="gün")]
    s = booking.Service.model_validate({"name": "Protez tırnak", "specs": [{"k": "boy", "label": "x", "v": ["Uzun", "Kısa"]},
                                        {"k": "renk", "label": "y", "v": ["Mavi", "Kırmızı"]}]})
    booking.apply_fields(s, f)
    assert [x.v for x in s.specs] == [["Uzun", "Kısa"], ["Mavi", "Kırmızı"]]
    one = booking.Service.model_validate({"name": "Protez tırnak", "specs": [{"k": "boy", "label": "x", "v": ["Uzun"]}]})
    booking.apply_fields(one, f)
    assert one.specs[0].v == "Uzun"
    with pytest.raises(ValueError, match="Kalıcılık"):
        booking.apply_fields(booking.Service.model_validate({"name": "Oje", "specs": [{"k": "sure", "label": "x", "v": ["10", "20"]}]}), f)


@pytest.fixture
def nails():
    catalog.set_current(None)
    oje = catalog.remember(catalog.make_type("deneme_kalici_oje", {
        "label": "Kalıcı oje", "item_words": ["kalıcı oje", "oje", "tırnak", "tırnak bakımı"], "origin": {"by": "model"}, "tier": "emerging",
        "fields": [{"id": "renk", "label": "Renk", "type": "multi", "options": ["Mavi", "Kırmızı"]}]}))
    salon = catalog.remember(catalog.make_type("deneme_nail_art", {"label": "Nail art stüdyosu", "origin": {"by": "model"}, "offerings": [
        {"name": "Protez tırnak", "minutes": 90}, {"name": "Tırnak süsü", "minutes": 30, "goods": True}]}))
    yield oje, salon
    catalog.set_current(None)


def test_item_does_not_take_another_items_type(nails):
    assert catalog.kind_for("Kırmızı oje") is nails[0] and catalog.kind_for("Kalıcı oje") is nails[0]
    assert catalog.kind_for("Protez tırnak") is None and catalog.kind_for("Tırnak bakımı ve manikür") is None


def test_offerings_of_a_service_business_are_services(nails, monkeypatch):
    oje, salon = nails
    assert booking.item_nature("Kalıcı oje", oje) is True                       # alanlari olan, alinip satilmayan tur
    assert booking.item_nature("Protez tırnak", None, salon) is True            # hizmet turunun hazir sunulani
    assert booking.item_nature("Tırnak süsü", None, salon) is False             # kayit urun diyor
    assert booking.item_nature("Slim fit gömlek", catalog.kind_for("Slim fit gömlek"), salon) is False
    assert booking.item_nature("Bambaşka bir şey", None, salon) is None
    firin = catalog.make_type("deneme_firin", {"label": "Fırın", "offerings": [{"name": "Ekmek", "minutes": 30}]})
    assert booking.item_nature("Ekmek", None, firin) is None                    # urun satabilen tur: kullanici isaretler
    out = typebuild.TypeOut.model_validate({"label": "Fırın", "offerings": [{"name": "Ekmek", "goods": True}, {"name": "Pasta süsleme", "goods": False}]})
    assert [x["goods"] for x in typebuild.offers_from(out)] == [True, False]


def test_form_error_names_the_field():
    raw = {**SETUP, "services": [{"name": "Fön", "minutes": 30, "price_try": -5}], "business_name": "A", "step": 7}
    with pytest.raises(ValueError) as e:
        booking.Setup.model_validate(raw)
    said = [booking.setup_error(x, raw) for x in e.value.errors()]
    assert "Sayfa adı: eksik ya da çok kısa" in said and "Fön, fiyat: en az 0 olmalı" in said
    assert not any("should" in x or "Input" in x for x in said)


@pytest.mark.parametrize(("offer", "ended", "text"), [
    ({"name": "Kalıcı oje"}, False, "İstekleri sayfanın sahibi yanıtlar."), ({"name": "Kalıcı oje"}, True, None),
    ({"name": "Kalıcı oje", "price_try": 0}, True, "Fiyatları sayfanın sahibi kendisi yazdı."),
    ({"name": "Kalıcı oje", "variants": [{"name": "Uzun", "price_try": 400}]}, False,
     "Fiyatları sayfanın sahibi kendisi yazdı. İstekleri o yanıtlar.")])
def test_price_note_only_when_there_is_a_price(offer, ended, text):
    s = compose._business({"title": "Nail Art", "ended": ended}, {"offerings": [offer]}, False)
    assert next((b.text for b in s.head if b.id == "price_note"), None) == text


# --- uctan uca ----------------------------------------------------------------------------------
@needs_db
async def test_owner_opens_edits_and_hides_the_contact(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    r = await _save(cl, iid, {**SETUP, "contact": {"phone": "12"}})
    assert r.status_code == 422 and "telefon" in r.json()["detail"]
    lid = (await _save(cl, iid, WITH)).json()["listing_id"]
    x = await _face(cl, lid)
    assert x["business"]["contact"] == {"phone": "+903621234567", "phone_text": "0362 123 45 67", "address": CONTACT["address"]}
    assert next(b for b in x["screen"]["blocks"] if b["type"] == "contact")["phone"] == "+903621234567"
    page = (await cl.get(x["url"].split("://", 1)[1].partition("/")[2].join(["/", ""]))).text
    assert "tel:+903621234567" in page and '"telephone": "+903621234567"' in page and "streetAddress" in page
    card = await cl.get(f"/a2a/is/{lid}/.well-known/agent-card.json")
    assert card.status_code == 200 and "3621234567" not in card.text and "Cumhuriyet" not in card.text
    # yayindaki sayfada once taslak, sonra yayin
    home = {**SETUP, "contact": {**CONTACT, "show_address": False}}          # evden calisiyor
    r = await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": home, "draft": True})
    assert {"op": "-", "label": "Açık adres", "detail": "sayfada görünmeyecek"} in r.json()["draft"]["changes"]
    assert "address" in (await _face(cl, lid))["business"]["contact"]
    await _save(cl, iid, home)
    assert "address" not in _attrs(lid)["contact"] and (await _view(cl, iid))["setup"]["contact"]["address"] == CONTACT["address"]
    # isletme sayfasinda telefon gizlenmez, telefonsuz sayfa yayinlanmaz (13.11 v1.40)
    for no in ({**CONTACT, "show_phone": False}, {"address": CONTACT["address"]}, None):
        r = await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": {**SETUP, "contact": no}, "publish": True})
        assert r.status_code == 422 and "telefon" in r.json()["detail"]
    assert (await _face(cl, lid))["business"]["contact"]["phone"] == "+903621234567"
    ev = [p["shows"] for (p,) in _q("SELECT payload FROM core.events WHERE intent_id = %s AND kind = 'contact_consent' ORDER BY created_at", iid)]
    assert ev == [["address", "phone"], ["phone"]]


@needs_db
async def test_hidden_contact_opens_only_when_the_owner_renews(client):  # noqa: F811
    """Kuraldan once yayinlanmis, telefonu gizli sayfa: suresi uzatilinca oldugu gibi kalir; bitince yeni sartlar ve formda
    gorulen numarayla acilir."""
    cl = client
    iid = await _start(cl)
    lid = (await _save(cl, iid, WITH)).json()["listing_id"]
    _q("""UPDATE core.intents SET constraints = jsonb_set(constraints, '{booking,contact,show_phone}', 'false') WHERE id = %s RETURNING id""", iid)
    _q("UPDATE core.nodes SET attributes = (attributes - 'contact') || '{\"search\": false}' WHERE id = %s RETURNING id", lid)
    _q("""UPDATE core.edges SET attributes = jsonb_set(attributes, '{booking_terms,v}', '"b3"') WHERE id =
          (SELECT role_edge_id FROM core.intents WHERE id = %s) RETURNING id""", iid)
    v = await _view(cl, iid)
    assert v["terms_needed"] and v["contact_open"] and "Evden çalışıyorsan" in " ".join(v["terms"]) and "Google" in v["terms"][0]
    _expire(lid, 3)
    url = f"/v1/jobs/{iid}/booking/renew"
    assert (await cl.post(url, json={})).status_code == 200                             # uzatma hicbir seyi acmaz
    assert "contact" not in _attrs(lid) and _attrs(lid)["search"] is False
    _expire(lid, -1)
    r = await cl.post(url, json={"accept_terms": True})
    assert r.status_code == 422 and "numaranı kontrol" in r.json()["detail"] and "contact" not in _attrs(lid)
    r = await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": WITH, "publish": True})
    assert r.status_code == 412                                                         # sartlar yenilendi
    r = await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": WITH, "publish": True, "accept_terms": True})
    assert r.status_code == 200 and r.json()["listing_id"] == lid
    assert _attrs(lid)["contact"]["phone"] == "+903621234567" and _attrs(lid)["search"] is True


def test_role_page_and_link_only_page_keep_their_own_terms():
    row = {"role_name": "isletme", "role_sensitive": False, "constraints": {}}
    role = {**row, "constraints": {"page": "role"}}
    assert booking.shows_contact(row) and not booking.shows_contact(role) and not booking.shows_contact({**row, "role_sensitive": True})
    assert booking._contact_gap(None, row) and booking._contact_gap(None, role) is None
    assert "yalnız sen yazıp açarsan" in booking.page_terms(False, False)[1] and "çıkmaz" in booking.page_terms(False, True)[0]


@needs_db
async def test_page_lists_only_the_ads_of_its_role(client):  # noqa: F811
    """Talep kimliksizdir, telefonu gorunen sayfaya baglanmaz; ayni roldeki baska sayfa da ilan degildir (13.11, v1.16)."""
    iid = await _start(client)
    lid = (await _save(client, iid, WITH)).json()["listing_id"]
    for name, side, kind in (("Restoran aranıyor", "demand", "get_service"), ("Başka sayfam", "supply", booking.KIND),
                             ("Satılık tırnak masası", "supply", "create_listing")):
        _q("""INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
              SELECT owner_id, 'listing', %s, 'public', 'active', 'user', jsonb_build_object('side', %s::text, 'kind', %s::text,
                     'role_ref', attributes ->> 'role_ref', 'expires_at', now() + interval '5 days')
                FROM core.nodes WHERE id = %s RETURNING id""", name, side, kind, lid)
    x = await _face(client, lid)
    assert [i["label"] for b in x["screen"]["blocks"] if b["id"] == "listings" for i in b["items"]] == ["Satılık tırnak masası"]


@needs_db
async def test_contact_closes_with_the_page_and_renewal_opens_the_same_page(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    lid = (await _save(cl, iid, WITH)).json()["listing_id"]
    assert (await _view(cl, iid))["renew"] is None
    assert (await cl.post(f"/v1/jobs/{iid}/booking/renew", json={})).status_code == 409             # henuz erken
    assert _q("SELECT ttl_expires_at > now() + interval '119 days' FROM core.intents WHERE id = %s", iid)[0][0]
    # bitmeden: kalan sureye eklenir
    _expire(lid, 5.5)
    v = await _view(cl, iid)
    assert v["published"] and v["renew"]["state"] == "soon" and v["renew"]["days_left"] == 5 and v["renew"]["fee"]["state"] == "free"
    assert "5 gün sonra bitiyor" in next(b["text"] for b in (await cl.get("/v1/me")).json()["screen"]["blocks"] if b["id"] == "a_page_0")
    assert (await cl.post(f"/v1/jobs/{iid}/booking/renew", json={})).status_code == 200
    assert _q("SELECT (attributes ->> 'expires_at')::timestamptz > now() + interval '95 days' FROM core.nodes WHERE id = %s", lid)[0][0]
    # bitti: sayfa acilir, iletisim ve formlar kapali, dizine girmez, ajana kapali
    await cl.post(f"/v1/jobs/{iid}/booking", json={"setup": {**WITH, "intro": "Yeni tanıtım"}, "draft": True})
    _expire(lid, -1)
    x = await _face(cl, lid)
    assert x["ended"] and "contact" not in x["business"] and not {"booking", "order", "rental"} & set(x) and not x["indexable"]
    assert x["business"]["offerings"] and not any(b["type"] in ("contact", "booking", "message") for b in [*x["screen"]["head"], *x["screen"]["blocks"]])
    assert await _slots(cl, lid) in (404, 409) and (await cl.get(f"/a2a/is/{lid}/.well-known/agent-card.json")).status_code == 404
    page = await cl.get(x["url"].split("://", 1)[1].partition("/")[2].join(["/", ""]))
    assert page.status_code == 200 and "noindex" in page.text and "0362" not in page.text and "süresi doldu" in page.text
    j = next(j for j in (await cl.get("/v1/jobs")).json()["jobs"] if j["intent_id"] == iid)
    assert j["page_renew"]["ended"] and "süresi doldu" in j["status"]
    v = await _view(cl, iid)
    assert not v["published"] and v["renew"]["state"] == "ended" and v["setup"]["contact"]["phone"]
    r = await cl.post(f"/v1/jobs/{iid}/booking/renew", json={})
    assert r.status_code == 200, r.text
    v = await _view(cl, iid)
    assert v["published"] and v["listing_id"] == lid and v["renew"] is None and v["draft"]                # ayni kayit, taslak duruyor
    x = await _face(cl, lid)
    assert x["business"]["contact"]["phone"] and x["booking"] and not x["business"].get("intro")
    # 30 gunden sonra sayfa da kapanir
    _expire(lid, -31)
    assert (await cl.get(f"/v1/listings/{lid}")).status_code == 404


@needs_db
async def test_paid_renewal(client):  # noqa: F811
    cl = client
    iid = await _start(cl)
    lid = (await _save(cl, iid, WITH)).json()["listing_id"]
    await _verify(cl)
    _price("page_publish", True)
    url = f"/v1/jobs/{iid}/booking/renew"
    # bitmeden, krediyle
    _expire(lid, 3)
    await _topup(cl, 10000)
    assert (await cl.post(url, json={})).status_code == 402
    assert (await cl.post(url, json={"expected_kurus": PAGE})).status_code == 200
    assert (await cl.get("/v1/credit")).json()["available_kurus"] == 10000 - PAGE
    # erken yenileyen kaldirip yeniden yayinlayinca kazandigi gunleri kaybetmez
    await cl.post(f"/v1/jobs/{iid}/booking/off", json={})
    lid = (await _save(cl, iid, WITH)).json()["listing_id"]
    assert _q("SELECT (attributes ->> 'expires_at')::timestamptz > now() + interval '92 days' FROM core.nodes WHERE id = %s", lid)[0][0]
    # bitince, kredisiz: yalniz ucret odenir, ayni sayfa acilir
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("ALTER TABLE core.credit_ledger DISABLE TRIGGER USER")
        c.execute("UPDATE core.credit_ledger SET created_at = created_at - interval '91 days' WHERE intent_id = %s", (iid,))
        c.execute("ALTER TABLE core.credit_ledger ENABLE TRIGGER USER")
    _expire(lid, -1)
    v = await _view(cl, iid)
    assert v["renew"]["fee"]["state"] == "due" and not v["renew"]["fee"]["enough"]
    assert (await cl.post(url, json={"expected_kurus": PAGE})).status_code == 402
    oid = (await _pay(cl, iid, PAGE, method="card")).json()["merchant_oid"]
    await _callback(cl, oid, PAGE)
    v = await _view(cl, iid)
    assert v["published"] and v["listing_id"] == lid and (await _face(cl, lid))["business"]["contact"]["phone"]
    assert _q("SELECT count(*) FROM core.nodes WHERE kind = 'listing' AND name = 'Deneme Kuaför' AND id = %s AND status = 'active'", lid)[0][0] == 1
