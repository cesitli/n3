"""Cumleyle arama (app/agent/find.py, wants.py): olcutler cumleden, turun kendi alanlarindan cikar; tur adi kodda yok."""
import pytest

from app.agent import find
from app.agent.wants import interval, parse
from tests.ekran import isler
from tests.onayli import onayli


def _r(name="Satılık araba", type_="otomobil", price="485.000 TL", rid="a", side="supply", area=("Samsun", "Atakum"), **fields):
    fs = [{"label": "Fiyat", "value": price}] if price else []
    row = {"id": rid, "owner_id": "x", "name": name, "created_at": None,
           "attributes": {"side": side, "type": type_, "fields": fs + [{"label": k.replace("_", " "), "value": v} for k, v in fields.items()],
                          "area": {"city": area[0], "district": area[1]}}}
    return find.records(row)


def _bul(text, recs, place=None, drop=frozenset()):
    m = find.Matcher(parse(text, place), recs, set(drop))
    fits, order = find._sorted(m.fits(), m.want)
    return [f.rec.id for f in fits if not f.why], {f.rec.id: f.why for f in fits if f.why}, order, m


ARABALAR = [
    *_r(rid="pahali", Marka="BMW", Model="320i", Model_yılı="2012", Kilometre="185.000 km", Yakıt="Benzin", Renk="Mavi"),
    *_r(rid="ucuz", price="430.000 TL", Marka="BMW", Model="116d", Model_yılı="2010", Kilometre="240.000 km", Yakıt="Dizel", Renk="Mavi", area=("Ordu", "Fatsa")),
    *_r(rid="asiyor", price="620.000 TL", Marka="BMW", Model="520d", Renk="Mavi", Yakıt="Dizel", Kilometre="160.000 km"),
    *_r(rid="siyah", price="410.000 TL", Marka="BMW", Model="318i", Renk="Siyah"),
    *_r(rid="renksiz", price="390.000 TL", Marka="BMW", Model="316i"),
    *_r(rid="baska", price="300.000 TL", Marka="Renault", Model="Clio", Renk="Mavi"),
    *_r(rid="arayan", name="Mavi araba aranıyor", price=None, Marka="BMW", Renk="Mavi", side="demand"),
]


@pytest.mark.parametrize("text,lo,hi,unit", [
    ("500000 e kadar", None, 500000, "money"), ("500 bine kadar", None, 500000, "money"), ("500bin tl altı", None, 500000, "money"),
    ("en fazla 1,5 milyon", None, 1500000, "money"), ("beş yüz bin liraya kadar", None, 500000, "money"),
    ("450-500 bin arası", 450000, 500000, "money"), ("300 bin ile 500 bin arasında", 300000, 500000, "money"),
    ("en az 200 bin tl", 200000, None, "money"), ("150 bin km altında", None, 150000, "km"), ("120 m² üstü", 120, None, "m2"),
    ("kilometresi 150 binden az", None, 150000, "km"), ("2015 ve üstü", 2015, None, None), ("bütçem 20 bin", None, 20000, "money"),
])
def test_sinir_sozcukleri(text, lo, hi, unit):
    b, = parse(text).bounds
    assert (b.lo, b.hi, b.unit) == (lo, hi, unit)


@pytest.mark.parametrize("value,want", [("485.000 TL", (485000, 485000, "money")), ("120.000 km", (120000, 120000, "km")),
                                        ("400000 - 550000 TL", (400000, 550000, "money")), ("Mavi", None)])
def test_kayittaki_deger(value, want):
    assert interval(value) == want


def test_uyanlar_ucuzdan_pahaliya_yakinlar_nedeniyle():
    iyi, yakin, order, _ = _bul("sadece mavi renkli bmw 500000 e kadar", ARABALAR)
    assert iyi == ["ucuz", "pahali"] and order == "ucuzdan pahalıya"
    assert yakin["renksiz"] == ["Renk yazmıyor"] and yakin["siyah"] == ["Renk: Siyah"] and "Fiyat" in yakin["asiyor"][0]
    assert not {"baska", "arayan"} & {*iyi, *yakin}      # baska marka ve karsi taraf hic gosterilmez


