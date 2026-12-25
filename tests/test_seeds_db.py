"""Veri tohumlari (049), gercek PostgreSQL 18 uzerinde (bkz. test_flow_db.py).

Ortak yukleyici: kaynak kaydi olmadan paket yuklenmez; resmi liste acik, digeri onerilen gelir; tohum ana aktor
turu acamaz, katalogda olmayan ture deger yazamaz, baska kaynagin kaydina dokunamaz; listeden dusen arsivlenir
ve geri gelince acilir; kapatilan kaynak yeniden yuklenmez. Tohum degerleri kartin secenekleriyle birlesir.
"""
import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.test_auth_db import _account
from tests.test_flow_db import client as _client  # noqa: F401  (fikstur)
from tests.test_orgs_db import _person
from tests.test_phone_db import ADMIN
from tests.test_phone_db import client  # noqa: F401,F811
from tests.test_phone_db import pytestmark  # noqa: F401

SRC = {"key": "deneme_kaynak", "label": "Deneme", "publisher": "Test", "version": "1", "license": "CC0",
       "use": "test", "retention": "test", "official": False}


def _opt(t, f, k, label, under=None, rank=None):
    r = {"kind": "option", "key": ".".join((t, f, under[1] if under else "", k)), "type": t, "field": f,
         "field_label": f.title(), "k": k, "label": label}
    if under:
        r |= {"under_field": under[0], "under_k": under[1]}
    if rank:
        r["rank"] = rank
    return r


def _doc(records, **src):
    return {"source": SRC | src, "records": records}


@pytest.fixture
def db():
    """Yonetici baglantisi; her test sonunda geri alinir (sozluk kirlenmez)."""
    with psycopg.connect(ADMIN) as c:
        if not c.execute("SELECT to_regprocedure('core.seed_apply(jsonb)')").fetchone()[0]:
            pytest.skip("049_seeds.sql yuklu degil")
        c.execute("SET ROLE n3_admin")
        yield c
        c.rollback()


def _apply(c, doc):
    return c.execute("SELECT source, added, updated, archived, skipped FROM core.seed_apply(%s)", (Jsonb(doc),)).fetchone()


def _err(c, doc) -> str:
    c.execute("SAVEPOINT s")
    try:
        _apply(c, doc)
    except psycopg.Error as e:
        c.execute("ROLLBACK TO SAVEPOINT s")
        return str(e)
    raise AssertionError("hata bekleniyordu")


def _st(c, kind, name):
    return c.execute("SELECT status, visibility, source FROM core.nodes WHERE owner_id IS NULL AND kind = %s AND name = %s",
                     (kind, name)).fetchone()


def test_loader_rules(db):
    c = db
    brand = _opt("otomobil", "marka", "deneme", "Deneme Marka", rank=1)
    model = _opt("otomobil", "model", "dmodel", "D Model", under=("marka", "deneme"))
    sub = {"kind": "actor_type", "key": "koop_deneme", "label": "Deneme kooperatifi", "parents": ["kooperatif"]}
    assert _apply(c, _doc([brand, model, sub])) == ("deneme_kaynak", 3, 0, 0, False)
    # Resmi degil: onerilen + ozel (uygulama gormez); kaynak 14.1 kaydiyla
    assert _st(c, "option", "otomobil.marka..deneme") == ("proposed", "private", "deneme_kaynak")
    ds = c.execute("SELECT status, attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'"
                   " AND name = 'deneme_kaynak'").fetchone()
    assert ds[0] == "active" and ds[1]["license"] == "CC0" and ds[1]["records"] == 3
    # Alt tur ustunden kurum olmayi alir
    org = c.execute("SELECT attributes ->> 'org' FROM core.nodes WHERE owner_id IS NULL AND kind = 'actor_type'"
                    " AND name = 'koop_deneme'").fetchone()[0]
    assert org == "true"

    # Tekrar: degisiklik yok; model listeden duserse arsiv, geri gelince yeniden onerilen
    assert _apply(c, _doc([brand, model, sub])) == ("deneme_kaynak", 0, 0, 0, False)
    assert _apply(c, _doc([brand, sub], version="2")) == ("deneme_kaynak", 0, 2, 1, False)
    assert _st(c, "option", "otomobil.model.deneme.dmodel")[0] == "archived"
    assert _apply(c, _doc([brand, model, sub], version="3"))[1:4] == (0, 3, 0)
    assert _st(c, "option", "otomobil.model.deneme.dmodel")[0] == "proposed"

    # Kurallar: bozuk paket hicbir sey yazmaz
    assert "license" in _err(c, {"source": {k: v for k, v in SRC.items() if k != "license"}, "records": [brand]})
    top = {"kind": "actor_type", "key": "yeni_ana", "label": "Yeni ana tur", "parents": []}
    assert "ust tur" in _err(c, _doc([top]))
    assert "ust aktor turu" in _err(c, _doc([sub | {"key": "koop_x", "parents": ["yok_boyle"]}]))
    assert "katalogda olmayan" in _err(c, _doc([_opt("yok_tur", "marka", "a", "A")]))
    assert "ust degeri" in _err(c, _doc([_opt("otomobil", "model", "m", "M", under=("marka", "yokmarka"))]))
    assert "anahtari" in _err(c, _doc([brand | {"key": "otomobil.marka..baska"}]))
    assert "turunde kayit yazilamaz" in _err(c, _doc([{"kind": "type", "key": "x", "label": "X"}]))
    # Baska kaynagin (ya da cekirdek tohumun) kaydina dokunulmaz
    assert "baska bir kayitta" in _err(c, _doc([{"kind": "actor_type", "key": "dernek", "label": "Dernek",
                                                 "parents": ["yari_kurum"]}]))
    assert "baska bir kayitta" in _err(c, _doc([brand], key="baska_kaynak"))

    # Resmi kaynak acik yuklenir; ust turu onay isteyen alt tur de onay ister
    off = _doc([{"kind": "actor_type", "key": "belediye_deneme", "label": "Deneme belediyesi", "parents": ["belediye"]}],
               key="resmi_deneme", official=True)
    assert _apply(c, off)[1] == 1
    row = c.execute("SELECT status, visibility, attributes ->> 'approval' FROM core.nodes WHERE owner_id IS NULL"
                    " AND kind = 'actor_type' AND name = 'belediye_deneme'").fetchone()
    assert row == ("active", "public", "true")

    # Kapatilan kaynak yeniden yuklenmez
    c.execute("UPDATE core.nodes SET status = 'archived' WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'resmi_deneme'")
    assert _apply(c, off)[4] is True


