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


async def test_place_said_in_the_sentence_is_not_asked_again(client):  # noqa: F811
    cl = await _guest(client)
    r = (await cl.post("/v1/chat", json={"message": "Samsun İlkadım'da evimi boyatmak istiyorum"})).json()
    for _ in range(4):
        card = r["card"]
        if card["title"] == "Özet: doğru mu?":
            break
        assert all(c["type"] != "location" for c in card["components"]), card
        a = {c["id"]: {"value": c["options"][0]["id"]} for c in card["components"] if c["type"] == "single_select"}
        r = (await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": a})).json()
    rows = next(c for c in r["card"]["components"] if c["type"] == "confirm")["summary_fields"]
    assert any(x["value"] == "Samsun / İlkadım" for x in rows), rows   # ozette gorunur, oradan duzeltilir


async def test_place_with_only_a_district_is_still_asked(client):  # noqa: F811
    cl = await _guest(client)
    card = (await cl.post("/v1/chat", json={"message": "Kadıköy'de evimi boyatmak istiyorum"})).json()["card"]
    assert any(x.get("area_id") == "İstanbul" for x in card["prefill"].values() if isinstance(x, dict)), card


async def test_personal_page_finds_its_type_and_ends_live(client, monkeypatch):  # noqa: F811
    from app.agent import booking

    cl = await _guest(client)
    jid = (await cl.post("/v1/roles/personal/page", json={})).json()["intent_id"]
    d = (await cl.get(f"/v1/jobs/{jid}")).json()
    eq = d["equation"]
    assert eq["action"] == "Sayfa kurmak" and eq["role"] == "Kişisel" and eq["type"] is None
    assert eq["outcomes"][0] == "Sayfan yayında" and "Vazgeçtim" in eq["outcomes"] and "result" not in eq
    assert "İşletme" not in str(d["plan"]) + d["title"]
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["profile"]["find_type"] and not v["profile"]["team"] and v["suggested"] == ["quote"]
    assert v["setup"]["capabilities"] == ["quote"]

    seen = []
    real = booking.build_type

    async def spy(conn, owner, intent, text, **kw):
        seen.append(text)
        return await real(conn, owner, intent, text, **kw)

    monkeypatch.setattr(booking, "build_type", spy)
    body = {"name": "Ayşe Yılmaz", "items": ["Kombi bakımı"]}
    t = (await cl.post(f"/v1/jobs/{jid}/booking/types", json=body)).json()
    assert t["pick"] == "isitma"
    assert seen and all("Ayşe" not in x for x in seen)      # kisinin adi modele gitmez
    assert (await cl.post(f"/v1/jobs/{jid}/booking/types", json={"name": "Ayşe Yılmaz"})).status_code == 422

    setup = {**v["setup"], "business_name": "Ayşe Yılmaz", "business_type": "isitma",
             "services": [{"name": "Kombi bakımı", "service": True}], "place": {"city": "Samsun", "district": "İlkadım"}}
    r = await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": False})
    assert r.status_code == 200, r.text
    v = (await cl.get(f"/v1/jobs/{jid}/booking")).json()
    assert v["setup"]["services"][0]["service"] is True and v["natures"] == {"Kombi bakımı": True}
    assert v["setup"]["business_type"] == "isitma" and "isitma" in [x["key"] for x in v["catalog"]]
    assert (await cl.get(f"/v1/jobs/{jid}")).json()["equation"]["type"]
