"""Mesleki belge uctan uca (138): kisi belgesini yazar, yonetici kontrol eder, isaret sayfada ve listede gorunur; suresi dolunca kalkar.
Belge dogrulanmadan yayinlanamayan meslekte sayfa onayi bekler. Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import json

import psycopg
import pytest

from app import catalog
from tests.test_booking_db import SETUP as KUAFOR
from tests.test_booking_db import _as, _new_guest
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)
from tests.test_org_badges_db import _admin as _grant
from tests.test_orgs_db import _person, _q

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
CLAIM = {"trade": "Terzi", "label": "Ustalık belgesi", "number": "TR-55 1234", "issuer": "Mesleki Eğitim Merkezi", "consent": True}
CHECKED = next(k for k, t in catalog.current().types.items() if t.license.get("check"))      # belgesi dogrulanmadan yayinlanamayan ilk meslek


async def _uid(cl) -> str:
    if not (await cl.get("/v1/jobs")).json()["jobs"]:
        await cl.post("/v1/chat", json={"message": "Evimi boyatmak istiyorum"})
    return await _person(cl)


async def _decide(cl, admin, action="accept", **extra):
    await _as(cl, admin)
    x = next(x for x in (await cl.get("/v1/admin")).json()["licenses"] if x["status"] == ("active" if action == "revoke" else "pending"))
    r = await cl.post(f"/v1/admin/licenses/{x['id']}", json={"action": action, "reason": "Kayıtta görüldü", **extra})
    assert r.status_code == 200, r.text
    return x


@pytest.fixture(autouse=True)
def _clean():
    _q("DELETE FROM core.licenses")
    yield


async def _admin(cl):
    a = await _new_guest(cl)
    _grant(await _uid(cl))
    return a


async def _page(cl, setup, first="Kuaförüm, sayfa açıp randevu vermek istiyorum"):
    jid = (await cl.post("/v1/chat", json={"message": first})).json()["intent_id"]
    return jid, await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})


async def test_any_trade_can_have_its_document_checked(client):  # noqa: F811
    cl = client
    admin = await _admin(cl)
    who = await _new_guest(cl)
    setup = {**KUAFOR, "business_type": "terzi", "business_name": "Örnek Terzi", "services": [{"name": "Paça kısaltma", "minutes": 20}]}
    _, r = await _page(cl, setup, "Terziyim, sayfa açıp randevu vermek istiyorum")
    lid = r.json()["listing_id"]
    v = (await cl.get("/v1/me/licenses")).json()
    assert v["open"] and v["items"] == [] and "Terzi" in v["trades"]
    for bad in ({"consent": False}, {"number": "yok"}, {"number": "10000000146"}, {"until": "2020-01-01"}):
        assert (await cl.post("/v1/me/licenses", json={**CLAIM, **bad})).status_code == 422, bad
    v = (await cl.post("/v1/me/licenses", json=CLAIM)).json()
    assert [x["state"] for x in v["items"]] == ["pending"]
    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert "documents" not in pub["business"]                          # onaylanmadan hicbir yerde gorunmez

    await _as(cl, admin)
    assert any(x.get("href") for x in (await cl.get("/v1/jobs")).json()["news"])      # yonetici ana ekranda gorur
    x = await _decide(cl, admin)
    assert x["number"] == CLAIM["number"] and x["trade"] == "Terzi"
    await _as(cl, who)
    assert (await cl.get("/v1/jobs")).json()["news"][0]["state"] == "active"
    v = (await cl.get("/v1/me/licenses")).json()
    assert v["on"] and v["items"][0]["state"] == "active"
    assert "news" not in (await cl.get("/v1/jobs")).json()             # gorulen haber bir daha cikmaz
    await _new_guest(cl)
    pub = (await cl.get(f"/v1/listings/{lid}")).json()["listing"]
    assert pub["business"]["documents"][0]["label"] == CLAIM["label"] and CLAIM["number"] not in json.dumps(pub)
    page = (await cl.get(f"/is/{lid}", follow_redirects=True)).text
    assert CLAIM["label"] in page and CLAIM["number"] not in page

    _q("UPDATE core.licenses SET valid_until = current_date - 2")      # suresi doldu: isaret kendiliginden kalkar
    assert "documents" not in (await cl.get(f"/v1/listings/{lid}")).json()["listing"]["business"]
    await _as(cl, who)
    assert (await cl.get("/v1/me/licenses")).json()["items"][0]["state"] == "over"


async def test_page_waits_for_the_document_the_law_wants_checked(client):  # noqa: F811
    cl = client
    admin = await _admin(cl)
    who = await _new_guest(cl)
    setup = {**KUAFOR, "business_type": CHECKED, "business_name": "Örnek Ofis", "services": [{"name": "Portföy görüşmesi", "minutes": 30}]}
    jid, r = await _page(cl, setup)
    assert r.status_code == 422                                        # numarasiz yayinlanmaz
    setup["license_no"] = "5500123"
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.status_code == 200 and r.json()["published"] is False and r.json()["waiting"], r.text
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["license"]["state"] == "pending" and v["setup"]["license_no"] == "5500123" and not v["published"]
    await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert len((await cl.get("/v1/me/licenses")).json()["items"]) == 1    # ikinci deneme ikinci istek acmaz

    x = await _decide(cl, admin, "reject")
    assert x["url"].startswith("https://")
    await _as(cl, who)
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert not r.json()["published"] and "Kayıtta görüldü" in r.json()["waiting"]
    setup["license_no"] = "5500124"                                    # duzeltilen numara yeniden kontrole gider
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert not r.json()["published"]
    await _decide(cl, admin)
    await _as(cl, who)
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})
    assert r.json()["published"], r.text
    lid = r.json()["listing_id"]
    # Baska numaraya cevirmek yeni kontrol ister; yayindaki sayfa o arada kapanmaz
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": {**setup, "license_no": "5500999"}, "publish": True, "accept_terms": True})
    assert r.status_code == 200 and r.json()["published"]
    await _new_guest(cl)
    assert (await cl.get(f"/v1/listings/{lid}")).status_code == 200


async def test_other_type_does_not_skip_the_check(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    word = catalog.get(CHECKED).name_words[0]
    _, r = await _page(cl, {**KUAFOR, "business_type": "diger", "business_name": f"Örnek {word.title()} Ofisi", "services": [{"name": "Görüşme", "minutes": 30}]})
    assert r.status_code == 422


async def test_only_trust_admins_decide_and_owners_see_their_own(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    lid = (await cl.post("/v1/me/licenses", json=CLAIM)).json()["items"][0]["id"]
    assert (await cl.post(f"/v1/admin/licenses/{lid}", json={"action": "accept", "reason": "kendim"})).status_code == 403
    await _new_guest(cl)
    assert (await cl.get("/v1/me/licenses")).json()["items"] == []
    assert (await cl.delete(f"/v1/me/licenses/{lid}")).status_code == 404
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT status FROM core.licenses WHERE id = %s", (lid,)).fetchone()[0] == "pending"


async def test_step_in_a_job_ends_when_the_document_is_accepted(client):  # noqa: F811
    cl = client
    admin = await _admin(cl)
    who = await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Evde canım sıkılıyor, bana bir uğraş planla ve adım adım yürüt"})).json()["intent_id"]
    me = await _uid(cl)
    _q("UPDATE core.intents SET phase = 'steps' WHERE id = %s", jid)
    _q("INSERT INTO core.job_steps (owner_id, intent_id, pos, what, who, route) VALUES (%s, %s, 1, 'Belgeni burada kontrol ettir', 'me', 'license')", me, jid)
    it = (await cl.get(f"/v1/jobs/{jid}/steps")).json()["items"][0]
    assert it["ops"][0]["id"] == "license"
    await cl.post("/v1/me/licenses", json=CLAIM)
    await _decide(cl, admin)
    await _as(cl, who)
    assert (await cl.get(f"/v1/jobs/{jid}/steps")).json()["items"][0]["state"] == "done"


async def test_chat_opens_the_document_card(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    r = (await cl.post("/v1/chat", json={"message": "belgemi onaylat"})).json()
    assert any(b["type"] == "license" for b in r["screen"]["blocks"])


async def test_membership_package_is_only_for_accounts_with_a_checked_document(client):  # noqa: F811
    cl = client
    admin = await _admin(cl)
    who = await _new_guest(cl)
    me = await _uid(cl)
    pack = {"amount_kurus": 120000, "open": True, "notes": [], "name": "Onaylı üyelik", "for": ["licensed"], "rights": [{"price_key": "page_publish", "count": 4}], "rights_days": 365}
    with psycopg.connect(ADMIN) as c:
        assert c.execute("SELECT core.credit_packages_valid(%s::jsonb)", (json.dumps([pack]),)).fetchone()[0]
        block = lambda: c.execute("SELECT core.credit_package_block(%s, %s::jsonb)", (me, json.dumps(pack))).fetchone()[0]  # noqa: E731
        assert "belgesi" in block()
        await cl.post("/v1/me/licenses", json=CLAIM)
        await _decide(cl, admin)
        assert block() is None
    await _as(cl, who)
