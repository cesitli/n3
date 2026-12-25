"""Ilan sahnesi (088): modelin cizimi denetlenir, cekirdek cizer; metin ya da betik girmez."""
import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from app import actions, catalog
from app.scenes import draw
from app.scenes.schema import MAX_PARTS, Cizim, Sahne
from app.scenes.worker import fits, subject
from app.screens.compose import listing_screen
from app.web import render_ssr

STILL = {"nesne": [{"t": "daire", "x": 90, "y": 196, "r": 42, "dolu": False, "renk": "koyu"},
                   {"t": "kutu", "x": 60, "y": 100, "w": 80, "h": 40, "r": 6, "a": 10, "renk": "koyu"},
                   {"t": "sekil", "n": [[20, 20], [60, 30], [40, 70]], "yumusak": True, "renk": "acik"}],
         "on": [{"t": "cizgi", "n": [[0, 240], [320, 240]], "k": 4}],
         "adam": {"bas": [166, 60], "omuz": [148, 88], "kalca": [124, 126], "eller": [[218, 114], [214, 116]],
                  "ayaklar": [[156, 212], [128, 188]]}}
MOVE = {"ek": [{"t": "cizgi", "n": [[90, 154], [90, 238]], "k": 3, "renk": "koyu", "yer": "nesne"},
               {"t": "daire", "x": 200, "y": 40, "r": 4, "yer": "on"}],
        "gruplar": [{"parca": ["n0", "e0"], "tur": "don", "merkez": [90, 196], "aci": 1, "tekrar": 2},
                    {"parca": ["n1"], "tur": "salla", "merkez": [100, 120], "aci": 8, "tekrar": 2},
                    {"parca": ["n2"], "tur": "kay", "dx": 10, "dy": 0, "tekrar": 4},
                    {"parca": ["e1", "n1"], "tur": "cik", "dx": 5, "dy": -30, "tekrar": 1, "faz": .5}],
        "adam": {"grup": None, "govde": {"dx": 0, "dy": 2, "tekrar": 2}, "eller": [{"grup": 1}, {"grup": 9}],
                 "ayaklar": [{"grup": 0}, None]}}


def _scene(**still) -> Sahne:
    return Sahne.model_validate({"cizim": {**STILL, **still}, "hareket": MOVE})


def test_numbers_are_fitted_and_unknown_parts_refused():
    s = _scene(nesne=[{"t": "daire", "x": 9999, "y": -9999, "r": 1e9, "renk": "<script>", "onload": "x"}] * 60)
    p = s.cizim.nesne[0]
    assert len(s.cizim.nesne) == MAX_PARTS and (p.x, p.y, p.r, p.renk) == (330, -10, 130, "koyu")
    for bad in ([], [{"t": "metin", "x": 1, "y": 1}], [{"t": "daire", "x": "nan", "y": 1, "r": 2}], [{"t": "cizgi", "n": [[1, 1]]}]):
        with pytest.raises(ValidationError):
            Cizim.model_validate({**STILL, "nesne": bad})


def test_groups_and_limbs_stay_consistent():
    s = _scene()
    assert s.hareket.gruplar[3].parca == ["e1"]              # bir parca yalniz ilk grubunda
    assert s.hareket.adam.eller[1].grup is None              # olmayan gruba baglanan el
    assert Sahne.model_validate(s.model_dump(mode="json", exclude_none=True)) == s
    # Dongu basa sarar; tutan el tuttugu parcayla gider, uzuvlar boylarini asmaz
    a, b = draw.pose(s, 0), draw.pose(s, 1)
    assert a.head == pytest.approx(b.head) and a.arms[0][2] == pytest.approx(b.arms[0][2])
    assert draw.pose(s, .125).legs[0][2] != pytest.approx(a.legs[0][2])
    for t in range(16):
        for part, limbs in ((draw.ARM, draw.pose(s, t / 16).arms), (draw.LEG, draw.pose(s, t / 16).legs)):
            for x, y, z in limbs:
                assert ((x[0] - z[0]) ** 2 + (x[1] - z[1]) ** 2) ** .5 <= 2 * part


def test_svg_is_plain_drawing():
    for moving in (True, False):
        root = ET.fromstring(draw.svg(_scene(), moving=moving))
        tags = {e.tag.rsplit("}", 1)[1] for e in root.iter()}
        assert tags <= {"svg", "g", "path", "circle", "rect", "ellipse", "animate", "animateTransform"}
        assert not any(k in ("style", "href") or k.startswith("on") for e in root.iter() for k in e.attrib)
        assert ("animate" in tags) is moving


def test_work_can_leave_a_red_trace():
    paint = [{"t": "kutu", "x": 40, "y": 60, "w": 60, "h": 80, "renk": r} for r in ("kirmizi", "mavi")]
    s = _scene(nesne=paint)
    assert [p.renk for p in s.cizim.nesne] == ["kirmizi", "koyu"]      # bilinmeyen renk koyudur
    assert f'height="80" rx="0" fill="{draw.RED}"' in draw.svg(s)


def test_empty_space_above_is_cut():
    full = _scene()                                                         # e1 hareketle 6'ya kadar cikar
    low = Sahne.model_validate({"cizim": {**STILL, "nesne": STILL["nesne"][:2]},
                                "hareket": {**MOVE, "ek": MOVE["ek"][:1], "gruplar": MOVE["gruplar"][:2]}})
    assert draw.VIEW[1] <= draw.top(full) < 0 < draw.top(low) <= 60 - draw.HEAD - 14
    x, y, w, h = map(float, ET.fromstring(draw.svg(low)).get("viewBox").split())
    assert y == draw.top(low) and y + h == draw.VIEW[1] + draw.VIEW[3]      # zemin yerinde


def test_picture_shows_the_same_scene():
    Image = pytest.importorskip("PIL.Image")
    import io

    from app.scenes.picture import SCALE, png

    img = Image.open(io.BytesIO(png(_scene(), 0)))
    x0, y0, w, h = draw.VIEW
    assert img.size == (w * SCALE, h * SCALE)
    hx, hy = draw.pose(_scene(), 0).head
    assert img.getpixel((round((hx - x0) * SCALE), round((hy + 15 - y0) * SCALE))) == (0xE4, 0x36, 0x2B)


def test_model_sees_only_names_of_type_and_action():
    t, a = catalog.get("otomobil"), actions.get("sell_asset")
    assert "Otomobil" in subject(t, a, "supply") and a.label in subject(t, a, "supply")


def test_only_a_clear_picture_passes():
    ok = {"puan": 4, "alet": True, "nesne": True, "uygunsuz": False}
    assert fits(ok) and fits({**ok, "puan": 5})
    for bad in ({"puan": 3}, {"puan": None}, {"puan": True}, {"puan": "5"}, {"alet": False}, {"nesne": False},
                {"uygunsuz": True}, {"uygunsuz": None}):
        assert not fits({**ok, **bad})
    assert not fits({})


def test_listing_title_stands_on_the_sign():
    x = {"listing_id": "x", "title": "Satılık bisiklet", "side": "supply", "fields": [], "until": None, "age_days": 0,
         "role_label": None, "own_intent_id": None}
    head = listing_screen(x)["head"][0]
    assert head["sign"] is True and "scene" not in head
    i = "0190aaaa-0000-4000-8000-000000000001"
    s = listing_screen({**x, "scene": i})
    assert s["head"][0]["scene"] == i and f'<img class="sahne" src="/sahne/{i}.svg" alt="">' in render_ssr(s)
