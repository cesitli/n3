"""Veri tohumlari (049): paket dosyalari ve ureticiler, veritabani olmadan.

Paketler db/seed/sources/*.json: kaynak kaydi (Anayasa 14.1) eksiksiz, anahtarlar tekil, secenek anahtari
uygulamanin katlama kuralina uyar (kullanicinin sectigi "Fiat" ile tohumdaki ayni kayit olsun), fiyat yok.
"""
import json
import re

from app.agent.options import key
from app.seeds import SOURCES, label, option, title
from app.seeds import tsb
from app.seeds import wikidata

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
        for r in recs:
            assert r["kind"] in ("actor_type", "option")
            assert not any(re.search(r"fiyat|price|deger_try|kasko", k) for k in r), r
            if r["kind"] == "option":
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
