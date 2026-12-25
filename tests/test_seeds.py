"""Veri tohumlari (049): paket dosyalari ve ureticiler, veritabani olmadan.

Paketler db/seed/sources/*.json: kaynak kaydi (Anayasa 14.1) eksiksiz, anahtarlar tekil, secenek anahtari
uygulamanin katlama kuralina uyar (kullanicinin sectigi "Fiat" ile tohumdaki ayni kayit olsun), fiyat yok.
"""
import json
import re
import shutil
import subprocess

import pytest

from app.agent.options import key
from app.seeds import ROOT, SOURCES, detsis, gpc, kesif, label, myk, option, rules, title, tsb, tuik, wikidata

_SRC_REQ = ("key", "label", "publisher", "version", "license", "use", "retention")


def _packages() -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(SOURCES.glob("*.json"))}


def test_packages_are_well_formed():
    pk = _packages()
    assert {"koop_turleri", "tsb_otomobil"} <= set(pk)
    for name, doc in pk.items():
        src = doc["source"]
        assert src["key"] == name, name
        assert all(str(src.get(f, "")).strip() for f in _SRC_REQ), name
        assert isinstance(src["official"], bool)
        recs = doc["records"]
        assert recs and len({(r["kind"], r["key"]) for r in recs}) == len(recs), name
        keys = {r["key"] for r in recs}
        for r in recs:
            assert r["kind"] in ("actor_type", "option", "qualification", "product_class", "public_body", "classification")
            assert not any(re.search(r"fiyat|price|deger_try|kasko", k) for k in r), r
            if r["kind"] == "classification":       # 049: anahtar 60, ad 200 karakter
                assert r["key"] == myk.key_of(r["scheme"], r["code"]) and re.match(r"^[a-z][a-z0-9_]{1,59}$", r["key"])
                assert re.match(r"^[0-9A-Za-z][0-9A-Za-z./_-]{0,29}$", r["code"]) and 1 <= len(r["label"]) <= 200
                assert 1 <= r["level"] <= 8 and (r["level"] == 1) == ("parent" not in r)
                assert r.get("parent") is None or r["parent"] in keys, r
                assert not tuik.HIDDEN.search(json.dumps(r, ensure_ascii=False)), r
            elif r["kind"] in ("qualification", "product_class", "public_body"):
                # 049 core.seed_code_key: scheme_kod
                assert r["key"] == myk.key_of(r["scheme"], r["code"]) and re.match(r"^[a-z][a-z0-9_]{1,39}$", r["key"])
                assert 1 <= len(r["label"]) <= 120
                if r["kind"] == "product_class":
                    assert (r["level"] == 1) == ("parent" not in r)
                    assert r.get("parent") is None or r["parent"] in keys, r
            elif r["kind"] == "option":
                assert r["k"] == key(r["label"]) and 1 <= len(r["label"]) <= 60
                assert r["key"] == ".".join((r["type"], r["field"], r.get("under_k", ""), r["k"]))
                if r.get("under_field"):
                    assert any(x["key"] == ".".join((r["type"], r["under_field"], "", r["under_k"])) for x in recs)
            else:
                assert len(r["parents"]) == 1 and re.match(r"^[a-z][a-z0-9_]{1,39}$", r["key"])


def test_cooperative_types_are_official_subtypes():
    doc = _packages()["koop_turleri"]
    assert doc["source"]["official"] is True
    recs = doc["records"]
    assert len(recs) == 35 and {r["parents"][0] for r in recs} == {"kooperatif"}
    labels = {r["label"] for r in recs}
    assert {"Konut yapı kooperatifi", "Kadın girişimi üretim ve işletme kooperatifi", "Tarım kredi kooperatifi"} <= labels
    assert {r["authority"] for r in recs} == {"Ticaret Bakanlığı", "Tarım ve Orman Bakanlığı",
                                             "Çevre, Şehircilik ve İklim Değişikliği Bakanlığı"}


