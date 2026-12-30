"""Tur katalogu: tohum, veritabani satirlarindan kurma, ust kategoriler, modelin kurdugu tur (veritabani gerekmez)."""
import json

import pytest

from app import actions, catalog
from app.agent.booking import catalog as booking_catalog
from app.agent.booking import defaults, guess_type
from app.agent.journeys import ROUTES, journey_for, kind_label
from app.agent.typebuild import TypeOut, attrs_from
from app.places.trades import by_key, trade_for


@pytest.fixture(autouse=True)
def _reset():
    yield
    catalog.set_current(None)


def _seed_rows():
    data = json.loads(catalog.SEED_PATH.read_text(encoding="utf-8"))
    return catalog._seed_rows(data)


def test_seed_is_complete():
    c = catalog.load_seed()
    assert {k for k in ROUTES if not actions.is_steps(k)} <= set(c.journeys)      # adimli isin metni turden degil, isin kendisinden gelir
    assert "painting" in c.all_categories and c.cat_labels["plumbing"] == "tesisatçı"
    assert all(p in c.types for t in c.types.values() for p in t.parents)          # ust kategoriler var
    assert [t.key for t in c.business][:2] == ["kuafor", "berber"]
    assert all(t.offerings for t in c.business)


def test_parents_and_local_trade():
    assert catalog.path("berber") == ["berber", "kuafor", "kisisel_bakim"]
    assert catalog.local_trade("berber").key == "kuafor"                # Overture kategorisi ustte
    assert catalog.local_trade("kisisel_bakim") is None
    assert by_key("kuafor").local_label == "kuaför / berber" and by_key("kuafor").label == "Kuaför"


def test_db_catalog_adds_new_types_without_code():
    rows = _seed_rows()
    rows["type"].append(("akvaryum", {"label": "Akvaryum bakımı", "parents": ["evcil_hayvan"], "words": ["akvaryum"],
                                      "overture": {"cats": ["pet_store"]}, "tier": "shared"}))
    rows["type"].append(("yoga", {"label": "Yoga stüdyosu", "parents": ["spor_yasam"], "business_words": ["yoga", "yoga studyo"],
                                  "offerings": [{"name": "Grup dersi", "minutes": 60}], "capabilities": ["booking"],
                                  "business_order": -1, "tier": "shared"}))
    catalog.set_current(catalog.build(rows, "db"))
    assert trade_for("Akvaryumum için bakım lazım", "get_service").key == "akvaryum"
    assert guess_type("Yoga stüdyom için randevu vereceğim") == "yoga"
    # formda sabit tur listesi yok: yalniz sayfanin adina uyanlar ve Diger
    assert [t["key"] for t in booking_catalog()] == ["diger"]
    keys = [t["key"] for t in booking_catalog(None, "Selin Yoga Stüdyo")]
    assert keys[0] == "yoga" and keys[-1] == "diger" and "kuafor" not in keys
    assert defaults("Yoga dersleri için randevu", None, "yoga")["services"] == [{"name": "Grup dersi", "minutes": 60, "unit": "ders"}]


def test_emerging_type_is_usable_for_its_owner():
    t = catalog.remember(catalog.make_type("tekne_turu", {"label": "Tekne turu", "parents": ["etkinlik"],
                                                           "offerings": [{"name": "Gün batımı turu", "minutes": 120}],
                                                           "capabilities": ["booking"], "tier": "emerging"}))
    assert catalog.get("tekne_turu") is t
    assert "tekne_turu" not in [x.key for x in catalog.current().business]   # ortak listede degil
    assert booking_catalog("tekne_turu")[0]["key"] == "tekne_turu"  # ama kendi formunda var


