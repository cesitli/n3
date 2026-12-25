"""Kurum dogrulama rozetleri ve kurum onayi (042), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Rozet yollari sozlukten gelir (db/seed/org_badges.json). Sicil numarasini yonetici inceler; alan adini sistem
sitedeki dosyadan gorur. Onay isteyen kurum (belediye, kamu kurumu) ancak "kurumu acar" isaretli bir rozet
yonetici onayindan gecince etkinlesir. Bir deger bir rozette tek kurumda etkin olur; yonetici kendi kurumunda
karar veremez; sicil numarasi sayfada gorunmez.
"""
from urllib.parse import urlparse

import pytest

from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_orgs_db import _jar, _person, _q, _use
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401

VKN_OK, VKN_BAD = "4540536920", "4540536921"   # python-stdnum ornekleri (son hane denetimi)


def _admin(person: str, roles: str = "{trust}") -> None:
    _q(f"SELECT core.admin_grant(%s, '{roles}')", person)


async def _items(cl, oid: str) -> dict:
    r = await cl.get(f"/v1/orgs/{oid}/badges")
    assert r.status_code == 200, r.text
    return r.json()


def test_vkn_check_digit():
    assert _q("SELECT core.vkn_ok(%s), core.vkn_ok(%s), core.vkn_ok('123')", VKN_OK, VKN_BAD)[0] == (True, False, False)


async def test_municipality_opens_only_after_admin_approval(client, monkeypatch):
    cl = client
    await _account(cl)
    founder = await _person(cl)
    r = await cl.post("/v1/orgs", json={"type": "belediye", "name": "Örnekköy Belediyesi"})
    assert r.status_code == 200, r.text
    org = r.json()["org"]
    oid = org["id"]
    assert org["pending"] is True and org["act_as"] is False
    assert (await cl.post(f"/v1/orgs/{oid}/act")).status_code in (403, 404)

    # Belediyeye acik yollar sozlukten: vergi no, DETSIS, resmi alan adi, web sitesi; MERSIS yok
    x = await _items(cl, oid)
    keys = {b["key"]: b for b in x["items"]}
    assert x["org_pending"] is True
    assert set(keys) == {"vergi_no", "detsis", "resmi_alan_adi", "web_sitesi"}
    assert keys["detsis"]["activates"] and keys["resmi_alan_adi"]["activates"] and not keys["web_sitesi"]["activates"]

    # Bicim denetimi: yanlis vergi no, resmi olmayan alan adi
    r = await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "vergi_no", "value": VKN_BAD})
    assert r.status_code == 422, r.text
    r = await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "resmi_alan_adi", "value": "ornekkoy.com"})
    assert r.status_code == 422, r.text
    r = await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "mersis", "value": "0" * 16})
    assert r.status_code == 422, r.text

    # Resmi alan adi: satir alinir, dosya yoksa bekler, varsa yonetici incelemesine gider
    r = await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "resmi_alan_adi", "value": "https://www.OrnekKoy.bel.tr/iletisim"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["proof_url"] == "https://ornekkoy.bel.tr/.well-known/cesitliilanlar-dogrulama.txt"
    assert d["proof"].startswith("n3-dogrulama=")
    assert (await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "resmi_alan_adi", "value": "x.bel.tr"})).status_code == 409

    from app.orgs import domain

    seen: list = []

    async def _absent(dom, proof):
        seen.append((dom, proof))
        return False

    monkeypatch.setattr(domain, "proof_found", _absent)
    r = await cl.post(f"/v1/orgs/{oid}/badges/{d['id']}/check")
    assert r.status_code == 200 and r.json()["found"] is False
    assert seen == [("ornekkoy.bel.tr", d["proof"])]

    async def _present(dom, proof):
        return dom == "ornekkoy.bel.tr" and proof == d["proof"]

    monkeypatch.setattr(domain, "proof_found", _present)
    r = await cl.post(f"/v1/orgs/{oid}/badges/{d['id']}/check")
    assert r.status_code == 200 and r.json()["status"] == "pending", r.text
    # dosya gorulse de kurum hala kapali: karar yoneticinin
    assert _q("SELECT status FROM core.nodes WHERE id = %s", oid)[0][0] == "proposed"
    founder_jar = _jar(cl)

    # Yonetici degil: kuyruk gorunmez, karar verilemez
    await _account(cl)
    r = await cl.post(f"/v1/admin/badges/{d['id']}", json={"action": "accept", "reason": "Resmî site"})
    assert r.status_code == 403

    # Guven yoneticisi: kuyrukta gorur, gerekcesiz onaylayamaz, onaylayinca kurum acilir
    _admin(await _person(cl))
    v = (await cl.get("/v1/admin")).json()
    row = next(b for b in v["badges"] if b["id"] == d["id"])
    assert row["org_pending"] and row["activates"] and row["checked"] and row["value"] == "ornekkoy.bel.tr"
    r = await cl.post(f"/v1/admin/badges/{d['id']}", json={"action": "accept", "reason": "x"})
    assert r.status_code == 422
    r = await cl.post(f"/v1/admin/badges/{d['id']}", json={"action": "accept", "reason": "Resmî sitede dosya var"})
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    assert _q("SELECT status FROM core.nodes WHERE id = %s", oid)[0][0] == "active"
    assert _q("SELECT count(*) FROM core.admin_log WHERE action = 'badge.accept' AND target_id = %s", oid)[0][0] == 1
    ev = _q("SELECT payload FROM core.events WHERE owner_id = %s AND kind = 'org_badge_granted'", oid)
    assert ev and ev[-1][0]["org_opened"] is True
    # ikinci karar yok
    assert (await cl.post(f"/v1/admin/badges/{d['id']}", json={"action": "reject", "reason": "Tekrar"})).status_code == 404

    # Kurucu artik adina calisabilir; panelde rozet gorunur
    _use(cl, founder_jar)
    mine = (await cl.get("/v1/orgs")).json()["orgs"]
    o = next(o for o in mine if o["id"] == oid)
    assert o["pending"] is False and o["act_as"] is True and [b["key"] for b in o["badges"]] == ["resmi_alan_adi"]
    assert (await cl.post(f"/v1/orgs/{oid}/act")).status_code == 200
    assert (await cl.post("/v1/orgs/self")).status_code == 200
    assert founder