def test_tsb_package_is_proposed_names_only():
    doc = _packages()["tsb_otomobil"]
    assert doc["source"]["official"] is False   # model adi kuralla cikarildi: yonetici acar
    brands = {r["label"] for r in doc["records"] if r["field"] == "marka"}
    assert {"Fiat", "Renault", "Togg", "Mercedes-Benz", "BMW"} <= brands
    assert not brands & {"Zirai Traktor", "Motorsiklet", "Scania"}
    fiat = [r["label"] for r in doc["records"] if r.get("under_k") == "fiat"]
    assert "Egea" in fiat and "Doblo" in fiat


def test_title_casing():
    assert title("ALFA") == "Alfa" and title("X-TRAIL") == "X-Trail" and title("XC60") == "XC60"
    assert title("TIGGO3") == "Tiggo3" and title("TT") == "TT" and title("i20") == "i20"
    assert title("ID.BUZZ", {"ID"}) == "ID.Buzz" and title("AUDI") == "Audi"   # Turkce ı degil
    assert label("LAND ROVER") == "Land Rover"


def test_option_record_key_matches_app_folding():
    r = option("otomobil", "model", "Model", "Egea", under=("marka", "fiat"), rank=2)
    assert r == {"kind": "option", "key": "otomobil.model.fiat.egea", "type": "otomobil", "field": "model",
                 "field_label": "Model", "k": "egea", "label": "Egea", "under_field": "marka", "under_k": "fiat",
                 "rank": 2}
    assert option("otomobil", "marka", "Marka", "!!!") is None


def test_tsb_model_extraction_and_exclusions():
    cfg = {"type": "otomobil", "brand_field": ["marka", "Marka"], "model_field": ["model", "Model"],
           "exclude_brands": ["MOTORSIKLET"], "exclude_words": ["KAMYON"], "keep": ["BMW"],
           "brand_alias": {"TOFAS-FIAT": {"brand": "Fiat"}, "RANGE ROVER": {"brand": "Land Rover", "model_prefix": "Range Rover"}},
           "join": ["GRAND", "MODEL"], "skip": ["THE"], "letter_series": True}
    assert tsb.model_of("EGEA SEDAN 1.4 FIRE EASY", cfg) == "EGEA"
    assert tsb.model_of("GRAND SANTA FE 2.2", cfg) == "GRAND SANTA"
    assert tsb.model_of("MODEL Y LONG RANGE", cfg) == "MODEL Y"
    assert tsb.model_of("C 200 D AMG", cfg) == "C Serisi"
    assert tsb.model_of("THE BEETLE 1.2", cfg) == "BEETLE"
    assert tsb.model_of("3.0 SDV6 VOGUE", cfg) is None and tsb.model_of("TRAN.ICA3 350", cfg) is None
    rows = [("TOFAS-FIAT", "EGEA SEDAN 1.4"), ("TOFAS-FIAT", "EGEA CROSS 1.6"), ("TOFAS-FIAT", "DOBLO 1.3"),
            ("MOTORSIKLET", "HONDA CBR 600"), ("FORD", "KAMYON CARGO 1846"), ("RANGE ROVER", "EVOQUE 2.0"),
            ("RANGE ROVER", "3.0 SDV6"), ("BMW", "320d SEDAN 2.0")]
    recs, st = tsb.build(rows, cfg)
    got = {(r["field"], r.get("under_k", ""), r["label"], r["rank"]) for r in recs}
    assert ("marka", "", "Fiat", 1) in got and ("model", "fiat", "Egea", 1) in got and ("model", "fiat", "Doblo", 2) in got
    assert ("model", "landrover", "Range Rover", 1) in got and ("model", "landrover", "Range Rover Evoque", 2) in got
    assert ("model", "bmw", "320d", 1) in got
    assert not any(r["label"] in ("Ford", "Motorsiklet") for r in recs)
    assert st["skipped"] == {"marka": 1, "kelime": 1}