def test_siralama_ve_dislama():
    assert _bul("en düşük km bmw", ARABALAR)[0][:3] == ["asiyor", "pahali", "ucuz"]
    assert _bul("en pahalı mavi bmw", ARABALAR)[0] == ["asiyor", "pahali", "ucuz"]
    assert _bul("mavi bmw dizel olmasın", ARABALAR)[0] == ["pahali"]
    assert _bul("mavi veya siyah bmw 450 bine kadar", ARABALAR)[0] == ["siyah", "ucuz"]
    assert _bul("mavi bmw arayanlar", ARABALAR)[0] == ["arayan"]


def test_yer():
    iyi, yakin, *_ = _bul("samsunda mavi bmw 500 bine kadar", ARABALAR, {"city": "Samsun"})
    assert iyi == ["pahali"] and yakin["ucuz"] == ["Fatsa / Ordu"]


def test_sonradan_soylenen_gecerli_ve_cikarilinca_eski_donmez():
    text = "mavi bmw 500 bine kadar; siyah olsun"
    iyi, _, _, m = _bul(text, ARABALAR)
    assert iyi == ["siyah"]
    siyah = next(w.key for w in m.want.words if "siyah" in w.alts)
    assert set(_bul(text, ARABALAR, drop={siyah})[0]) == {"siyah", "renksiz", "ucuz", "pahali"}


@onayli("ana-arama")
def test_her_turde_ayni_yoldan():
    """Sozlukteki her sunan tur ve islem: bir ozelligi ve tutariyla aranan kayit bulunur, sinir altinda kalinca bulunmaz."""
    aranan = isler.aranabilir()
    kotu = []
    for x in aranan:
        recs = find.records({"id": "a", "owner_id": "x", "created_at": None, **x.kayit(x.secenek[0], 450_000)})
        if _bul(x.cumle(500_000), recs)[0] != ["a"] or _bul(x.cumle(200_000), recs)[0]:
            kotu.append((x.tur, x.islem, x.cumle(500_000)))
    assert len({x.tur for x in aranan}) > 5 and not kotu, kotu


@pytest.mark.parametrize("text", ["satılık mavi bmw 485000 tl", "mavi bmw satmak istiyorum", "Samsun Atakum bölgesinde araba almak istiyorum"])
def test_liste_istegi_sayilmayan_cumle(text):
    """Satan kisinin cumlesi ve platformun kendi cumleleri bugunku gibi is olur."""
    assert not find._asks_list(text, parse(text, find._place(text)))


def test_aranan_seyi_yalniz_niteleyen_kayit_gosterilmez():
    """"Telefon kılıfı" bir telefon degildir; adi aranan seyle biten kayit baska turde olsa da gosterilir."""
    recs = [*_r("Samsung A54 Telefon Kılıfı Siyah", "aksesuar", rid="kilif"), *_r("iPhone 13 Uyumlu Silikon Kılıf", "aksesuar", rid="uyumlu"),
            *_r("iPhone 13 128 GB", "cep_telefonu", rid="telefon"), *_r("Oyuncak Telefon Kırmızı", "giyim", rid="oyuncak"), *_r("Ahşap Duvar Saati", "giyim", rid="duvar"),
            *_r("Çelik Kronograf", "kol_saati", rid="saat")]
    assert _bul("telefon almak istiyorum", recs)[0] == ["telefon"]
    assert _bul("oyuncak telefon almak istiyorum", recs)[0] == ["oyuncak"]
    assert _bul("iphone 13 almak istiyorum", recs)[0] == ["telefon"]
    assert _bul("iphone 13 kılıfı almak istiyorum", recs)[0] == ["uyumlu"]
    assert _bul("telefon kılıfı almak istiyorum", recs)[0] == ["kilif"]
    assert _bul("saat almak istiyorum", recs)[0] == ["saat"]                 # "Saat ve aksesuar" turundeki kilif saat degildir
    assert _bul("duvar saati almak istiyorum", recs)[0] == ["duvar"]


def test_listeden_baslayan_is_tek_cumledir():
    """Listedeki olcutlerden kurulan cumle cok isli mesaj gibi bolunmez."""
    from app.agent.split import is_multi
    m = _bul("mavi, dizel bmw, 500.000 TL altı, 2010 model ve üstü", ARABALAR)[3]
    soz = find._sentence(m, find._chips(m))
    assert not is_multi(soz) and all(x in soz.lower() for x in ("mavi", "dizel", "bmw", "500000", "2010"))


