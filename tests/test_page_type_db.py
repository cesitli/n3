"""Sayfa kurulumu uctan uca: tur onerileri, ayni cumlenin iki kez yazilmamasi, konum on-dolgusu.
Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import psycopg
import pytest

from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
ASK = "İşletmem için sayfa kurmak istiyorum"


async def test_page_request_opens_setup_without_invented_type(client):  # noqa: F811
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": ASK})).json()
    jid = r["intent_id"]
    d = (await cl.get(f"/v1/jobs/{jid}")).json()
    assert d["route"] == "offer_booking" and d["phase"] == "setup"
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["setup"]["business_type"] == "diger" and v["setup"]["services"] == []
    assert [t["key"] for t in v["catalog"]] == ["diger"]          # hazir liste yok

    # ad yazilinca turler gelir; listede yalniz ise uyanlar var
    t = (await cl.post(f"/v1/jobs/{jid}/booking/types", json={"name": "Usta Kombi Klima Teknik Servis"})).json()
    assert t["pick"] == "isitma" and "kuafor" not in [x["key"] for x in t["types"]]
    assert t["types"][0]["services"]                              # modelin yazdigi hizmetler
    # katalogda olmayan is: tur o anda kurulur ve sayfa onunla kaydedilebilir
    t = (await cl.post(f"/v1/jobs/{jid}/booking/types", json={"name": "Mavi Dünya", "own": "Akvaryum bakımı"})).json()
    assert t["pick"] and t["types"][0]["label"].lower().startswith("akvaryum")
    # hicbir bilgi yoksa ad istenir
    assert (await cl.post(f"/v1/jobs/{jid}/booking/types", json={"name": " "})).status_code == 422

    r = await cl.post(f"/v1/jobs/{jid}/booking/kind", json={"name": "Kombi Bakım Montaj"})
    assert r.status_code == 200, r.text
    k = r.json()
    assert k["service"] and (k["kind"] or {}).get("key") != "giyim"

    other = await _guest(client)   # ayni istemcide yeni misafir: baskasinin isine tur onerilmez
    assert (await other.post(f"/v1/jobs/{jid}/booking/types", json={"name": "Usta Kombi"})).status_code == 404


async def test_same_sentence_is_written_once(client):  # noqa: F811
    cl = await _guest(client)
    a = (await cl.post("/v1/chat", json={"message": ASK})).json()["intent_id"]
    b = (await cl.post("/v1/chat", json={"message": ASK})).json()["intent_id"]
    assert a == b
    with psycopg.connect(ADMIN) as c:
        n = c.execute("SELECT count(*) FROM core.events WHERE intent_id = %s AND kind = 'chat_message'", (a,)).fetchone()[0]
    assert n == 1


async def test_place_said_in_the_sentence_is_prefilled(client):  # noqa: F811
    cl = await _guest(client)
    card = (await cl.post("/v1/chat", json={"message": "Samsun İlkadım'da evimi boyatmak istiyorum"})).json()["card"]
    pre = card["prefill"]
    assert any(isinstance(x, dict) and x.get("area_id") == "Samsun" and x.get("district") == "İlkadım" for x in pre.values()), pre