def test_wikidata_brand_counting():
    cfg = {"alias": {"Samsung Electronics": "Samsung", "Samsung Galaxy": "Samsung", "Redmi": "Xiaomi"},
           "drop": ["Foxconn"], "min_models": 2}

    def b(m, br="", mf=""):
        r = {"m": {"value": f"http://www.wikidata.org/entity/{m}"}}
        if br:
            r["brLabel"] = {"value": br}
        if mf:
            r["mfLabel"] = {"value": mf}
        return r

    rows = [b("Q1", "Samsung Galaxy", "Samsung Electronics"), b("Q2", mf="Samsung Electronics"), b("Q3", "Q493064", "Samsung Electronics"),
            b("Q4", "Redmi", "Xiaomi"), b("Q5", mf="Xiaomi"), b("Q6", mf="Foxconn"), b("Q7", mf="Foxconn"), b("Q8", mf="Tek")]
    assert wikidata.brands(rows, cfg) == [("Samsung", 3), ("Xiaomi", 2)]
    # yeni modeli olan marka, toplami fazla olan eski markanin onune gecer
    rows += [b("Q9", mf="Eski"), b("Q10", mf="Eski"), b("Q11", mf="Eski"), b("Q12", mf="Eski")]
    rows += [b("Q200", mf="Yeni"), b("Q201", mf="Yeni")]
    assert [x[0] for x in wikidata.brands(rows, cfg | {"recent_qid": 100})] == ["Yeni", "Eski", "Samsung", "Xiaomi"]


def test_myk_list_parsing():
    page = """<table><tr data-yet-group="12UY0046-4"><td class="myk-uy-ad"> Aşçı </td><td><span class="myk-tag x">4</span></td>
    <td class="myk-uy-sektor">Turizm, Konaklama, Yiyecek ve İçecek Hizmetleri</td></tr>
    <tr data-yet-group="12UY0046-4"><td class="myk-uy-ad">Aşçı (eski revizyon)</td></tr>
    <tr data-yet-group="11UY0011-3"><td class="myk-uy-ad">Çelik Kaynakçısı</td><td><span class="myk-tag">3</span></td>
    <td class="myk-uy-sektor">Metal</td></tr></table>"""
    items = myk.parse(page)
    assert items["12UY0046-4"] == {"label": "Aşçı", "level": 4, "sector": "Turizm, Konaklama, Yiyecek ve İçecek Hizmetleri"}
    recs = myk.build(items, {"scheme": "myk"}, {"11UY0011-3": "5544 ek-1"}, {"11UY0011-3"})
    assert [r["key"] for r in recs] == ["myk_11uy0011_3", "myk_12uy0046_4"]
    assert recs[0]["mandatory"] == "5544 ek-1" and recs[0]["hazardous"] is True
    assert "mandatory" not in recs[1] and "hazardous" not in recs[1]


def test_myk_package_is_official():
    doc = _packages()["myk_yeterlilik"]
    assert doc["source"]["official"] is True
    recs = doc["records"]
    assert len(recs) > 500 and all(r["kind"] == "qualification" and r["scheme"] == "myk" for r in recs)
    assert any(r["label"] == "Aşçı" for r in recs)
    assert sum(1 for r in recs if r.get("mandatory")) > 100


