"""Yerel isletme rehberi: is turu, konum, ETL donusumu (veritabani gerekmez)."""
import collections
import json

import pytest

from app.places import etl
from app.places.search import _score, resolve_place
from app.places.tr import il_from, phone_e164, tr_title
from app.places.trades import by_key, trade_for

AREAS = [
    {"city": "Samsun", "district": "Terme", "n": 200}, {"city": "Samsun", "district": "İlkadım", "n": 1300},
    {"city": "Samsun", "district": "Kavak", "n": 30}, {"city": "Samsun", "district": "19 Mayıs", "n": 40},
    {"city": "İstanbul", "district": "Kadıköy", "n": 900}, {"city": "Mersin", "district": "Yenişehir", "n": 50},
    {"city": "Bursa", "district": "Yenişehir", "n": 45},
]


@pytest.mark.parametrize(("text", "route", "key"), [
    ("Evimi boyatmak istiyorum", "get_service", "boya"),
    ("Mutfak musluğum damlatıyor", "get_service", "tesisat"),
    ("Klimam soğutmuyor", "get_service", "isitma"),
    ("Kombim arızalı, usta lazım", "get_service", "isitma"),
    ("Çamaşır makinem su almıyor", "get_service", "beyaz_esya"),
    ("Kapıda kaldım, çilingir lazım", "get_service", "cilingir"),
    ("Terme'de 3+1 kiralık ev arıyorum", "rent", "emlak"),
    ("Arabamı satmak istiyorum", "sell_asset", None),
    ("merhaba", "get_service", None),
])
def test_trade_for(text, route, key):
    t = trade_for(text, route)
    assert (t.key if t else None) == key


@pytest.mark.parametrize(("text", "want"), [
    ("Terme'de evimi boyatmak istiyorum", ("Samsun", "Terme")),
    ("Termede evimi boyatmak", ("Samsun", "Terme")),
    ("Samsun 19 Mayıs boya", ("Samsun", "19 Mayıs")),
    ("Samsun'da evimi boyatmak", ("Samsun", None)),
    ("Kadıköy'de musluk", ("İstanbul", "Kadıköy")),
    ("Yenişehir'de boya", None),             # iki ilde var: soru sorulur
    ("karşı komşunun evi gibi boya", None),  # 'karşı' Kars degildir
    ("evimi boyatmak istiyorum", None),
])
def test_resolve_place(text, want):
    p = resolve_place(text, AREAS)
    assert ((p["city"], p["district"]) if p else None) == want


def test_tr_helpers():
    assert tr_title("İLKADIM") == "İlkadım" and tr_title("ılgaz") == "Ilgaz" and tr_title("19 mayıs") == "19 Mayıs"
    assert il_from("55600", None, None) == "Samsun"
    assert il_from("", "TR-34", None) == "İstanbul"
    assert il_from(None, None, "SAMSUN") == "Samsun"
    assert phone_e164("+90 (362) 233 55 27") == "+903622335527"
    assert phone_e164("0532 111 22 33") == "+905321112233"
    assert phone_e164("+49 30 1234567") is None


def test_score_filters_unrelated_and_auto_paint():
    boya = by_key("boya")
    row = {"cats": ["painting"], "name": "İkizler Boyacılık", "mobile": True, "phone": "+905", "conf": 0.5}
    assert _score(row, boya) > 4
    assert _score({**row, "name": "Öncel Oto Kaporta Boya", "cats": ["automotive_repair"]}, boya) is None
    near = {**row, "cats": ["building_or_construction_service"]}
    assert _score({**near, "name": "Hayal Yapı Dekorasyon"}, boya) is not None
    assert _score({**near, "name": "Mytaş"}, boya) is None   # genis kategori ama adda is yok


