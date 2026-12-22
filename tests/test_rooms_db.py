"""Is sohbeti (038) uctan uca: talep eden ile hesapsiz usta ayni odada yazisir, teklif ve adimlar odada akar.

Gercek PostgreSQL 18 ister (038 yuklu): N3_TEST_ADMIN_URL tanimli degilse atlanir (bkz. test_flow_db.py).
"""
from urllib.parse import unquote

import httpx
import psycopg

from tests.test_flow_db import (  # noqa: F401  (fikstur ve atlama kurali)
    ADMIN,
    _guest,
    client,
    pytestmark,
)


async def _job(cl, contacts=None, text="Kombim arızalı, usta lazım"):
    """Hizmet isi, ozet onayli, rehberden kisi(ler)e teklif baglantisi. Donus: (is, [token])."""
    r = await cl.post("/v1/chat", json={"message": text})
    assert r.status_code == 200, r.text
    intent_id, card = r.json()["intent_id"], r.json()["card"]
    r = await cl.post("/v1/cards/answer", json={"card_id": card["card_id"], "answers": {
        "urgency": {"value": "today"}, "area": {"value": {"area_id": "samsun-atakum", "district": "Atakum", "radius": 10}}}})
    assert r.status_code == 200, r.text
    r = await cl.post("/v1/cards/answer", json={"card_id": r.json()["card"]["card_id"], "action": "confirm",
                                                 "answers": {"ok": {"value": True}}})
    assert r.status_code == 200, r.text
    r = await cl.post(f"/v1/intents/{intent_id}/providers",
                      json={"contacts": contacts or [{"name": "Ahmet Usta", "phone": "0 (532) 444 55 66"}]})
    assert r.status_code == 200, r.text
    toks = [unquote(x["wa_link"]).split("buradan iletebilirsiniz: ")[1].rsplit("/q/", 1)[1] for x in r.json()["links"]]
    return intent_id, toks


def _esnaf(client):
    return httpx.AsyncClient(transport=client._transport, base_url="https://test")