def test_gpc_turkish_names():
    cfg = rules("gpc_urun_agaci")
    tr = {"Drills": "Matkaplar", "Cooking Utensils": "Pişirme kapları", "Toys/Games -": "Oyuncak ve oyunlar -",
          "Broccoliplants (Brassica Oleracea var. Italica)": "Brokoli bitkisi"}
    n = gpc.Namer(cfg, tr)
    assert n.name("Drills", "Tools/Equipment") == "Matkaplar"
    assert n.name("Drills (Powered)", "Tools/Equipment") == "Matkaplar (elektrikli/motorlu)"
    assert n.name("Drills (Powered) Other", "Tools/Equipment") == "Matkaplar (elektrikli/motorlu) (diğer)"
    assert n.name("Cooking Utensils Variety Packs", "Kitchen") == "Pişirme kapları karma paketleri"
    assert n.name("Toys/Games - Other", "Toys/Games") == "Oyuncak ve oyunlar (diğer)"
    # Bitkilerde bilimsel ad korunur; kesme cicek / canli bitki kuralla
    assert n.name("Broccoliplants (Brassica Oleracea var. Italica)", "Crops") == "Brokoli bitkisi (Brassica oleracea var. italica)"
    assert n.name("Dianthus Barbatus - Cut Flowers", "Horticulture Plants") == "Dianthus barbatus (kesme çiçek)"
    assert n.name("Chamelaucium Other - Live Plants", "Horticulture Plants") == "Chamelaucium (diğer, canlı bitki)"
    assert n.name("Unknown Thing", "Tools/Equipment") is None

    doc = {"DateUtc": "30/11/2026", "Schema": [{"Level": 1, "Code": 80000000, "Title": "Tools/Equipment", "Active": True, "Childs": [
        {"Level": 2, "Code": 80010000, "Title": "Tools/Equipment", "Active": True, "Childs": [
            {"Level": 3, "Code": 80011100, "Title": "Drills", "Active": True, "Childs": [
                {"Level": 4, "Code": 10000001, "Title": "Drills (Powered)", "Active": True, "Childs": [
                    {"Level": 5, "Code": 20000001, "Title": "Type of Drill", "Active": True, "Childs": []}]},
                {"Level": 4, "Code": 10000002, "Title": "Old Drills", "Active": False, "Childs": []},
                {"Level": 4, "Code": 10000003, "Title": "Laser Drills", "Active": True, "Childs": []}]}]}]}]}
    recs, missing = gpc.build(doc, cfg, tr | {"Tools/Equipment": "Aletler ve ekipmanlar"})
    assert missing == ["Laser Drills"]                 # cevirisi olmayan ad paketi durdurur (main)
    assert [(r["key"], r["level"], r.get("parent")) for r in recs] == [
        ("gpc_80000000", 1, None), ("gpc_80010000", 2, "gpc_80000000"), ("gpc_80011100", 3, "gpc_80010000"),
        ("gpc_10000001", 4, "gpc_80011100")]           # nitelik duzeyi ve pasif dugum alinmaz
    assert recs[-1]["label"] == "Matkaplar (elektrikli/motorlu)" and recs[-1]["label_en"] == "Drills (Powered)"
    assert gpc.version(doc) == "v20261130"


def test_gpc_package_is_proposed_tree():
    doc = _packages()["gpc_urun_agaci"]
    assert doc["source"]["official"] is False          # Turkce adlar model onerisi: yonetici acar
    recs = doc["records"]
    levels = {lv: sum(1 for r in recs if r["level"] == lv) for lv in (1, 2, 3, 4)}
    assert levels[1] > 30 and levels[4] > 4000 and len(recs) == sum(levels.values())
    labels = {r["label"] for r in recs}
    assert {"Giyim", "Matkaplar", "Buzdolapları"} <= labels
    assert not any(re.search(r"\b(Other|Variety Pack|Powered)\b", r["label"]) for r in recs)


def test_type_gets_product_class_only_from_candidates():
    from app.agent.typebuild import TypeOut, class_from

    classes = [{"key": "gpc_10000001", "code": "10000001", "path": "Aletler › Matkaplar"}]
    out = TypeOut(label="Matkap", goods=True, urun_sinifi="10000001")
    assert class_from(out, classes) == "gpc_10000001"
    assert class_from(out.model_copy(update={"urun_sinifi": "99999999"}), classes) is None   # aday disi
    assert class_from(out.model_copy(update={"goods": False}), classes) is None              # hizmet
    assert class_from(out.model_copy(update={"urun_sinifi": None}), classes) is None