async def test_registry_badge_review_and_uniqueness(client):
    cl = client
    await _account(cl)
    oid = (await cl.post("/v1/orgs", json={"type": "limited", "name": "Deneme Ltd"})).json()["org"]["id"]
    r = await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "vergi_no", "value": f" {VKN_OK} "})
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    assert "proof" not in r.json()
    it = {b["key"]: b for b in (await _items(cl, oid))["items"]}
    assert it["vergi_no"]["status"] == "pending" and it["vergi_no"]["value"] == VKN_OK
    a_jar = _jar(cl)

    # Baska bir kurum ayni numarayi ister; ilk onaylaninca ikincisi onaylanamaz
    await _account(cl)
    oid2 = (await cl.post("/v1/orgs", json={"type": "anonim", "name": "Taklit AŞ"})).json()["org"]["id"]
    bid2 = (await cl.post(f"/v1/orgs/{oid2}/badges", json={"badge": "vergi_no", "value": VKN_OK})).json()["id"]
    b_jar = _jar(cl)

    await _account(cl)
    _admin(await _person(cl))
    assert (await cl.post(f"/v1/admin/badges/{bid}", json={"action": "accept", "reason": "GİB kaydı eşleşti"})).status_code == 200
    r = await cl.post(f"/v1/admin/badges/{bid2}", json={"action": "accept", "reason": "GİB kaydı eşleşti"})
    assert r.status_code == 409, r.text
    r = await cl.post(f"/v1/admin/badges/{bid2}", json={"action": "reject", "reason": "Numara başka kuruma ait"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"

    # Reddedilen kurum gerekceyi gorur; ayni numarayi yeniden isteyemez (baskasinda etkin)
    _use(cl, b_jar)
    it = {b["key"]: b for b in (await _items(cl, oid2))["items"]}
    assert it["vergi_no"]["status"] == "rejected" and it["vergi_no"]["reason"] == "Numara başka kuruma ait"
    assert (await cl.post(f"/v1/orgs/{oid2}/badges", json={"badge": "vergi_no", "value": VKN_OK})).status_code == 409
    # Baska kurumun rozet listesine erisemez
    assert (await cl.get(f"/v1/orgs/{oid}/badges")).status_code == 403

    # Yonetici rozeti geri alabilir; kurum kendisi de kaldirabilir
    _use(cl, a_jar)
    it = {b["key"]: b for b in (await _items(cl, oid))["items"]}
    assert it["vergi_no"]["status"] == "active"
    assert (await cl.delete(f"/v1/orgs/{oid}/badges/{bid}")).status_code == 200
    it = {b["key"]: b for b in (await _items(cl, oid))["items"]}
    assert it["vergi_no"]["status"] is None and "id" not in it["vergi_no"]


async def test_admin_cannot_decide_own_org(client):
    cl = client
    await _account(cl)
    _admin(await _person(cl))
    oid = (await cl.post("/v1/orgs", json={"type": "kamu_kurumu", "name": "Örnek Müdürlüğü"})).json()["org"]["id"]
    bid = (await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "detsis", "value": "12345678"})).json()["id"]
    r = await cl.post(f"/v1/admin/badges/{bid}", json={"action": "accept", "reason": "Kendi kurumum"})
    assert r.status_code == 403
    assert _q("SELECT status FROM core.nodes WHERE id = %s", oid)[0][0] == "proposed"


