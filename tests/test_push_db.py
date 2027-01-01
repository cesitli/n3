"""Site kapaliyken bildirim (142): kim, ne zaman, kac kez; durtmede bilgi yok; kapanan cihaz unutulur.
Calistirma: test_flow_db.py ile ayni (N3_TEST_ADMIN_URL)."""
import base64
import json
from datetime import datetime

import httpx
import psycopg
import pytest

from app import news, push
from tests.test_booking_db import _as, _new_guest
from tests.test_booking_tools_db import _body, _free, _page
from tests.test_flow_db import ADMIN, client  # noqa: F401  (fixture)
from tests.test_order_address_db import SETUP as MAGAZA
from tests.test_order_address_db import _order

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
CIHAZ = "https://fcm.googleapis.com/fcm/send/"


@pytest.fixture(autouse=True)
def _temiz(monkeypatch):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DELETE FROM core.push_subs")
    monkeypatch.setattr(push, "NIGHT", (24, 0))      # denemenin kostugu saat sonucu degistirmesin


def _sql(q: str, args: tuple = ()) -> list:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(q, args)
        return cur.fetchall() if cur.description else []


def _servis(giden: list, kod: int = 201) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: giden.append(r) or httpx.Response(kod)))


async def _dur(giden: list, kod: int = 201) -> int:
    async with _servis(giden, kod) as c:
        return await push.sweep(c)


async def test_randevu_istegi_kapali_siteye_bir_kez_bildirim_olur(client):  # noqa: F811
    cl = client
    isletme, _, lid = await _page(cl)
    assert (await cl.get("/v1/bildirim")).json()["key"] == push.public_key()
    assert any(b["type"] == "push" for b in (await cl.get("/v1/me")).json()["screen"]["blocks"])
    adres = CIHAZ + "isletme-cihazi-0001"
    assert (await cl.post("/v1/bildirim", json={"endpoint": adres})).status_code == 200
    giden: list = []
    assert await _dur(giden) == 0                                   # yeni bir sey yok
    await _new_guest(cl)
    gun, saat = await _free(cl, lid)
    assert (await cl.post(f"/v1/listings/{lid}/book", json=_body(gun, saat[0]))).status_code == 200
    assert (await cl.post("/v1/bildirim/yeni", json={"endpoint": adres})).json()["news"] == []      # baskasinin cihazi bir sey soylemez
    assert await _dur(giden) == 1 and await _dur(giden) == 0         # ayni haber ikinci kez durtmez
    (r,) = giden
    assert str(r.url) == adres and r.content == b"" and int(r.headers["ttl"]) > 0      # icinde hicbir bilgi yok
    t = r.headers["authorization"].removeprefix("vapid t=").split(",")[0]
    talep = json.loads(base64.urlsafe_b64decode(t.split(".")[1] + "=="))
    assert talep["aud"] == "https://fcm.googleapis.com" and talep["sub"].startswith("http")
    await _as(cl, isletme)
    (x,) = (await cl.post("/v1/bildirim/yeni", json={"endpoint": adres})).json()["news"]
    assert saat[0] in x["say"] and x["href"].startswith("/takvim")


async def test_cihaz_hesapla_birlikte_gecer_kapaninca_unutulur(client):  # noqa: F811
    cl = client
    await _new_guest(cl)
    adres = CIHAZ + "ortak-cihaz-0002"
    await cl.post("/v1/bildirim", json={"endpoint": adres})
    await _new_guest(cl)
    await cl.post("/v1/bildirim", json={"endpoint": adres})
    assert _sql("SELECT count(*) FROM core.push_subs WHERE endpoint = %s", (adres,)) == [(1,)]
    _sql("UPDATE core.push_subs SET checked_at = now() - interval '2 hours'")
    _sql("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
            SELECT owner_id, 'system', 'app', 'internal', 'seller_active', '{}' FROM core.push_subs""")
    giden: list = []
    assert await _dur(giden, 503) == 0 and len(giden) == 1
    assert _sql("SELECT fails FROM core.push_subs") == [(1,)]        # servis cevap vermedi: sonra yeniden, haber kaybolmaz
    _sql("UPDATE core.push_subs SET checked_at = now() - interval '2 hours'")
    assert await _dur(giden, 410) == 0 and _sql("SELECT 1 FROM core.push_subs") == []      # izin geri alinmis
    await cl.post("/v1/bildirim", json={"endpoint": adres})
    cl.cookies.clear()
    assert (await cl.post("/v1/bildirim/kapat", json={"endpoint": adres})).status_code == 200
    assert _sql("SELECT 1 FROM core.push_subs") == []


async def test_yalniz_bildirim_servislerine_istek_atilir(client):  # noqa: F811
    await _new_guest(client)
    for kotu in ("https://ornek.com/fcm.googleapis.com/x", "https://fcm.googleapis.com.ornek.com/abc", "https://127.0.0.1/abcdefgh", "https://a@web.push.apple.com/abcd",
                 "https://fcm.googleapis.com:8443/abcd"):
        assert (await client.post("/v1/bildirim", json={"endpoint": kotu})).status_code == 422, kotu
    for iyi in ("https://web.push.apple.com/abcdef", "https://updates.push.services.mozilla.com/wpush/v2/abc", "https://db5p.notify.windows.com/w/?token=a"):
        assert push.allowed(iyi)


def test_imza_gecerlidir():
    """Bildirim servisi imzayi sitenin herkese acik anahtariyla denetler (RFC 8292)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives.hashes import SHA256

    def coz(x: str) -> bytes:
        return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))

    bas, govde, imza = push._token("https://web.push.apple.com/abcdef").split(".")
    ham, k = coz(imza), coz(push.public_key())
    assert json.loads(coz(bas))["alg"] == "ES256" and len(ham) == 64 and len(k) == 65
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), k).verify(
        encode_dss_signature(int.from_bytes(ham[:32], "big"), int.from_bytes(ham[32:], "big")), f"{bas}.{govde}".encode(), ec.ECDSA(SHA256()))


def test_gece_yalniz_bekletilemeyen_gider(monkeypatch):
    monkeypatch.setattr(push, "NIGHT", (23, 8))
    rows = [{"key": "booking:1", "stamp": "a"}, {"key": "follow", "stamp": "b", "calm": True}]
    gece, gunduz = datetime(2027, 1, 2, 3, tzinfo=news.TZ), datetime(2027, 1, 2, 11, tzinfo=news.TZ)
    assert [r["key"] for r in push.worth(rows, {}, gece)] == ["booking:1"]
    assert len(push.worth(rows, {}, gunduz)) == 2 and push.worth(rows, {"booking:1": "a", "follow": "b"}, gunduz) == []


async def test_fiyati_yazilmamis_urun_siparis_edilir(client):  # noqa: F811
    """142 oncesinde siparis veritabaninda hata verip dusuyordu."""
    cl = client
    await _new_guest(cl)
    jid = (await cl.post("/v1/chat", json={"message": "Kuaför salonum için randevu vereceğim"})).json()["intent_id"]
    setup = json.loads(json.dumps({**MAGAZA, "delivery": [{"kind": "pickup"}]}))
    next(s for s in setup["services"] if s["name"] == "Şampuan").pop("price_try")
    lid = (await cl.post(f"/v1/jobs/{jid}/booking", json={"setup": setup, "publish": True, "accept_terms": True})).json()["listing_id"]
    await _new_guest(cl)
    r = await _order(cl, lid, "pickup")
    assert r.status_code == 200, r.text
