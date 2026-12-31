"""Tedarikci dosyasini okuma ve fiyat kurali (116; app/supply/feed.py, rule.py): bicim kodda degil veride, fiyat kuruslu dogru,
ic aga baglanti yok."""
import io
import socket

import pytest
from PIL import Image

from app import actions, catalog, supply
from app.agent.jobs import catalog_plan
from app.supply import feed, rule, same, talk, texts
from app.supply import types as kategori
from app.supply.feed import FeedError, Item

BIR = "<products>" + "".join(f"""<product><product_code>H{i}</product_code><title>Tişört {i}</title><category>Giyim &gt; Kadın</category>
  <brand>Bayi</brand><sale_price>247,50</sale_price><currency>TL</currency><stock>{i + 5}</stock><image_1>http://x.com/a{i}.jpg</image_1>
  <description><![CDATA[<p>Güzel &amp; <b>rahat</b></p><script>kod()</script>]]></description>
  <variants><variant><name1>Renk</name1><value1>Siyah</value1><name2>Beden</name2><value2>M</value2><stock>4</stock></variant>
  <variant><name1>Renk</name1><value1>Siyah</value1><name2>Beden</name2><value2>L</value2><stock>1</stock></variant></variants></product>""" for i in range(9)) + "</products>"
IKI = "<root><items>" + "".join(f"""<item><id>{i}</id><model>A-{i}</model><name>Bardak {i}</name><price>1.234,50</price><currency>TRY</currency>
  <quantity>50</quantity><image1>https://x.com/{i}.jpg</image1><detail>Düz</detail><kategori>Mutfak</kategori></item>""" for i in range(4)) + "</items></root>"


def _oku(xml: str) -> tuple[list[Item], int]:
    els = feed.parse(xml.encode())
    return feed.items(els, feed.suggest(els)[0])


def test_two_formats_are_recognized_without_code():
    xs, bad = _oku(BIR)
    a = xs[1]
    assert (len(xs), bad, a.sku, a.buy, a.stock, a.cat) == (9, 0, "H1", 247.5, 6, "Giyim > Kadın")
    assert a.text == "Güzel & rahat" and a.images == ["https://x.com/a1.jpg"] and a.brand == ""      # hepsinde ayni: marka degil, tedarikcinin adi
    assert [o[:2] for o in a.options] == [["Siyah / M", 4], ["Siyah / L", 1]]
    xs, bad = _oku(IKI)
    assert (len(xs), xs[0].sku, xs[0].buy, xs[0].cat) == (4, "A-0", 1234.5, "Mutfak")
    assert supply.unpack(supply.pack(xs)) == xs


def test_bad_rows_and_files():
    xs, bad = _oku(IKI.replace("<currency>TRY</currency>", "<currency>USD</currency>", 1).replace("<name>Bardak 1</name>", "<name></name>"))
    assert (len(xs), bad) == (2, 2)                                    # doviz ve adsiz urun atlanir, sayisi soylenir
    for x in ("bozuk", "<a/>", "<!DOCTYPE a [<!ENTITY b 'c'>]>" + IKI):
        with pytest.raises(FeedError):
            feed.parse(x.encode())


@pytest.mark.parametrize("v,n", [("1.234,56", 1234.56), ("1,234.50", 1234.5), ("12.5", 12.5), ("1.234", 1234), ("0.125", 0.125), ("247 TL", 247), ("yok", None)])
def test_numbers(v, n):
    assert feed.number(v) == n


@pytest.mark.parametrize("u", ["http://a.com/x.xml", "https://localhost/x", "https://u:p@a.com/x", "https://a.com:8443/x", "ftp://a.com"])
def test_links_are_checked(u):
    with pytest.raises(FeedError):
        feed.clean_url(u)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "100.64.0.1"])