def test_bad_rows_are_skipped_and_journeys_fall_back():
    rows = _seed_rows()
    rows["type"].append(("Bozuk Anahtar", {"label": "bozuk"}))
    rows["type"].append(("bos", {}))
    rows["journey"] = [("rent", {"label": "Kiralama"})]          # eksik metin
    catalog.set_current(catalog.build(rows, "db", fallback=catalog.load_seed()))
    assert by_key("bos") is None
    assert journey_for("rent").confirm_label.startswith("Bu bilgilerle kiralama")
    assert kind_label("sell_asset") == "Satış" and kind_label("offer_booking") == "Sayfa"
    assert kind_label("yok") == "Genel"


def test_guess_type_and_defaults():
    assert guess_type("Berber salonum için randevu") == "berber"
    assert guess_type("Kuaför salonum") == "kuafor"
    assert guess_type("Pastanem için sipariş") == "diger"
    assert defaults("saç kesimi için randevu vereceğim", None)["services"] == [{"name": "Saç kesimi", "minutes": 30}]


def test_model_type_is_checked_by_core():
    out = TypeOut.model_validate({
        "label": "Akvaryum bakımı", "parent": "evcil_hayvan", "words": ["akvaryum", "balık tankı"],
        "overture": ["pet_groomer", "uydurma_kategori"], "offerings": [{"name": "Cam temizliği", "minutes": 50}]})
    a = attrs_from(out, hint="akvaryum", business=True)
    assert a["parents"] == ["evcil_hayvan"]
    assert a["overture"] == {"cats": ["pet_groomer"]}                  # olmayan kategori atildi
    assert a["offerings"] == [{"name": "Cam temizliği", "minutes": 45}]  # sure listedeki degere yuvarlandi
    assert "akvaryum bakimi" in a["words"] and a["capabilities"] == ["booking"]
    out2 = TypeOut.model_validate({"label": "Tekne", "parent": "uydurma", "offerings": [{"name": "Tur", "minutes": 60}]})
    a2 = attrs_from(out2, hint=None, business=False)
    assert "parents" not in a2 and "offerings" not in a2
    assert attrs_from(TypeOut.model_validate({"label": "Diyaliz", "sensitive": True}), hint=None, business=False) is None


@pytest.mark.parametrize(("text", "key"), [
    ("Akvaryum bakımı", "akvaryum_bakimi"), ("Çatı / oluk", "cati_oluk"), ("1", ""), ("", "")])
def test_slug(text, key):
    assert catalog.slug(text) == key


def test_a_shared_word_does_not_pull_a_job_into_a_learned_type():
    """Modelin tanimladigi turde her turde gecen soz ("tamir", "kırık") turu soylemez; turun adini ayirt eden soz soyler."""
    from app import catalog
    t = catalog.make_type("deneme_telefon_tamiri", {"label": "Telefon tamiri", "words": ["telefon tamiri", "telefon", "tamir", "kirik", "ekran degisimi"],
                                                    "origin": {"by": "model"}})
    assert [w for w in t.words if catalog.names_type(t, w)] == ["telefon tamiri", "telefon"]
    k = catalog.make_type("deneme_kilitci", {"label": "Çilingir", "words": ["cilingir", "kapi acma", "anahtar"], "origin": {"by": "model"}})
    assert [w for w in k.words if catalog.names_type(k, w)] == ["cilingir", "kapi acma"]
    elle = catalog.make_type("deneme_elle", {"label": "Telefon tamiri", "words": ["tamir"]})
    assert catalog.names_type(elle, "tamir")          # insan denetiminden gecen turun sozcukleri oldugu gibi


def test_a_head_word_shared_by_many_types_names_none_of_them():
    """"Usta" pek cok turun adinda gecer: bisiklet ustasi arayan tadilatciya baglanmaz. Kendi sozcugunu soyleyen baglanir."""
    from app import catalog
    from app.places.trades import trade_for
    heads = catalog._shared_heads()
    ortak = [(t, w) for t in catalog.current().trades for w in t.words for h in heads if h.startswith(w) and len(t.label.split()) > 1]
    assert ortak
    for t, w in ortak:
        assert trade_for(f"bisikletim için {w} arıyorum") is None
        assert trade_for(f"{t.label} arıyorum") is t