async def test_website_badge_shows_on_business_page(client, monkeypatch):
    """review=false: site dosyasi gorulunce rozet hemen etkin; kurumun isletme sayfasinda gorunur (alan adiyla),
    vergi numarasi gorunmez."""
    from tests.test_booking_db import SETUP

    cl = client
    await _account(cl)
    r = await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})
    jid = r.json()["intent_id"]
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": SETUP, "publish": True, "accept_terms": True})
    lid = r.json()["listing_id"]
    oid = (await cl.post("/v1/orgs", json={"type": "limited", "name": "Deneme Kuaför Ltd"})).json()["org"]["id"]
    role = (await cl.get("/v1/me")).json()["orgs"]["movable"][0]["key"]
    assert (await cl.post(f"/v1/orgs/{oid}/adopt", json={"role": role})).status_code == 200

    page = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert "badges" not in page["business"]

    from app.orgs import domain

    async def _present(dom, proof):
        return True

    monkeypatch.setattr(domain, "proof_found", _present)
    d = (await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "web_sitesi", "value": "denemekuafor.com"})).json()
    r = await cl.post(f"/v1/orgs/{oid}/badges/{d['id']}/check")
    assert r.json()["status"] == "active", r.text
    vid = (await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "vergi_no", "value": VKN_OK})).json()["id"]
    a_jar = _jar(cl)
    await _account(cl)
    _admin(await _person(cl))
    assert (await cl.post(f"/v1/admin/badges/{vid}", json={"action": "accept", "reason": "GİB kaydı eşleşti"})).status_code == 200
    _use(cl, a_jar)

    cl.cookies.clear()
    page = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    labels = [(b["key"], b["shown"]) for b in page["business"]["badges"]]
    assert labels == [("vergi_no", None), ("web_sitesi", "denemekuafor.com")]
    head = page["screen"]["head"]
    assert head[0]["meta"] == "✓ Doğrulanmış işletme"
    facts = next(b for b in head if b["type"] == "facts")["rows"]
    row = next(f for f in facts if f["k"] == "Doğrulama")
    assert "denemekuafor.com" in row["v"] and VKN_OK not in row["v"]
    html = (await cl.get(urlparse(page["url"]).path)).text
    assert "Doğrulanmış işletme" in html and VKN_OK not in html


@pytest.mark.parametrize("raw,clean", [("https://www.Ornek.com/a?b", "ornek.com"), ("ornek.bel.tr.", "ornek.bel.tr"),
                                       ("http://örnek.com:8080", "xn--rnek-4qa.com")])
def test_clean_domain(raw, clean):
    from app.orgs import clean_domain

    assert clean_domain(raw) == clean


async def test_public_body_badge_shows_tuik_public_sector_match(client):
    """Kurumu acan rozette yonetici kurum adinin TUIK kamu sektoru listesindeki karsiligini gorur (049
    classification, 050 classification_search); yalniz bilgi, karar yine yoneticinin."""
    import json
    import random

    doc = {"source": {"key": "test_kamu_listesi", "label": "Deneme", "publisher": "Test", "version": "1",
                      "license": "CC0", "use": "test", "retention": "test", "official": True},
           "records": [{"kind": "classification", "key": "kamusektor_9_9_9_1", "scheme": "kamusektor",
                        "code": "9.9.9.1", "level": 1, "label": "Zümrütova Belediyesi"}]}
    _q("SELECT core.seed_apply(%s::jsonb)", json.dumps(doc))
    try:
        cl = client
        await _account(cl)
        oid = (await cl.post("/v1/orgs", json={"type": "belediye", "name": "Zümrütova Belediyesi"})).json()["org"]["id"]
        no = str(random.randint(10_000_000, 99_999_999))
        bid = (await cl.post(f"/v1/orgs/{oid}/badges", json={"badge": "detsis", "value": no})).json()["id"]
        await _account(cl)
        _admin(await _person(cl))
        row = next(b for b in (await cl.get("/v1/admin")).json()["badges"] if b["id"] == bid)
        assert row["activates"] and row["public_list"][0]["label"] == "Zümrütova Belediyesi"
        assert row["public_list"][0]["key"] == "kamusektor_9_9_9_1" and row["public_list"][0]["score"] >= 0.6
        assert _q("SELECT status FROM core.nodes WHERE id = %s", oid)[0][0] == "proposed"   # kendiliginden acilmaz
    finally:
        _q("DELETE FROM core.nodes WHERE owner_id IS NULL AND (source = 'test_kamu_listesi' OR "
           "(kind = 'data_source' AND name = 'test_kamu_listesi'))")
