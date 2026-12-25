"""Sayfa kurulumu: isletme turu addan ve tanitimdan bulunur (sabit liste yok), hizmet adi urun turune baglanmaz,
"sayfa kurmak istiyorum" tur ya da belge sayilmaz. Veritabani gerekmez."""
import json
import re

import httpx
import pytest

from app.agent import booking
from app.agent.typebuild import TypeOut, attrs_from, is_generic, offers_from
from app.catalog import is_service, kind_for
from app.main import app


@pytest.mark.parametrize("name,key", [
    ("Kombi Bakım Montaj", None), ("Klima montajı", None), ("Bağlantı kablosu", None), ("Odak grup", None),
    ("Dairesel kesim", None), ("Araba yıkama", None),
    ("Kışlık mont", "giyim"), ("Montlar", "giyim"), ("Slim fit gömlek", "gomlek"), ("3+1 daire", "konut"),
    ("Dairemiz", "konut"), ("Çift kişilik oda", "konaklama"), ("Matematik özel ders", "ozel_ders"),
])
def test_item_kind_from_name(name, key):
    t = kind_for(name)
    assert (t.key if t else None) == key


def test_services_are_told_from_goods():
    assert all(is_service(x) for x in ("Kombi Bakım Montaj", "Klima montajı", "Araba yıkama", "Petek temizliği"))
    assert not any(is_service(x) for x in ("Kışlık mont", "3+1 daire", "Kol saati", ""))


@pytest.mark.parametrize("text", [
    "İşletmem için sayfa kurmak istiyorum", "işletmeme sayfa aç", "dükkanım için bir sayfa oluşturur musun",
    "İşletme sayfası kurmak istiyorum", "İşletmemi ekle", "firmama sayfa yapalım"])
def test_page_request_is_recognised(text):
    assert booking.asks_page(text) and not booking.says_trade(text)


@pytest.mark.parametrize("text", [
    "Web sayfası yaptırmak istiyorum", "şirketim için web sayfası yaptırmak istiyorum", "Dükkanımı boyatmak istiyorum",
    "İşletmem için muhasebeci arıyorum", "dükkanım için kira sözleşmesi hazırla"])
def test_other_requests_are_not_page_requests(text):
    assert not booking.asks_page(text)


def test_trade_said_in_the_page_request():
    assert booking.says_trade("Akvaryum dükkanım için sayfa kurmak istiyorum")
    assert booking.guess_type("Kuaför salonum için sayfa aç") == "kuafor"


def test_page_itself_is_not_a_type():
    for x in ("İşletme sayfası kurulumu", "İşveren sayfası hizmeti", "İşletme", "Hizmet", "Şirket sayfası"):
        assert is_generic(x), x
        assert attrs_from(TypeOut(label=x), hint=None, business=True) is None
    for x in ("Web sayfası tasarımı", "Tekne turu", "İş güvenliği danışmanlığı", "Kombi servisi", "Mobilya mağazası"):
        assert not is_generic(x), x


def test_no_fixed_type_list_on_the_form():
    keys = [t["key"] for t in booking.page_types("diger", role=False, text="Kombi Klima Teknik Servis")]
    assert keys[0] == "isitma" and keys[-1] == "diger"
    assert not {"kuafor", "berber", "giyim", "konut"} & set(keys)
    assert [t["key"] for t in booking.page_types("diger", role=False)] == ["diger"]


def test_goods_are_not_business_types():
    assert not {"konut", "giyim", "otomobil"} & {t.key for t in booking.type_candidates("Yılmaz otomobil, gömlek, konut")}


def test_offers_are_cleaned():
    o = offers_from(TypeOut(label="Kombi servisi", offerings=[
        {"name": "Kombi bakımı", "minutes": 50}, {"name": "kombi bakımı", "minutes": 60}, {"name": "www.x.com ara"}]))
    assert o == [{"name": "Kombi bakımı", "minutes": 45}]


class _Conn:
    def transaction(self):
        raise AssertionError("veritabanina gidilmemeli")