def test_seed_values_join_card_options(db):
    c = db
    brand = _opt("cep_telefonu", "marka", "denemefon", "Denemefon", rank=1)
    brand2 = _opt("cep_telefonu", "marka", "ikincifon", "İkincifon", rank=2)
    model = _opt("cep_telefonu", "model", "x1", "X1", under=("marka", "denemefon"))
    _apply(c, _doc([brand, brand2, model], official=True, key="deneme_fon"))
    rows = c.execute("SELECT field, k, label, under_k, n FROM core.type_options('cep_telefonu')").fetchall()
    assert ("marka", "denemefon", "Denemefon", "", 0) in rows and ("model", "x1", "X1", "denemefon", 0) in rows
    marka = [r[1] for r in rows if r[0] == "marka"]
    assert marka.index("denemefon") < marka.index("ikincifon")          # kaynak sirasi
    # Gercek secim sayaci: iki kisi "İkincifon" secince one gecer, tohum etiketi korunur
    tid = c.execute("SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = 'cep_telefonu'").fetchone()[0]
    people = [r[0] for r in c.execute("SELECT id FROM core.nodes WHERE kind = 'person' LIMIT 2").fetchall()]
    if len(people) == 2:
        for p in people:
            c.execute("INSERT INTO core.type_values (type_id, field, k, owner_id, field_label, label)"
                      " VALUES (%s, 'marka', 'ikincifon', %s, 'Marka', 'ikincifon')", (tid, p))
        rows = c.execute("SELECT field, k, label, n FROM core.type_options('cep_telefonu')").fetchall()
        top = [r for r in rows if r[0] == "marka"][0]
        assert top[1:] == ("ikincifon", "İkincifon", 2)