def _ov(i, **kw):
    r = {"id": f"ov-{i}", "names": {"primary": "Usta Boya Dekorasyon"},
         "taxonomy": {"primary": "painting", "alternates": None}, "confidence": 0.8, "phones": ["+905321112233"],
         "websites": None, "addresses": [{"freeform": "Cumhuriyet Cd. 1", "locality": "Terme", "postcode": "55600",
                                         "region": None, "country": "TR"}],
         "bbox": {"xmin": 36.97, "xmax": 36.97, "ymin": 41.2, "ymax": 41.2}, "operating_status": None,
         "sources": [{"dataset": "meta", "license": "CDLA-Permissive-2.0"}], "basic_category": "home_service"}
    r.update(kw)
    return r


def test_etl_transform_and_finalize():
    st = collections.Counter()
    t = lambda r: etl.transform(r, release="2026-12-16.0", run="x", min_conf=0.2, stats=st)
    rows = [t(_ov(i)) for i in range(3)]
    rows.append(t(_ov(9, addresses=[{"locality": "TERME", "postcode": None, "region": None, "country": "TR"}])))
    rows.append(t(_ov(10, addresses=[{"locality": "Terme, Samsun", "postcode": "", "region": None, "country": "TR"}])))
    # Hangi kategorinin alinacagi bir listede yazmaz: alinmayan dallar disinda hepsi
    assert t(_ov(4, taxonomy={"primary": "cafe", "hierarchy": ["food_and_drink", "cafe"]}))
    assert t(_ov(4, taxonomy={"primary": "cardiology", "hierarchy": ["health_care", "cardiology"]})) is None
    assert t(_ov(4, taxonomy={"primary": None})) is None and st["kategori_disi"] == 2
    assert t(_ov(5, confidence=0.1)) is None and st["dusuk_guven"] == 1
    assert t(_ov(6, names={"primary": "Boya\u202eUsta"})) is None and st["ad_gecersiz"] == 1
    assert t(_ov(7, addresses=[{"locality": "Sofia", "country": "BG"}])) is None
    assert t(_ov(8, operating_status="permanently_closed")) is None
    a = json.loads(rows[0]["attributes"])
    assert a["phone"] == "+905321112233" and a["phone_mobile"] and a["categories"] == ["painting"]
    assert a["licenses"] == ["CDLA-Permissive-2.0"] and a["release"] == "2026-12-16.0"
    out = etl.finalize(rows, {"Samsun"}, st, min_district=3, min_votes=3)
    assert len(out) == 5
    assert {r["city"] for r in out} == {"Samsun"}                 # 'TERME' -> il ilceden bulundu
    assert {r["district"] for r in out} == {"Terme"}               # 'TERME', 'Terme, Samsun' birlesti
    assert etl.finalize(rows, {"Ordu"}, collections.Counter()) == []
    # resmi ilce tek isletmeyle de kalir, resmi olmayan ad (semt, yazim hatasi) ancak yeterince gecerse
    az = [t(_ov(20)), t(_ov(21, addresses=[{"locality": "Uydurmakent", "postcode": "55600", "region": None, "country": "TR"}]))]
    assert [r["district"] for r in etl.finalize(az, None, st, min_district=3)] == ["Terme", ""]


def test_etl_stops_before_download_when_file_is_not_writable(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(etl, "latest_release", lambda *a: pytest.fail("indirme basladi"), raising=False)
    with pytest.raises(SystemExit) as e:
        etl.main(["--seed-catalog", "--csv", str(tmp_path / "yok" / "isletmeler.csv")])
    assert e.value.code and "yazilamiyor" in capsys.readouterr().err


def test_etl_reads_raw_rows_from_disk(tmp_path):
    """Milyonlarca satir bellekte tutulmaz: diskten okununca sonuc aynidir."""
    import csv

    st = collections.Counter()
    rows = [etl.transform(_ov(i), release="r", run="x", min_conf=0.2, stats=st) for i in range(4)]
    rows.append(etl.transform(_ov(9, addresses=[{"locality": "TERME", "country": "TR"}]), release="r", run="x", min_conf=0.2, stats=st))
    with open(tmp_path / "ham.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=etl.CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)
    disk = list(etl.settle(etl.Spool(str(tmp_path / "ham.csv")), None, collections.Counter(), min_votes=3))
    assert disk == etl.finalize(rows, None, collections.Counter(), min_votes=3) and {r["city"] for r in disk} == {"Samsun"}