async def test_internal_addresses_are_refused(monkeypatch, ip):
    import asyncio

    async def info(*a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)), (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", info)
    with pytest.raises(FeedError):
        await feed.fetch("https://bayi.ornek.com/x.xml")


def test_price_rule():
    r = rule.Rule(percent=30, add_try=10, round_to=5, vat=20)
    assert rule.price(100, r) == 170                                   # 100 + KDV 120, yuzde 30 ile 156, 10 ekle 166, yukari 170
    assert rule.price(100, rule.Rule(percent=10, round_to=1)) == 110   # tam cikan yukari kaymaz
    it = Item(sku="1", name="a", buy=100, stock=20)
    assert rule.state(it, r) is None and rule.state(it, rule.Rule(percent=0, round_to=1)) == "loss"
    assert rule.state(it, r, was=100) == "jump" and rule.state(it, r, was=100, agreed=True) is None and rule.state(it, r, was=160) is None
    assert rule.state(Item(sku="1", name="a", buy=100, stock=2), r) == "stock"
    sec = Item(sku="1", name="a", buy=100, stock=9, options=[["M", 4, None, None], ["L", 1, None, None], ["XL", 7, None, None]])
    assert [o[0] for o in rule.options_of(sec, r)] == ["M", "XL"] and rule.stock_of(sec, r) == 4
    assert rule.state(Item(sku="1", name="a", buy=100, stock=9, options=[["M", 4, 100.0, None], ["L", 5, 120.0, None]]), r) == "options"


def test_which_messages_open_a_catalog():
    link = "https://bayi.ornek.com/urunler.xml?key=abc"
    assert supply.takes(link) and supply.takes(f"bunları satmak istiyorum {link}") and "abc" not in supply.hidden(link)
    assert supply.takes("https://bayi.ornek.com/export/abc?key=k1") and supply.takes("https://ornek.com/urunler/a8f3c9d2e1b7465098fa")
    for x in ("https://www.ornek.com/urun/pamuklu-tisort", "Tişört satmak istiyorum", "https://www.ornek.com/hakkimizda", "Tedarikçi arıyorum", "Evimi boyatmak istiyorum"):
        assert not supply.takes(x), x


def test_banned_goods():
    assert supply.banned("Elektronik Sigara Likiti") and not supply.banned("Pamuklu tişört")


def test_only_the_banned_goods_wait():
    """Yasak sozcugu tasiyan serbest urun beklemez; bir sozcugun istisnasi otekini serbest birakmaz."""
    for x in ("Silikon Mastik Tabanca", "Perçin Tabancası", "Para Saçma Tabancası Parti Oyuncağı", "Paslanmaz Çelik Viski Taşı", "Hava Temizleyici Küllük Sigara Dumanı Filtreli",
              "Tütün Kolonyası 400 cc", "Haftalık İlaç Kutusu", "Böcek İlacı 450 ml", "Tüfek Temizleme Fırçası", "UV Fener Sahte Para Kontrolü"):
        assert not supply.banned(x), x
    for x in ("Kurusıkı Tabanca", "Ses tabancası", "Av Tüfeği Mermi", "Viski 70 cl", "Elektronik sigara kutusu", "Replika çanta bardak hediyeli", "Ağrı kesici ilaç", "Sarma tütün"):
        assert supply.banned(x), x


def test_supplier_names_are_not_personal_data():
    for x in ("Akıllı Saat Uyku ve Sağlık Takibi", "iPhone 13 Kılıf Hivo Series", "Bisiklet Anahtarı 6 7 8 9 10 11 12 13 14 15 16 17 mm", "Uzatma Kablosu 001 175 610002 05 00", "HDMI 2.0 4K@60Hz Switch"):
        assert not supply.bad_name(x), x
    for x in ("Saat 0532 123 45 67", "Saat bilgi@ornek.com", "Saat ornek.com", "Ab", "x" * 81):
        assert supply.bad_name(x), x
    assert supply.short_name("Cam Ekran Koruyucu-(5775)") == "Cam Ekran Koruyucu" and supply.short_name("Set (12)") == "Set (12)"


def test_category_path_and_type():
    assert feed.path("Telefon &gt;&gt;&gt; Kılıflar >>> ") == "Telefon > Kılıflar" and feed.path("Ev / Mutfak > Kap") == "Ev / Mutfak > Kap"
    uzun = feed.path(" > ".join(f"Uzun kategori adı {i}" for i in range(20)))
    assert len(uzun) <= feed.CAT and uzun.endswith("adı 19")            # ayrinti sondadir: iki uzun yol birbirine karismaz
    types = supply.product_types()
    tur = lambda c: supply.type_for(c, types)  # noqa: E731
    ust = types[0].key
    assert (tur("Elektronik > Cep Telefonu"), tur("Giyim > Erkek Gömlekleri"), tur("Aksesuar > Kol Saatleri")) == ("cep_telefonu", "gomlek", "kol_saati")
    assert tur("Telefon > Cep Telefonu Aksesuarları > Kılıflar") == ust  # kilif telefon degildir
    assert tur("Elektronik > Cep Telefonu > Kılıf") == "elektronik" and tur("Elektronik Çakmak") == ust


def test_model_picks_the_type_of_a_category():
    types = supply.product_types()
    ad = kategori._names(types)
    assert ad[0] == types[0].label and any(x.endswith(")") for x in ad[1:])
    # sorulmayan kategori, olmayan tur ve bozuk deger alinmaz
    assert kategori.picked({"esleme": {"0": types[2].label.upper(), "1": "Olmayan tür", "2": 3, "3": None, "7": types[1].label}}, ["Küpe", "Kolye", "Yüzük", "Saat"], types) == {"Küpe": types[2].key}
    assert kategori.picked({"esleme": {"0": ad[5]}}, ["Küpe"], types) == {"Küpe": types[5].key}
    assert kategori.picked({"esleme": [1]}, ["Küpe"], types) == kategori.picked(None, ["Küpe"], types) == {}
    # meslek kolu urunun turu degildir: satis ilani alan tur ya da onun ustu
    kind = supply.listing_kind()
    assert all(kind in t.routes or any(kind in x.routes and t.key in catalog.path(x.key) for x in types) for t in types)


@pytest.mark.parametrize("soz,evet", [("xml bayiliği ile satış", True), ("xml bayiliği ilasatış", True), ("Hepsibayi ürünlerini satmak istiyorum", True), ("xml ekle", True),
                                      ("bayilik almak istiyorum", False), ("ürünlerimi satmak istiyorum", False), ("xml nedir?", False), ("abayı satmak istiyorum", False)])
def test_sentence_opens_the_catalog(soz, evet):
    assert supply.takes(soz) is evet


def test_plan_follows_the_catalog():
    kind = actions.catalog_kind()
    adim = lambda phase: [s["status"] for s in catalog_plan(kind, phase)]  # noqa: E731
    assert adim(supply.SETUP)[:2] == ["now", "next"] and adim(supply.READY)[:2] == ["done", "now"] and set(adim(supply.LIVE)) == {"done"}


def test_barcode_must_be_real():
    assert same.gtin("4006381333931") == same.gtin("400638 1333931") == same.gtin("04006381333931") == "4006381333931"
    assert same.gtin("036000291452") == "0036000291452" and same.gtin("96385074") == "96385074"
    for x in ("HS123456", "AKYI-037273", "4006381333932", "2012345678900", "0000000000000", "12345", "", None):
        assert same.gtin(x) is None, x
    xml = BIR.replace("<brand>", "<barcode>4006381333931</barcode><brand>", 1)
    xs = _oku(xml)[0]
    assert [x.gtin for x in xs[:2]] == ["4006381333931", ""] and xs[0].sku == "H0"


def test_same_product_by_name_and_picture():
    n = same.Names({"a": "iPhone 13 Şeffaf Silikon Kılıf", "b": "Çelik Termos 500 ml", "c": "Bardak"})
    assert n.near("Şeffaf Silikon Kılıf iPhone 13", set())[0] == "a" and n.near("Şeffaf Silikon Kılıf iPhone 13", {"a"}) is None
    assert n.near("iPhone 14 Şeffaf Silikon Kılıf", set()) is None and n.near("Çelik Termos 750 ml", set()) is None and n.near("Cam vazo", set()) is None

    def resim(boy: int, ters: bool = False) -> bytes:
        im = Image.new("RGB", (boy, boy), "white")
        for x in range(boy):
            for y in range(boy):
                k = ((x * 9 // boy) * 5 + (y * 8 // boy) * 3) % 7 * 36
                im.putpixel((x, y), (255 - k if ters else k,) * 3)
        b = io.BytesIO()
        im.save(b, "JPEG", quality=85)
        return b.getvalue()
    duz = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(duz, "JPEG")
    a = same.mark(resim(270))
    assert same.alike(a, same.mark(resim(180))) and not same.alike(a, same.mark(resim(270, True)))
    assert not same.alike(same.mark(duz.getvalue()), same.mark(duz.getvalue()))        # duz zemin bir sey soylemez


def test_saved_choices_survive_the_new_category_form():
    f = supply.tidy({"config": {"categories": {"Giyim >>> Kadın": "giyim"}, "seen_cats": ["Giyim >>> Kadın"]}})
    assert f["config"] == {"categories": {"Giyim > Kadın": "giyim"}, "seen_cats": ["Giyim > Kadın"]}
    eski = supply.pack([Item(sku="1", name="a", buy=1, stock=1, cat="Giyim >>> Kadın")])
    assert supply.unpack(eski)[0].cat == "Giyim > Kadın"


AD = ["Telefon > Aksesuar > Kılıflar", "Bilgisayar > Aksesuar > Tablet Kılıfları", "Ev / Mutfak > Termoslar", "Kadın > Küpe", "Kadın > Kolye", "Bahçe Aydınlatması"]


@pytest.mark.parametrize("soz,on,off,yalniz", [
    ("telefon kılıflarını ekle", [0], [], False), ("Kılıfları sat, tablet kılıflarını çıkar", [0], [1], False), ("sadece küpe ve kolye", [3, 4], [], True),
    ("mutfak ürünlerini satmak istiyorum", [2], [], False), ("hepsini ekle, bahçeyi çıkar", [0, 1, 2, 3, 4], [5], False), ("termosları satmayalım", [], [2], False)])
def test_categories_are_picked_by_talking(soz, on, off, yalniz):
    p, lost = talk.local(soz, AD)
    assert (p["on"], p["off"], p["only"], lost) == ([AD[i] for i in on], [AD[i] for i in off], yalniz, [])


def test_price_rule_by_talking():
    kural = lambda t: talk.local(t, AD)[0]["rule"]  # noqa: E731
    assert kural("kârı %40 yap") == {"percent": 40} and kural("yüzde 35 kâr koy, 10 TL ekle") == {"percent": 35, "add_try": 10}
    assert talk.local("kârı %40 yap", AD)[1] == [] and talk.local("sadece kişisel bakım, kâr da yüzde 40", AD)[1]   # ikincisi modele sorulur
    assert kural("stoğu 5 adetten az olanı satma") == {"min_stock": 5} and talk._allowed({"percent": 900, "add_try": 5}, talk.Rule) == {"add_try": 5}
    gider = lambda t: talk.local(t, AD)[0]  # noqa: E731
    assert gider("komisyon %3,5, kargo gideri 70 TL")["costs"] == {"fee": 3.5, "ship": 70} and gider("komisyon oranı yüzde 4")["rule"] == {}      # komisyon kar orani degildir
    p = gider("kârı %40 yap, komisyon %4")
    assert p["rule"] == {"percent": 40} and p["costs"] == {"fee": 4}


def test_loss_after_costs():
    r = rule.Rule(percent=10, round_to=1)
    kalan = lambda **c: float(rule.left(rule.price(100, r), rule.cost(100, r), c))  # noqa: E731
    assert kalan(ship=70, fee=4, paid=90) == 22 and kalan(ship=70, fee=4, paid=0) == -64.4      # ucretsiz kargoyu satici oder
    assert kalan(ship=70, fee=4, paid=None) == 5.6                                               # kargosuz satis: yalniz komisyon


def test_text_checks():
    """Bilgide olmayan sayi, saglik vaadi ve satis kosulu gecen cumle atilir; kopya ve cok benzeyen metin ayrilir."""
    src = {"ad": "Çelik termos 500 ml", "kategori": "Mutfak > Termos", "bilgi": "Çift cidarlı paslanmaz çelik gövde. Ağrı giderir. 2 yıl garantili. Sızdırmaz kapak, 6 saat sıcak tutar."}
    kaynak = texts._flat(src)
    iyi = ["Bu çelik termos 500 ml sıvı alır.", "Gövdesi çift cidarlı paslanmaz çeliktir.", "Kapağı sızdırmaz, içeceği 6 saat sıcak tutar."]
    assert all(texts.fair(x, kaynak) for x in iyi)
    for kotu in ("İçeceği 12 saat sıcak tutar.", "Ağrıyı giderir.", "Ürün 2 yıl garantilidir.", "Kargo ücretsizdir.", "Hemen al!", "Bilgi için 0532 111 22 33."):
        assert not texts.fair(kotu, kaynak), kotu
    uzun = " ".join([*iyi, "Mutfakta, işte ya da yolda sıcak içecek taşımak isteyenler bu ürünü kullanabilir ve kapağını sıkıca kapatabilir."])
    assert texts.verdict(texts.split(uzun), src, 4) == ("ready", uzun)
    assert texts.verdict(iyi[:1], src, 1)[0] == "short" and texts.verdict(iyi[:1], src, 4)[0] == "doubt"
    ayni = "Bebek arabası için yağmurluk şeffaf malzemeden üretilmiştir ve arabanın üstünü bütünüyle kapatır, yanlarda hava delikleri bulunur, katlanıp çantada taşınabilir, cırt bantla takılır."
    assert texts.verdict([ayni], {"ad": "Yağmurluk", "kategori": "Bebek", "bilgi": ayni}, 1)[0] == "copy"
    assert texts.poor({**src, "bilgi": "Çelik termos 500 ml mavi"}) and not texts.poor(src)              # yalniz ad: modele sorulmaz
    raf = texts.Shelf()
    raf.add(uzun)
    assert raf.near(uzun.replace("500 ml", "750 ml")) and not raf.near(ayni)


def test_what_the_photo_shows():
    """Fotografta gorunen: adla uyusmazsa hic alinmaz, iddia ve iletisim atilir; parcanin urunle geldigi soylenemez."""
    ok = {"uyuyor": True, "gorunen": ["mavi gövde", "iki düğme", "Antibakteriyel", "www.ornek.com", "0532 111 22 33", 5]}
    assert texts.seen(ok) == ["mavi gövde", "iki düğme"]
    for bos in (None, {}, {**ok, "uyuyor": False}, {**ok, "gorunen": ["mavi gövde"]}, {**ok, "gorunen": "mavi"}):
        assert texts.seen(bos) == [], bos
    src = {"ad": "Tıraş makinesi", "kategori": "Bakım", "bilgi": "", "gorunen": ["siyah gövde", "4 tarak"]}
    assert texts.shown("Gövdesi siyahtır, yanında 4 tarak görülür.", src) and not texts.shown("4 tarak ürüne dahildir.", src)
    assert not texts.shown("Sette 4 tarak vardır.", src) and texts.shown("Sette 4 tarak vardır.", {**src, "bilgi": "Sette 4 tarak"})
    assert texts.shown("4 tarak ürüne dahildir.", {**src, "gorunen": []})                               # yalniz fotograftan yazilanda
    assert texts.fair("Üzerinde 22 W yazar.", texts._flat({**src, "gorunen": ["22 W yazısı"]}))


def test_other_talk_is_left_alone():
    for x in ("merhaba", "evimi boyatmak istiyorum", "bu nasıl çalışıyor?", "kargo ne zaman gelir"):
        assert talk.local(x, AD) is None, x
    assert talk.local("kadın takılarını ekle", AD)[1]                # adiyla bulunamadi: modele sorulur