async def test_room_conversation_quote_and_contact(client):
    cl = await _guest(client)
    intent_id, (token,) = await _job(cl)

    # oda baglanti gittigi anda vardir; usta henuz acmadi
    rs = (await cl.get(f"/v1/jobs/{intent_id}/rooms")).json()["rooms"]
    assert len(rs) == 1 and rs[0]["name"] == "Ahmet Usta" and rs[0]["opened"] is False and rs[0]["quoted"] is False
    room = rs[0]["room"]

    # talep eden ilk mesaji yazar (usta teklif vermeden de konusulabilir)
    r = await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/messages", json={"text": "Merhaba, kombi F28 hatası veriyor."})
    assert r.status_code == 200, r.text
    assert r.json()["room"]["items"][-1]["text"] == "Merhaba, kombi F28 hatası veriyor."
    assert r.json()["chips"][0] == {"text": "Teklif verebilir misin?", "by": "vekil"}

    async with _esnaf(client) as esnaf:
        v = (await esnaf.get(f"/q/{token}")).json()
        # usta: teklif karti + oda; musterinin kimligi ve numarasi yok
        assert v["card"]["title"] == "Teklif isteği" and v["room"]["can_quote"] is True
        assert v["room"]["items"][0]["text"] == "Merhaba, kombi F28 hatası veriyor."
        assert "owner_id" not in str(v["room"]) and "counterpart" not in v["room"]
        r = await esnaf.post(f"/q/{token}", json={"card_id": v["card"]["card_id"],
                                                  "answers": {"price": {"value": 1250}, "when": {"value": "today"}}})
        assert r.status_code == 200, r.text
        # teklif tek kullanimlikti ama oda acik kalir: ayni baglanti artik sohbete acilir
        v = (await esnaf.get(f"/q/{token}")).json()
        assert "card" not in v and v["room"]["can_quote"] is False
        q = next(i for i in v["room"]["items"] if i["type"] == "quote")
        assert q["price"] == "1.250 TL" and q["when"] == "Bugün" and q["verified"] is False
        # numara yazmak: once uyari, sonra kisinin karariyla gider (yasak yok)
        r = await esnaf.post(f"/q/{token}/messages", json={"text": "Beni 0532 444 55 66'dan arayın"})
        assert r.status_code == 409 and r.json()["detail"]["warn"]["code"] == "contact"
        r = await esnaf.post(f"/q/{token}/messages", json={"text": "Kapora olarak 300 TL göndermeniz gerekiyor"})
        assert r.status_code == 200, r.text

    rs = (await cl.get(f"/v1/jobs/{intent_id}/rooms")).json()["rooms"]
    assert rs[0]["opened"] is True and rs[0]["quoted"] is True and rs[0]["unread"] == 1
    v = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{room}")).json()
    last = v["room"]["items"][-1]
    assert last["side"] == "provider" and "Platform para tutmaz" in last["warn"]   # alana uyari seridi
    assert v["room"]["items"][0]["seen"] is True                                   # usta mesaji gordu
    assert (await cl.get(f"/v1/jobs/{intent_id}/rooms")).json()["rooms"][0]["unread"] == 0
    assert v["chips"][0]["text"] == "Malzeme ya da parça fiyata dahil mi?"

    # numara paylasimi karsiliklidir: tek taraf paylasinca karsi taraf gormez
    r = await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/contact", json={"phone": "0555 111 22 33"})
    assert r.status_code == 200, r.text
    assert r.json()["room"]["contact"] == {"mine": "+905551112233", "waiting": True}
    async with _esnaf(client) as esnaf:
        v = (await esnaf.get(f"/q/{token}")).json()["room"]
        assert "theirs" not in v["contact"] and "+905551112233" not in str(v)
        r = await esnaf.post(f"/q/{token}/contact", json={"phone": "05324445566"})
        assert r.status_code == 200, r.text
        assert r.json()["room"]["contact"] == {"mine": "+905324445566", "theirs": "+905551112233"}
    c = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{room}")).json()["room"]["contact"]
    assert c == {"mine": "+905551112233", "theirs": "+905324445566"}

    # vekilin ozeti (sahte saglayici: kural ozeti; yalniz kayittan)
    s = (await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/summary")).json()
    assert s["by"] == "rules" and "Ahmet Usta 1.250 TL teklif verdi" in s["summary"]


async def test_room_steps_report_block_and_erase(client):
    cl = await _guest(client)
    intent_id, (token,) = await _job(cl)
    async with _esnaf(client) as esnaf:
        card = (await esnaf.get(f"/q/{token}")).json()["card"]
        r = await esnaf.post(f"/q/{token}", json={"card_id": card["card_id"],
                                                  "answers": {"price": {"value": 1500}, "when": {"value": "this_week"}}})
        assert r.status_code == 200, r.text
    room = (await cl.get(f"/v1/jobs/{intent_id}/rooms")).json()["rooms"][0]["room"]

    # teklif secilir: adimlar odada; usta ayni (teklif) baglantisindan onaylar, ayrica adim baglantisi gerekmez
    qcard = (await cl.get(f"/v1/intents/{intent_id}/quotes")).json()["card"]
    qid = next(c for c in qcard["components"] if c["type"] == "comparison")["quotes"][0]["id"]
    r = await cl.post("/v1/cards/answer", json={"card_id": qcard["card_id"], "action": "confirm",
                                                 "answers": {"pick": {"value": qid}, "ack": {"value": True}}})
    assert r.status_code == 200, r.text
    v = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{room}")).json()["room"]
    assert v["match"]["current"] == "agree" and any(i.get("kind") == "match_selected" for i in v["items"])
    async with _esnaf(client) as esnaf:
        v = (await esnaf.get(f"/q/{token}")).json()["room"]
        assert v["match"]["current"] == "agree" and v["match"]["quote"]["price"] == 1500
        r = await esnaf.post(f"/q/{token}/step", json={"step": "agree", "decision": "confirm"})
        assert r.status_code == 200, r.text
        assert r.json()["room"]["match"]["current"] == "done"
        steps = [i for i in r.json()["room"]["items"] if i.get("kind") == "step_confirmed"]
        assert [(s["label"], s["side"]) for s in steps] == [("Anlaşma", "requester"), ("Anlaşma", "provider")]

        # art arda en cok 5 mesaj: karsi taraf cevap vermeden
        for n in range(5):
            assert (await esnaf.post(f"/q/{token}/messages", json={"text": f"Mesaj {n}"})).status_code == 200
        r = await esnaf.post(f"/q/{token}/messages", json={"text": "Bir tane daha"})
        assert r.status_code == 429

        # usta sikayet eder: yalniz musterinin mesajlari kanita gider (burada yok)
        r = await esnaf.post(f"/q/{token}/report", json={"reason": "inappropriate"})
        assert r.status_code == 422

    # haber ver: yeni oda baglantisi ayni odayi acar; bir sonrakinde eskisi gecersiz olur
    r = await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/nudge")
    assert r.status_code == 200, r.text and r.json()["wa"].startswith("https://wa.me/?text=")
    rtok = r.json()["link"].rsplit("/q/", 1)[1]
    rtok2 = (await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/nudge")).json()["link"].rsplit("/q/", 1)[1]
    async with _esnaf(client) as esnaf:
        assert (await esnaf.get(f"/q/{rtok}")).status_code == 404
        v = (await esnaf.get(f"/q/{rtok2}")).json()
        assert v["room"]["match"]["current"] == "done" and "card" not in v
    # teklif istegi sayisi oda baglantilariyla artmaz
    assert (await cl.get(f"/v1/jobs/{intent_id}")).json()["links"] == 1

    # talep eden sikayet eder: ustanin son mesajlari kanit olarak yonetici kuyruguna
    r = await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/report", json={"reason": "fraud", "note": "Kapora istedi"})
    assert r.status_code == 200, r.text
    async with _esnaf(client) as admin_cl:
        await _guest(admin_cl)
        r = await admin_cl.post("/v1/chat", json={"message": "merhaba"})
        with psycopg.connect(ADMIN, autocommit=True) as c:
            me = c.execute("SELECT owner_id FROM core.events WHERE kind = 'chat_message' ORDER BY created_at DESC LIMIT 1"
                           ).fetchone()[0]
            c.execute("SELECT core.admin_grant(%s, '{trust}')", (me,))
        rep = next(x for x in (await admin_cl.get("/v1/admin")).json()["reports"] if x["target_id"] == room)
        assert rep["target_kind"] == "message" and rep["title"].startswith("Mesaj şikâyeti")
        assert "Mesaj 4" in rep["summary"] and rep["hidden"] is False
        r = await admin_cl.post(f"/v1/admin/reports/{rep['id']}/decide", json={"action": "remove", "reason": "Dolandırıcılık"})
        assert r.status_code == 200, r.text

    # yonetici karari odayi kapatir; suren eslesme birakilir
    v = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{room}")).json()["room"]
    assert v["blocked"] == "admin" and v["open"] is False and "match" not in v
    assert (await cl.post(f"/v1/jobs/{intent_id}/rooms/{room}/messages", json={"text": "Selam"})).status_code == 409
    assert (await cl.get(f"/v1/jobs/{intent_id}")).json()["phase"] == "awaiting_quotes"
    async with _esnaf(client) as esnaf:
        assert (await esnaf.post(f"/q/{token}/messages", json={"text": "Selam"})).status_code == 409

    # sohbeti silmek (085) isi, odayi ve ustanin baglantisini bozmaz
    r = await cl.post(f"/v1/jobs/{intent_id}/erase")
    assert r.status_code == 200 and r.json()["kept"] is True
    assert (await cl.get(f"/v1/jobs/{intent_id}")).json()["phase"] == "awaiting_quotes"
    assert (await cl.get(f"/v1/jobs/{intent_id}/rooms/{room}")).json()["room"]["items"]

    # kaydi silmek ayri istek: once is sonuclanir; sonra ustanin baglantisi hicbir sey acmaz
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase-record")).status_code == 409
    assert (await cl.post(f"/v1/jobs/{intent_id}/close", json={})).status_code == 200
    assert (await cl.post(f"/v1/jobs/{intent_id}/erase-record")).status_code == 200
    async with _esnaf(client) as esnaf:
        assert (await esnaf.get(f"/q/{token}")).status_code == 404
    with psycopg.connect(ADMIN) as c:
        n = c.execute("SELECT count(*) FROM core.events WHERE intent_id = %s AND kind LIKE 'room_%%'", (intent_id,)).fetchone()[0]
        assert n == 0


async def test_rooms_are_separate_and_block_stops_quotes(client):
    cl = await _guest(client)
    intent_id, (t1, t2) = await _job(cl, [{"name": "Ahmet Usta", "phone": "0532 444 55 66"},
                                         {"name": "Mehmet Tesisat", "phone": "0533 777 88 99"}])
    rs = {x["name"]: x["room"] for x in (await cl.get(f"/v1/jobs/{intent_id}/rooms")).json()["rooms"]}
    assert set(rs) == {"Ahmet Usta", "Mehmet Tesisat"}
    async with _esnaf(client) as esnaf:
        assert (await esnaf.post(f"/q/{t1}/messages", json={"text": "Ahmet burada"})).status_code == 200
        # ustalar birbirinin mesajini gormez
        assert "Ahmet burada" not in str((await esnaf.get(f"/q/{t2}")).json())
    v = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{rs['Mehmet Tesisat']}")).json()["room"]
    assert not [i for i in v["items"] if i["type"] == "msg"]
    # baska isin odasi bu isten acilmaz
    other, _ = await _job(cl, [{"name": "Veli Boya", "phone": "0534 222 33 44"}], text="Evimi boyatacağım, boyacı lazım")
    assert (await cl.get(f"/v1/jobs/{other}/rooms/{rs['Ahmet Usta']}")).status_code == 404

    # engelle: oda kapanir, kullanilmamis teklif baglantisi duser (engellenen taraf yalniz "gecersiz" gorur)
    r = await cl.post(f"/v1/jobs/{intent_id}/rooms/{rs['Mehmet Tesisat']}/block")
    assert r.status_code == 200 and r.json()["room"]["blocked"] == "requester" and r.json()["chips"] == []
    async with _esnaf(client) as esnaf:
        assert (await esnaf.get(f"/q/{t2}")).status_code == 404
        assert (await esnaf.post(f"/q/{t2}/messages", json={"text": "?"})).status_code == 404
        # usta da engelleyebilir: oda kapanir, ama musteri kapandigini gorur
        assert (await esnaf.post(f"/q/{t1}/block")).json()["ok"] is True
    v = (await cl.get(f"/v1/jobs/{intent_id}/rooms/{rs['Ahmet Usta']}")).json()["room"]
    assert v["blocked"] == "provider" and v["open"] is False
    # baska bir kullanici bu odaya erisemez
    async with _esnaf(client) as stranger:
        await _guest(stranger)
        assert (await stranger.get(f"/v1/jobs/{intent_id}/rooms")).status_code == 404
