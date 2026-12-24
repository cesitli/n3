"""Isletme rehberinin dosyasiz yuklenmesi (101): tek seferde gecis, yarida kalma, kuculme korumasi, surum denetimi."""
import json

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.places import etl, load
from tests.test_flow_db import ADMIN
from tests.test_places import _ov

pytestmark = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _rows(n, cats=("painting",), **kw):
    adres = [{"locality": "Çukurca", "region": "Hakkari", "postcode": "30900", "country": "TR"}]
    return [_ov(f"yukle-{i}", names={"primary": f"Deneme {i}"}, addresses=adres,
                taxonomy={"primary": cats[i % len(cats)], "alternates": None}, **kw) for i in range(n)]


@pytest.fixture
def rehber(monkeypatch):
    """`gelen` kaynagin yerine gecer; yukleyici dar rolle baglanir. Sonunda eklenen her sey geri alinir."""
    gelen: dict = {"rows": [], "patla": None}

    def read(source, release, run, min_conf, stats):
        for i, r in enumerate(gelen["rows"]):
            if i == gelen["patla"]:
                raise OSError("baglanti koptu")
            yield etl.transform(r, release=release, run=run, min_conf=min_conf, stats=stats)

    monkeypatch.setattr(etl, "read", read)
    url = make_conninfo(ADMIN, options="-c role=n3_places")
    with psycopg.connect(ADMIN, autocommit=True) as c:
        once = c.execute("SELECT name, attributes FROM core.nodes WHERE owner_id IS NULL AND kind IN ('type', 'data_source')").fetchall()

        class R:
            conn = c

            @staticmethod
            def yukle(rows, release, *, patla=None, **kw):
                gelen.update(rows=rows, patla=patla)
                return load.run(url, release=release, source="deneme", **kw)

            @staticmethod
            def etkin():
                return c.execute("SELECT count(*) FROM core.nodes WHERE source = 'overture' AND city = 'Hakkari' AND status = 'active'").fetchone()[0]

            @staticmethod
            def bekleyen():
                return c.execute("SELECT count(*) FROM core.places_stage").fetchone()[0]
        yield R
        c.execute("DELETE FROM core.nodes WHERE source = 'overture' AND city = 'Hakkari'")
        for ad, attrs in once:
            c.execute("UPDATE core.nodes SET attributes = %s WHERE owner_id IS NULL AND kind IN ('type', 'data_source') AND name = %s"
                      " AND attributes IS DISTINCT FROM %s", (json.dumps(attrs), ad, json.dumps(attrs)))
        c.execute("REFRESH MATERIALIZED VIEW core.place_areas")
        c.execute("REFRESH MATERIALIZED VIEW core.place_categories")
        from app.places import search
        search.reset_cache()


def test_new_release_replaces_the_directory_at_once(rehber):
    out = rehber.yukle(_rows(2500), "2099-01")
    assert out["eklenen"] == 2500 and rehber.etkin() == 2500 and rehber.bekleyen() == 0
    assert rehber.yukle(_rows(5), "2099-01") is None and rehber.etkin() == 2500      # ayni surum: is yok

    with pytest.raises(OSError):                                                     # kaynak yarida koptu
        rehber.yukle(_rows(2400), "2099-02", patla=2000)
    assert rehber.etkin() == 2500 and rehber.bekleyen() == 0

    with pytest.raises(psycopg.errors.RaiseException, match="hicbir sey degismedi"):  # eksik veri rehberi kucultmez
        rehber.yukle(_rows(500), "2099-02")
    assert rehber.etkin() == 2500 and rehber.bekleyen() == 0

    out = rehber.yukle(_rows(2400), "2099-02")                                       # sonraki gece yeniden denenir
    assert (out["guncellenen"], out["arsivlenen"]) == (2400, 100) and rehber.etkin() == 2400


def test_picks_made_from_a_short_list_are_asked_again(rehber):
    """Liste belirgin buyuyunce modelin secimi yenilenir; elle yazilmis esleme durur."""
    c = rehber.conn
    rehber.yukle(_rows(20), "2099-01")
    secim = {"overture": {"cats": ["painting"], "by": "model"}, "search_label": "deneme"}
    c.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE owner_id IS NULL AND kind = 'type' AND name = 'otomobil'", (json.dumps(secim),))
    elle = "SELECT attributes -> 'overture' FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = 'boya'"
    once = c.execute(elle).fetchone()[0]
    n = c.execute("SELECT count(*) FROM core.place_categories").fetchone()[0]
    rehber.yukle(_rows(200, cats=[f"deneme_kategori_{i}" for i in range(2 * n + 5)]), "2099-02")
    assert not c.execute("SELECT attributes ? 'overture' FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = 'otomobil'").fetchone()[0]
    assert once and c.execute(elle).fetchone()[0] == once


def test_does_not_start_without_room(rehber, monkeypatch):
    monkeypatch.setattr(load, "shortage", lambda *a, **k: "yer yok")
    with pytest.raises(RuntimeError, match="yer yok"):
        rehber.yukle(_rows(5), "2099-01", disk_path="/")
    assert rehber.etkin() == 0
    monkeypatch.undo()
    assert load.shortage("/", need_disk=1e9) and load.shortage("/", need_ram=1e9) and load.shortage("/", 0, 0) is None