def test_tuik_cpa_rows():
    assert tuik.sentence("TARIM, ORMANCILIK VE BALIKÇILIK ÜRÜNLERİ") == "Tarım, ormancılık ve balıkçılık ürünleri"
    assert tuik.sentence("İMALAT ÜRÜNLERİ") == "İmalat ürünleri" and tuik.sentence("ısıtıcılar") == "Isıtıcılar"
    assert tuik.sentence("Diğer bilgi teknolojisi (BT) hizmetleri") == "Diğer bilgi teknolojisi (BT) hizmetleri"
    long = "Buğday, mısır, çeltik, arpa, çavdar, yulaf hariç diğer tahıllar ile baklagillerin ve yağlı tohumların " \
           "tohumları ve benzeri ürünler"

    def row(kod, up, duzey, tanim, en=""):
        return {"satirId": 1, "kod": kod, "ust_kod": up, "duzey": duzey, "tanim": tanim, "tanim_en": en}

    rows = [row("A", None, 1, "TARIM ÜRÜNLERİ", "PRODUCTS OF AGRICULTURE"), row("01", "A", 2, "Bitkisel ürünler"),
            row("01.1", "01", 3, "Tek yıllık ürünler"), row("01.11", "01.1", 4, "Tahıllar"),
            row("01.11.1", "01.11", 5, "Buğday"), row("01.11.11", "01.11.1", 6, "Durum buğdayı", "Durum wheat"),
            row("01.11.12", "01.11.1", 6, long), row("01.11.11", "01.11.1", 6, "Tekrar"),
            row("99.9", "99", 3, "Ustu yok"), row("99.99", "99.9", 4, "Ustunun ustu yok"), row("B", None, 1, "")]
    recs = {r["code"]: r for r in tuik.build(rows, rules("tuik_cpa"))}
    assert set(recs) == {"A", "01", "01.1", "01.11", "01.11.1", "01.11.11", "01.11.12"}
    assert recs["A"] == {"kind": "product_class", "key": "cpa_a", "scheme": "cpa", "code": "A", "level": 1,
                         "label": "Tarım ürünleri", "label_en": "PRODUCTS OF AGRICULTURE"}
    assert recs["01.11.11"]["parent"] == "cpa_01_11_1" and recs["01.11.11"]["label"] == "Durum buğdayı"
    assert len(recs["01.11.12"]["label"]) <= 120 and recs["01.11.12"]["label"].endswith("…")
    assert recs["01.11.12"]["description"] == long


def test_tuik_package_is_official_tree():
    doc = _packages()["tuik_cpa"]
    assert doc["source"]["official"] is True
    recs = doc["records"]
    assert len(recs) > 5000 and {r["level"] for r in recs} == {1, 2, 3, 4, 5, 6}
    by = {r["code"]: r for r in recs}
    assert by["A"]["label"] == "Tarım, ormancılık ve balıkçılık ürünleri"
    assert by["10.82.2"]["label"] == "Çikolata ve şekerlemeler"


