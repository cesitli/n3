"""Koddaki sektor listeleri sozlukte (051, app/lexicon.py): arama motoru tipi turun kaydinda, hassas konu
sozcukleri ve yerel kartlar ile model yokken is tahmini veri dosyalarinda. Yeni sektor kod degistirmeden calisir.
"""
import json
from pathlib import Path

import psycopg
import pytest

from tests.test_flow_db import ADMIN

ROOT = Path(__file__).resolve().parent.parent


def test_schema_type_from_catalog():
    from app import seo

    assert not hasattr(seo, "SCHEMA_TYPES")   # tablo kodda degil
    assert seo.schema_type({"type": "berber"}) == "HairSalon"
    assert seo.schema_type({"type": "cam"}) == "HomeAndConstructionBusiness"   # kendisinde yok, ustunden
    assert seo.schema_type({"type_path": ["boya", "ev_hizmetleri"]}) == "HousePainter"
    assert seo.schema_type({"trade": "nakliyat"}) == "MovingCompany"
    assert seo.schema_type({"type": "yok_boyle_tur"}) == seo.schema_type({}) == "LocalBusiness"


def test_schema_type_new_sector_without_code():
    from app import catalog, seo

    base = catalog.load_seed()
    rows = {"type": [(t.key, {"label": t.label, "parents": list(t.parents), "schema_org": t.schema_org})
                     for t in base.types.values()]}
    rows["type"] += [("akvaryum", {"label": "Akvaryum", "schema_org": "PetStore", "words": ["akvaryum"]}),
                     ("akvaryum_bakim", {"label": "Akvaryum bakımı", "parents": ["akvaryum"]}),
                     ("bozuk", {"label": "Bozuk", "schema_org": "<script>"})]
    catalog.set_current(catalog.build(rows, "db", fallback=base))
    try:
        assert seo.schema_type({"type": "akvaryum_bakim"}) == "PetStore"
        assert catalog.get("bozuk").schema_org is None and seo.schema_type({"type": "bozuk"}) == "LocalBusiness"
    finally:
        catalog.set_current(None)


def test_sensitive_and_roles_from_data():
    from app.agent.split import rule_role, sensitive_category

    assert sensitive_category("dişçiye gitmem lazım") == "health"
    assert sensitive_category("Muhtar ile görüşmem lazım") == "council"
    assert sensitive_category("dernek toplantısı") == "association"
    assert sensitive_category("evimi boyatacağım") is None
    # Is alanlari hassas degil; Turkce harf: dış (disari) diş degildir
    for t in ("evde hamam böceği var ilaçlama", "bahçeyi ilaçlattım", "dış cephe mantolama", "DIŞ KAPI boyanacak",
              "dişli kutusu arızalı"):
        assert sensitive_category(t) is None, t
    for t in ("babamın ilaçlarını getirecek biri", "İLAÇ lazım", "DİŞLERİM ağrıyor", "Dişçi arıyorum"):
        assert sensitive_category(t) == "health", t
    assert rule_role("x", "council") == "Meclis üyeliği" and rule_role("x", "association") == "Dernek yönetimi"
    assert rule_role("kargo ve teslimat işleri") == "İşletme"


def test_local_cards_file_is_checked():
    from app import lexicon

    bad = json.loads((ROOT / "db/seed/local_cards.json").read_text(encoding="utf-8"))
    bad["sensitive"] = []
    p = ROOT / "db/seed/_test_bad_local.json"
    p.write_text(json.dumps(bad), encoding="utf-8")
    try:
        with pytest.raises(ValueError):   # bos hassas liste sessizce kabul edilmez
            lexicon.load_local(p.name)
    finally:
        p.unlink()


def test_guess_uses_catalog_words():
    from app import catalog
    from app.cards.validate import guess_category

    assert guess_category("ev temizliği lazım") == "get_service"   # "temizlik" kodda degil, katalogda
    assert guess_category("Klimam soğutmuyor") == "get_service"
    assert guess_category("akvaryumcu lazım") is None
    base = catalog.load_seed()
    rows = {"type": [(t.key, {"label": t.label, "words": list(t.words)}) for t in base.types.values()]}
    rows["type"].append(("akvaryum", {"label": "Akvaryum", "words": ["akvaryum"]}))
    catalog.set_current(catalog.build(rows, "db", fallback=base))
    try:
        assert guess_category("akvaryumcu lazım") == "get_service"   # yeni tur, kod degismeden
    finally:
        catalog.set_current(None)


def _q(sql: str, *args):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


@pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")
def test_schema_org_in_db():
    rows = dict(_q("SELECT name, attributes ->> 'schema_org' FROM core.nodes "
                   "WHERE owner_id IS NULL AND kind = 'type' AND name IN ('kuafor', 'tesisat', 'cam')"))
    assert rows == {"kuafor": "HairSalon", "tesisat": "Plumber", "cam": None}
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        _q("SELECT core.catalog_check('type', %s::jsonb)", json.dumps({"label": "X", "schema_org": "<b>"}))
    _q("SELECT core.catalog_check('type', %s::jsonb)", json.dumps({"label": "X", "schema_org": "PetStore"}))