def test_kaynastirma_ve_iyelik_baska_sozcuk_yapmaz():
    from app.agent.find import _in
    from app.agent.wants import parse, same

    assert same("kolye", "kolyesi") and same("saat", "saate") and not same("kol", "kolye")
    assert _in(["takisi"], "taki") and not _in(["takimi"], "taki")                    # "pijama takımı" takı degildir
    assert [w.alts for w in parse("kolye arıyorum").words] == [("kolye",)]            # alan adi da olsa aranan sey odur
    assert [w.alts for w in parse("annem için kolye almak istiyorum").words] == [("kolye",)]
    assert ("ve",) not in [w.alts for w in parse("Takı ve bijuteri").words]


def test_soru_sozcugu_liste_istegi_sayilmaz():
    from app.agent.find import _asks

    assert _asks("saat kaç") and _asks("kolye nasıl temizlenir") and _asks("Mağaza ne zaman açılıyor")
    assert not any(_asks(t) for t in ("saat arıyorum", "kılıf var mı", "termos ne kadar", "kimono"))


@pytest.mark.parametrize("ogrenildi", [False, True])
def test_turun_icindeki_ad_turun_kendisi_degildir(ogrenildi):
    """Giyim'de satilan ic giyim "tişört" diye gelmez; sozluge sonradan bir Tişört turu eklenmis olsa da. Turun adi butun rafi getirir."""
    from dataclasses import replace

    from app import catalog

    def urun(ad, tur, rid):
        return find.records({"id": rid, "owner_id": "x", "name": ad, "created_at": None, "attributes": {
            "side": "supply", "type": tur, "fields": [], "order": {"items": [{"stock": 3}]}}})
    eski, tur = catalog.current(), catalog.get("giyim")
    recs = [*urun("Dantelli Fantazi İç Giyim", "giyim", "ic"), *urun("Pamuklu Tişört", "giyim", "tisort")]
    try:
        if ogrenildi:
            catalog.set_current(replace(eski, types={**eski.types, "tisort": replace(tur, key="tisort", label="Tişört", item_words=(), parents=tur.parents[:1])}))
        uyan, yakin, _, m = _bul("tişört arıyorum", recs)
        assert uyan == ["tisort"] and not yakin and m.inside      # oteki yazilislari model bilir
        assert _bul("tişört arıyorum", recs[:1])[:2] == ([], {})
        assert set(_bul("giyim", recs)[0]) == {"ic", "tisort"}
    finally:
        catalog.set_current(eski)


@pytest.mark.parametrize("text", ["{} olacağım", "{} yaptırmam lazım", "{} olmak istiyorum", "{} yaptırıcam", "kızım {} olacak", "bu hafta {} yaptırmalıyız"])
def test_yapilacak_isi_soyleyen_fiil_olcut_degildir(text):
    """"Tıraş olacağım" (ekran goruntusu, 2026-12-31): fiil bir urunun aciklamasinda gecse de arama olcutu olmaz, cumle istek sayilir."""
    for ad in ("tıraş", "masaj", "kolye"):
        recs = find.records({"id": "a", "owner_id": "x", "name": f"{ad} seti", "created_at": None, "attributes": {
            "side": "supply", "type": "urun", "fields": [], "text": "Mutlu olacağım, sahip olmak, yaptırmam, yaptırıcam, olacak, bu hafta yaptırmalıyız"}})
        m = find.Matcher(parse(text.format(ad)), recs)
        assert m.acts and all(w.key not in m.acts for w in m.want.words) and m.subject()
        assert not find.Matcher(parse(f"{ad} arıyorum"), recs).acts and not find.Matcher(parse(f"{ad} alacağım"), recs).acts


def test_fiile_benzeyen_ad_fiil_sayilmaz():
    from app.agent.wants import acts

    assert not any(acts(w) for w in ("kolye", "yorum", "bacagim", "kirmizi", "bmw", "bicagim"))
    recs = find.records({"id": "a", "owner_id": "x", "name": "Rüzgara dayanıklı çakmak", "created_at": None, "attributes": {"side": "supply", "type": "urun", "fields": []}})
    assert not find.Matcher(parse("çakmak istiyorum"), recs).acts and _bul("çakmak istiyorum", recs)[0] == ["a"]