def test_tuik_lists_build_keeps_hierarchy():
    """Genel siniflama: tekrar eden kod, kendini ust gosteren satir, sonda noktali ust kod, farkli tire, gorunmez
    karakter, eksik ara duzey; kurum adlari bas harf buyuk, Ingilizce sutunu kullanilmayan liste."""
    def row(kod, up, duzey, tanim, en=""):
        return {"kod": kod, "ust_kod": up, "duzey": duzey, "tanim": tanim, "tanim_en": en}

    rows = [row("1", None, 1, "GENEL YÖNETİM", "5018 sayılı Kanun kapsamındaki idareler"),
            row("1.5.3.", "1", 2, "BELEDİYELER"), row("1.5.3.1", "1.5.3", 3, "Ankara - Çankaya Belediyesi"),
            row("1.5.3.1", "1.5.3", 3, "Ankara - Çankaya Belediyesi (eski kayıt)"),
            row("1A03", "1", 2, "Escherichia coli\u200b enfeksiyonları", "-"), row("1A03.0", "1A03.0", 3, "Enteropatojenik"),
            row("612.90", "612.9", 3, "Deri eşya"), row("612", "1", 2, "Deri"),
            row("Block\u20111", "1", 2, "Blok"), row("x1", "Block-1", 3, "Blok altı"),
            row("9.9", "9", 2, "Ustu yok"), row("bad code", "1", 2, "Bozuk kod"), row("2", None, 9, "Düzey yok")]
    cfg = {"kind": "classification", "scheme": "kamu", "case": "title", "duplicates": "suffix", "label_en": False}
    recs = {r["code"]: r for r in tuik.build(rows, cfg)}
    assert set(recs) == {"1", "1.5.3", "1.5.3.1", "1.5.3.1-2", "1A03", "1A03.0", "612.90", "612", "Block-1", "x1"}
    assert recs["1"] == {"kind": "classification", "key": "kamu_1", "scheme": "kamu", "code": "1", "level": 1,
                         "label": "Genel Yönetim"}                                     # Ingilizce sutun alinmadi
    assert recs["1.5.3"]["label"] == "Belediyeler" and recs["1.5.3.1"]["parent"] == "kamu_1_5_3"
    assert recs["1.5.3.1-2"]["key"] == "kamu_1_5_3_1_2" and recs["1.5.3.1-2"]["parent"] == "kamu_1_5_3"
    assert recs["1A03"]["label"] == "Escherichia coli enfeksiyonları" and recs["1A03.0"]["parent"] == "kamu_1a03"
    assert recs["612.90"]["parent"] == "kamu_612"                                       # 612.9 yok: 612
    assert recs["x1"]["parent"] == "kamu_block_1"
    first = tuik.build(rows, {"kind": "classification", "scheme": "kamu"})          # varsayilan: ilk kayit, cumle
    assert {r["code"] for r in first} == set(recs) - {"1.5.3.1-2"}
    assert next(r for r in first if r["code"] == "1")["label"] == "Genel yönetim"
    long = tuik.build([row("A", None, 1, "Ad " * 120)], {"kind": "classification", "scheme": "k"})[0]
    assert len(long["label"]) <= 200 and long["description"].startswith("Ad Ad")


def test_tuik_list_packages_cover_every_rule():
    cfg = rules("tuik_siniflamalar")
    schemes = [x["scheme"] for x in cfg["lists"]]
    assert len(schemes) == len(set(schemes)) and len({x["surum"] for x in cfg["lists"]}) == len(schemes)
    assert all(str(x["tur"]) in cfg["groups"] for x in cfg["lists"])
    pk = _packages()
    for x in cfg["lists"]:
        doc = pk[f"tuik_{x['scheme']}"]
        assert doc["source"]["official"] is True and doc["source"]["group"] == cfg["groups"][str(x["tur"])]
        assert f"TÜİK sürüm {x['surum']})" in doc["source"]["version"]
        assert {r["kind"] for r in doc["records"]} == {"classification"} and {r["scheme"] for r in doc["records"]} == {x["scheme"]}
    by = {s: {r["code"]: r for r in pk[f"tuik_{s}"]["records"]} for s in ("nace", "isco", "kamusektor", "icd11")}
    assert by["nace"]["43.34"]["label"] == "Boya ve cam işleri" and by["nace"]["43.34"]["parent"] == "nace_43_3"
    assert by["isco"]["5120"]["label"] == "Aşçılar"
    assert sum(r["label"].endswith("Belediyesi") for r in by["kamusektor"].values()) > 1000
    assert by["icd11"]["1A03.0"]["parent"] == "icd11_1a03"                             # kendini ust gosteren satir
    text = (SOURCES / "tuik_nace.json").read_text(encoding="utf-8")
    assert text.count("\n") < len(by["nace"]) + 40                                     # kayit basina bir satir


def test_kesif_report_lists_forms_links_and_services():
    page = """<html><title> DETSİS  Sorgu </title><form action="/Ara.do"><input name="kurumAdi"><select name="il">
    </select></form><a href="/Kurum/Detay?id=5">x</a><script src="/main.js"></script>
    <script>fetch("/api/kurum/ara?q=" + q); var u = 'KurumBirimSorgulaWs';</script></html>"""
    lines, links = kesif.describe("https://www.detsis.gov.tr/", page)
    text = "\n".join(lines)
    assert "baslik: DETSİS Sorgu" in text and "form: /Ara.do alanlar=['il', 'kurumAdi']" in text
    assert "https://www.detsis.gov.tr/main.js" in links and "https://www.detsis.gov.tr/Kurum/Detay?id=5" in links
    assert "servis: /api/kurum/ara?q=" in text and "servis: KurumBirimSorgulaWs" in text
    assert kesif.decode("Ürün".encode("cp1254"), "text/html; charset=windows-1254") == "Ürün"