async def test_model_picks_only_from_candidates(monkeypatch):
    """Model aday listesindeki bir turu secebilir; listede olmayan anahtar kabul edilmez."""
    from app.agent import typebuild

    seen, used = {}, []

    async def call(conn, **kw):
        seen.update(json.loads(kw["user"]))
        return {"existing": answer, "label": "", "offerings": [{"name": "Kombi bakımı", "minutes": 60}]} if answer == "x" \
            else {"existing": answer, "label": "Kombi servisi", "offerings": [{"name": "Kombi bakımı", "minutes": 60}]}, None

    async def use(conn, key):
        used.append(key)

    monkeypatch.setattr(typebuild, "call_json", call)
    monkeypatch.setattr(typebuild, "use", use)
    monkeypatch.setattr(typebuild, "_offers", {})

    async def no_guide(conn):   # isletme rehberi bos
        return []

    monkeypatch.setattr(typebuild, "categories", no_guide)
    cands = booking.type_candidates("Kombi Klima Teknik Servis")
    answer = "isitma"
    t = await typebuild.build_type(_Conn(), None, None, "Kombi Klima Teknik Servis", route="offer_booking",
                                   business=True, candidates=cands)
    assert t.key == "isitma" and used == ["isitma"]
    assert {"key": "isitma", "label": "kombi ve klima servisi"} in seen["adaylar"]
    # katalogda hazir hizmeti olmayan ture modelin yazdiklari eklenir; form "Kombi bakımı"yi hizmet olarak tanir
    c = booking.type_choice(t)
    assert c["services"] == [{"name": "Kombi bakımı", "minutes": 60, "service": True}] and c["label"].startswith("Kombi")
    answer = "x"
    assert await typebuild.build_type(_Conn(), None, None, "Kombi Klima", route="offer_booking", business=True,
                                      candidates=cands) is None


async def test_unknown_page_and_icons():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
        r = await c.get("/boyle-bir-sayfa-yok", headers={"accept": "text/html"})
        assert r.status_code == 404 and r.headers["content-type"].startswith("text/html") and "Not Found" not in r.text
        assert "content-security-policy" in r.headers
        assert (await c.get("/v1/yok", headers={"accept": "text/html"})).json()["detail"] == "Not Found"
        for p in ("/favicon.ico", "/static/simge.svg", "/static/simge-180.png", "/static/paylasim.png",
                  "/static/logo.svg", "/static/logo-kisa.svg"):
            assert (await c.get(p)).status_code == 200, p
        for p in ("/docs", "/redoc", "/openapi.json"):   # API belgesi herkese acik degil
            assert (await c.get(p)).status_code == 404, p
        home = (await c.get("/", headers={"accept": "text/html"})).text
        assert 'property="og:image"' in home and 'rel="icon"' in home
        # logo surumlu adresle gelir: degisince tarayici eskisini gostermez
        assert re.search(r'src="/static/logo\.svg\?v=[^"]+" alt="Çeşitli İlanlar"', home)
        assert re.search(r'srcset="/static/logo-kisa\.svg\?v=', home)


@pytest.mark.parametrize("name,service", [
    ("Sosyal Medya Yönetimi", True), ("Kombi Bakım Montaj", True), ("İngilizce dersi", True), ("Slim fit gömlek", False),
    ("Karışık bir şey", None)])
def test_item_is_service_or_goods(name, service):
    assert booking.item_nature(name, kind_for(name)) is service


def test_personal_page_speaks_to_a_person():
    from app.agent.jobs import _STATUS, booking_plan

    p = booking.page_profile(True, "Kişisel", None, personal=True, find_type=True)
    assert p["find_type"] and not p["team"] and p["place_label"] == "Bulunduğun yer"
    assert "İşletme" not in str({k: v for k, v in p.items() if k != "modules"})
    assert "İşletme" not in str(booking_plan("setup", 0, ["quote"])) + str(_STATUS)
    assert "saat" not in str(booking_plan("setup", 0, ["quote"])) and "saat" in str(booking_plan("setup", 0, ["booking"]))
    # turu belli rol (meclis uyesi) kendi turuyle kalir, tur aranmaz
    assert not booking.page_profile(True, "Meclis üyesi", "meclis_uyesi")["find_type"]


def test_users_own_mark_is_kept():
    s = booking.Service.model_validate({"name": "El örgüsü atkı", "service": False})
    assert s.model_dump(exclude_none=True)["service"] is False
    assert "service" not in booking.Service.model_validate({"name": "Atkı"}).model_dump(exclude_none=True)