async def test_org_subtype_and_admin_review(client):
    cl = client
    with psycopg.connect(ADMIN, autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('core.seed_apply(jsonb)')").fetchone()[0]:
            pytest.skip("049_seeds.sql yuklu degil")
        have_tsb = c.execute("SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND source = 'tsb_otomobil'").fetchone()[0]
    await _account(cl)
    me = await _person(cl)
    # Kurum kur: kooperatifin turleri ucuncu duzeyde
    x = (await cl.get("/v1/orgs")).json()
    koop = next(k for t in x["types"] for k in t["kinds"] if k["key"] == "kooperatif")
    kinds = {k["key"]: k for k in koop["kinds"]}
    assert "koop_konut_yapi" in kinds and kinds["koop_konut_yapi"]["authority"].startswith("Çevre")
    r = await cl.post("/v1/orgs", json={"type": "koop_konut_yapi", "name": "Deneme Konut Kooperatifi"})
    assert r.status_code == 200, r.text
    assert r.json()["org"]["type_label"] == "Konut yapı kooperatifi"

    # Katalog yoneticisi: kaynak listesi, onerilenleri ac / kaynagi kapat (denetim izi)
    assert (await cl.post("/v1/admin/seeds/tsb_otomobil", json={"action": "activate"})).status_code == 403
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("SELECT core.admin_grant(%s, '{catalog}')", (me,))
        prev = c.execute("SELECT id, status, visibility, attributes FROM core.nodes WHERE owner_id IS NULL"
                         " AND (source = 'tsb_otomobil' OR (kind = 'data_source' AND name = 'tsb_otomobil'))").fetchall()
    try:
        v = (await cl.get("/v1/admin")).json()
        seeds = {s["key"]: s for s in v["seeds"]}
        assert seeds["koop_turleri"]["official"] is True and seeds["koop_turleri"]["active"] == 35
        if have_tsb:
            assert seeds["tsb_otomobil"]["proposed"] == have_tsb
            r = await cl.post("/v1/admin/seeds/tsb_otomobil", json={"action": "activate", "reason": "kontrol edildi"})
            assert r.status_code == 200 and r.json()["records"] == have_tsb
            with psycopg.connect(ADMIN, autocommit=True) as c:
                marka = [row[0] for row in c.execute("SELECT label FROM core.type_options('otomobil') WHERE field = 'marka'")]
            assert "Fiat" in marka and "Renault" in marka
            assert (await cl.post("/v1/admin/seeds/tsb_otomobil", json={"action": "archive"})).status_code == 200
            v = (await cl.get("/v1/admin")).json()
            s = next(s for s in v["seeds"] if s["key"] == "tsb_otomobil")
            assert s["status"] == "archived" and s["active"] == 0
        assert (await cl.post("/v1/admin/seeds/yok_boyle", json={"action": "activate"})).status_code == 404
        assert (await cl.post("/v1/admin/seeds/koop_turleri", json={"action": "sil"})).status_code == 422
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as c:
            for nid, st, vis, attrs in prev:
                c.execute("UPDATE core.nodes SET status = %s, visibility = %s, attributes = %s WHERE id = %s",
                          (st, vis, Jsonb(attrs), nid))


def _pc(code, level, label, parent=None, **kw):
    r = {"kind": "product_class", "key": f"tst_{code}", "scheme": "tst", "code": str(code), "level": level,
         "label": label} | kw
    if parent:
        r["parent"] = f"tst_{parent}"
    return r


def test_qualification_and_product_class_records(db):
    c = db
    q = {"kind": "qualification", "key": "tst_99uy0001_4", "scheme": "tst", "code": "99UY0001-4", "label": "Deneme ustası",
         "level": 4, "sector": "Deneme", "mandatory": "5544 ek-1", "hazardous": True}
    tree = [_pc(10, 1, "Aletler"), _pc(11, 2, "Aletler", 10), _pc(12, 3, "Matkaplar", 11),
            _pc(13, 4, "Matkap uçları", 12, label_en="Drill Bits"), _pc(14, 4, "Pişirme kapları", 11)]
    assert _apply(c, _doc([q, *tree], official=True))[1] == 6
    assert _st(c, "qualification", "tst_99uy0001_4")[:2] == ("active", "public")
    # Yol: ayni adli art arda duzeyler bir kez
    assert c.execute("SELECT core.product_class_path('tst_13')").fetchone()[0] == "Aletler › Matkaplar › Matkap uçları"
    # Oneri: yalniz en alt iki duzey; ad kok benzerligiyle
    got = c.execute("SELECT key, path FROM core.product_class_suggest('matkap', 5) WHERE key LIKE 'tst_%'").fetchall()
    assert [g[0] for g in got] == ["tst_12", "tst_13"] or [g[0] for g in got] == ["tst_13", "tst_12"]
    assert c.execute("SELECT count(*) FROM core.product_class_suggest('aletler', 20) WHERE key IN ('tst_10', 'tst_11')"
                     ).fetchone()[0] == 0
    assert [r[0] for r in c.execute("SELECT key FROM core.qualification_suggest('Deneme ustası', 3)")][0] == "tst_99uy0001_4"

    # Kurallar
    assert "anahtari" in _err(c, _doc([q | {"key": "tst_baska"}], key="k2"))
    assert "seviye" in _err(c, _doc([q | {"level": 9}], key="k2"))
    assert "ust sinifi olmayan" in _err(c, _doc([_pc(20, 4, "Yetim", 99)], key="k2"))
    assert "parent" in _err(c, _doc([_pc(21, 1, "Ust", 10)], key="k2"))           # en ust duzeyde parent olmaz
    assert "parent" in _err(c, _doc([_pc(22, 3, "Ustsuz")], key="k2"))
    # Ust sinif sozlukte varsa baska paket de baglanabilir
    assert _apply(c, _doc([_pc(23, 4, "Darbeli matkaplar", 12)], key="k3"))[1] == 1

    # Daha derin ikinci bir siniflama, birincinin alt duzeylerini oneriden dusurmez (derinlik siniflama basina)
    deep = [{"kind": "product_class", "key": f"dpc_{i}", "scheme": "dpc", "code": str(i), "level": i,
             "label": f"Derin {i}", **({"parent": f"dpc_{i - 1}"} if i > 1 else {})} for i in range(1, 7)]
    assert _apply(c, _doc(deep, key="k4", official=True))[1] == 6
    assert "tst_13" in {r[0] for r in c.execute("SELECT key FROM core.product_class_suggest('matkap', 10)")}



def test_public_body_records_and_lookup(db):
    c = db
    top = {"kind": "public_body", "key": "detsis_90000001", "scheme": "detsis", "code": "90000001", "level": 1,
           "label": "Deneme Bakanlığı", "status": "Merkez"}
    sub = {"kind": "public_body", "key": "detsis_90000002", "scheme": "detsis", "code": "90000002", "level": 2,
           "label": "Deneme Valiliği", "parent": "detsis_90000001", "hierarchy": "Deneme Bakanlığı > Deneme Valiliği"}
    assert _apply(c, _doc([top, sub], key="k5", official=True))[1] == 2
    m = c.execute("SELECT core.public_body_lookup('9000-0002')").fetchone()[0]
    assert m["label"] == "Deneme Valiliği" and m["path"] == "Deneme Bakanlığı › Deneme Valiliği"
    assert c.execute("SELECT core.public_body_lookup('12')").fetchone()[0] is None
    assert "kamu birimi" in _err(c, _doc([top | {"code": "abc", "key": "detsis_abc"}], key="k6"))
    assert "anahtari" in _err(c, _doc([top | {"key": "detsis_1"}], key="k6"))


def test_classification_records_lookup_and_search(db):
    """Resmi siniflama dugumu (049 classification, TUIK): agac denetimi, koddan ad ve yol, sinflamada adla arama."""
    c = db

    def cl(code, level, label, parent=None, **kw):
        r = {"kind": "classification", "key": "dnm_" + code.lower().replace(".", "_").replace("-", "_"), "scheme": "dnm",
             "code": code, "level": level, "label": label, **kw}
        return r | ({"parent": "dnm_" + parent.lower().replace(".", "_")} if parent else {})

    recs = [cl("F", 1, "İnşaat", label_en="Construction"), cl("43", 2, "Özel inşaat faaliyetleri", "F"),
            cl("43.34", 3, "Boya ve cam işleri", "43"), cl("43.34.01", 4, "Bina boyama ve badana işleri", "43.34"),
            cl("43.34.01-2", 4, "Bina boyama (eski kayıt)", "43.34")]
    assert _apply(c, _doc(recs, key="k9", official=True))[1] == 5
    assert _st(c, "classification", "dnm_43_34") == ("active", "public", "k9")
    m = c.execute("SELECT core.classification_lookup('DNM', ' 43.34.01 ')").fetchone()[0]
    assert m["label"] == "Bina boyama ve badana işleri" and m["level"] == 4
    assert m["path"] == "İnşaat › Özel inşaat faaliyetleri › Boya ve cam işleri › Bina boyama ve badana işleri"
    assert c.execute("SELECT core.classification_lookup('dnm', '99')").fetchone()[0] is None
    found = c.execute("SELECT key, score FROM core.classification_search('dnm', 'boya badana', 5)").fetchall()
    assert found[0][0] == "dnm_43_34_01" and found[0][1] > 0.5
    assert c.execute("SELECT count(*) FROM core.classification_search('baska', 'boya', 5)").fetchone()[0] == 0

    # Ust dugum pakette ya da sozlukte olmali; anahtar kuraldan; ust duzeyde parent olmaz
    assert "ust sinifi olmayan" in _err(c, _doc([cl("43.39", 3, "Yetim", "43.3")], key="k10"))
    assert _apply(c, _doc([cl("43.39", 3, "Diğer bitirme işleri", "43")], key="k10"))[1] == 1   # ustu sozlukte
    assert "siniflama anahtari" in _err(c, _doc([cl("F2", 1, "X") | {"key": "dnm_x"}], key="k11"))
    assert "siniflama dugumu" in _err(c, _doc([cl("F3", 1, "X", "F")], key="k11"))
    assert "siniflama dugumu" in _err(c, _doc([cl("F4", 9, "X", "F")], key="k11"))
    # Listeden dusen arsivlenir, yol aramasi ve adla arama onu gostermez
    assert _apply(c, _doc(recs[:4], key="k9", official=True))[3] == 1
    assert c.execute("SELECT core.classification_lookup('dnm', '43.34.01-2')").fetchone()[0] is None