def test_detsis_names_and_crawl():
    assert detsis.tr_title("ANKARA BÜYÜKŞEHİR BELEDİYESİ BAŞKANLIĞI") == "Ankara Büyükşehir Belediyesi Başkanlığı"
    assert detsis.tr_title("T.C. SAĞLIK BAKANLIĞI VE BAĞLI KURULUŞLARI") == "T.C. Sağlık Bakanlığı ve Bağlı Kuruluşları"
    assert detsis.tr_title("İÇİŞLERİ BAKANLIĞI") == "İçişleri Bakanlığı" and detsis.tr_title("TBMM BAŞKANLIĞI") == "TBMM Başkanlığı"
    assert detsis.tr_title("Milli Eğitim Bakanlığı") == "Milli Eğitim Bakanlığı"
    assert detsis.items({"data": [{"id": 1}], "totalCount": 3}) == ([{"id": 1}], 3)
    assert detsis.items({"data": {"data": [{"id": 1}], "totalCount": 1}}) == ([{"id": 1}], 1)
    assert detsis.code_of({"detsisNo": 12345678}) == "12345678" and detsis.code_of({"detsisNo": "x"}) is None

    cfg = rules("detsis_kurumlar") | {"max_depth": 3, "page_size": 2, "gap_seconds": 0}

    class Fake:
        n = 0

        def get(self, path, params=None, kind=""):
            self.n += 1
            if "topmenu" in path:
                return {"data": [{"id": 1, "birimAdi": "İÇİŞLERİ BAKANLIĞI", "ingilizceAdi": "Ministry of Interior"}]}
            if path == cfg["detail"]:
                no = {1: 11111111, 2: 22222222, 3: 33333333}.get(params["birimId"])
                return {"data": [{"detsisNo": no, "statuAdi": "Merkez", "kurumHiyerarsisi": "İçişleri"}] if no else []}
            uid = int(path.rsplit("/", 1)[1])
            if uid == 1:
                page = {1: [{"id": 2, "birimAdi": "ANKARA VALİLİĞİ", "anaKurumMu": True},
                            {"id": 9, "birimAdi": "DESTEK BİRİMİ", "anaKurumMu": False}],
                        2: [{"id": 3, "birimAdi": "İZMİR VALİLİĞİ", "anaKurumMu": True, "detsisNo": "44444444"}]}
                return {"data": page.get(params["page"], []), "totalCount": 3}
            return {"data": [{"id": 99, "birimAdi": "DÖRDÜNCÜ DÜZEY", "anaKurumMu": True}], "totalCount": 1}

    recs = {r["code"]: r for r in detsis.crawl(cfg, Fake())}
    assert set(recs) == {"11111111", "22222222", "44444444"}       # ana kurum olmayan ve max_depth alti alinmaz
    assert recs["11111111"] == {"kind": "public_body", "key": "detsis_11111111", "scheme": "detsis", "code": "11111111",
                                "label": "İçişleri Bakanlığı", "level": 1, "label_en": "Ministry of Interior",
                                "status": "Merkez", "hierarchy": "İçişleri"}
    assert recs["22222222"]["parent"] == "detsis_11111111" and recs["22222222"]["label"] == "Ankara Valiliği"
    assert recs["44444444"]["level"] == 2 and "status" not in recs["44444444"]   # numara satirda: kunye istenmez


def test_detsis_browser_script_feeds_builder(tmp_path):
    """detsis_tarayici.js sahte servisle node'da calisir; indirdigi dosyadan --dosya ayni kayitlari uretir."""
    js = (ROOT / "app" / "seeds" / "detsis_tarayici.js").read_text(encoding="utf-8")
    cfg = rules("detsis_kurumlar")
    for k in ("api", "top", "children", "detail"):
        assert f'{k}: "{cfg[k]}"' in js
    for k in ("only_main", "max_depth", "page_size", "gap_seconds", "max_requests"):
        assert f"{k}: {json.dumps(cfg[k])}," in js
    if not shutil.which("node"):
        pytest.skip("node yok")
    harness = r"""
const units = {1: [{id: 2, birimAdi: "ANKARA VALİLİĞİ", anaKurumMu: true}, {id: 9, birimAdi: "DESTEK", anaKurumMu: false},
                   {id: 3, birimAdi: "İZMİR VALİLİĞİ", anaKurumMu: true, detsisNo: "44444444", logoByteArray: "x".repeat(5000)}],
               2: [{id: 5, birimAdi: "ÇANKAYA KAYMAKAMLIĞI", anaKurumMu: true}, {id: 3, birimAdi: "İZMİR VALİLİĞİ", anaKurumMu: true}],
               5: [{id: 6, birimAdi: "DÖRDÜNCÜ", anaKurumMu: true}], 6: [{id: 7, birimAdi: "BEŞİNCİ", anaKurumMu: true}]};
const nos = {1: 11111111, 2: 22222222, 5: 55555555, 6: 66666666};
globalThis.calls = [];
globalThis.fetch = async (url) => {
  const u = new URL(url); calls.push(u.pathname + u.search);
  if (u.searchParams.get("pageSize") === null && /\/topmenu\//.test(u.pathname))
    return {ok: true, status: 200, json: async () => ({data: [{id: 1, birimAdi: "İÇİŞLERİ BAKANLIĞI", ingilizceAdi: "Ministry of Interior"}]})};
  if (u.pathname.endsWith("/unauthorizedaccessdata/birimler")) {
    const no = nos[u.searchParams.get("birimId")];
    return {ok: true, status: 200, json: async () => ({data: no ? [{detsisNo: no, statuAdi: "Merkez", kurumHiyerarsisi: "İçişleri"}] : []})};
  }
  const id = u.pathname.split("/").pop(), size = +u.searchParams.get("pageSize"), page = +u.searchParams.get("page");
  const all = units[id] || [];
  return {ok: true, status: 200, json: async () => ({data: all.slice((page - 1) * size, page * size), totalCount: all.length})};
};
globalThis.window = globalThis;
globalThis.Blob = class { constructor(p) { this.t = p.join(""); } };
URL.createObjectURL = (b) => b.t;
globalThis.document = {body: {appendChild() {}}, createElement: () => ({click() { process.stdout.write(this.href); }, remove() {}})};
console.log = () => {};
"""
    page_size = cfg["page_size"]
    script = tmp_path / "run.js"
    script.write_text(harness + js.replace(f"gap_seconds: {cfg['gap_seconds']}", "gap_seconds: 0")
                      .replace(f"page_size: {page_size},", "page_size: 2,"), encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, check=True).stdout
    doc = json.loads(out)
    assert doc["kaynak"] == "detsis" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc["tarih"])
    assert all("logoByteArray" not in json.dumps(v) for v in doc["ham"].values())   # buyuk alan yazilmaz
    f = tmp_path / "detsis_ham.json"
    f.write_text(out, encoding="utf-8")
    replay = detsis.Replay(str(f))
    recs = {r["code"]: r for r in detsis.crawl(cfg | {"page_size": 2}, replay, day=replay.day)}
    assert replay.missing == 0                         # betik ve uretici ayni istekleri yapar
    assert set(recs) == {"11111111", "22222222", "44444444", "55555555", "66666666"}   # 5. duzey ve ana olmayan yok
    assert recs["11111111"]["label_en"] == "Ministry of Interior" and recs["11111111"]["status"] == "Merkez"
    assert recs["44444444"]["parent"] == "detsis_11111111" and recs["44444444"]["level"] == 2   # ilk (en ust) yeri
    assert recs["66666666"]["level"] == 4 and recs["66666666"]["parent"] == "detsis_55555555"
