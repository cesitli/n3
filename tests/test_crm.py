"""Musteri defteri (plan adimi H). Uctan uca: deneme veritabaninda (018)."""
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

import app.main  # noqa: F401
from app import crm, modules
from app.screens.compose import panel_screen


def test_note_input():
    n = crm.NoteIn(note="  kısa   kesim sever ", tags=["Düzenli", "düzenli", " Önemli "], follow_up_days=0)
    assert n.note == "kısa kesim sever" and n.tags == ["Düzenli", "Önemli"]
    assert n.follow_up() == datetime.now(crm.TZ).date()
    assert crm.NoteIn().follow_up() is None
    with pytest.raises(ValidationError):
        crm.NoteIn(tags=["x"] * 11)
    with pytest.raises(ValidationError):
        crm.NoteIn(follow_up_days=400)
    with pytest.raises(ValidationError):
        crm.NoteIn(extra="x")


def test_match_by_name():
    cs = [{"name": "Ayşe Yılmaz"}, {"name": "Ayşe Kaya"}, {"name": "Mehmet"}]
    assert crm.match(cs, "mehmet")["name"] == "Mehmet"
    assert crm.match(cs, "ayse yilmaz")["name"] == "Ayşe Yılmaz"
    assert crm.match(cs, "Ayşe") is None          # iki Ayşe: belirsiz, asistan sormalı
    assert crm.match(cs, "") is None


def test_badges():
    now = datetime.now(timezone.utc)
    assert crm._badges({"done": 3, "total": 3, "first_at": now - timedelta(days=90)}) == ["Düzenli"]
    assert crm._badges({"done": 0, "total": 1, "first_at": now - timedelta(days=2)}) == ["Yeni"]


def test_module_and_panel():
    acts = {a.name for a in modules.actions_for({"booking"})}
    assert {"crm.customers", "crm.follow_ups", "crm.note"} <= acts
    assert modules.action("crm.note").write
    scr = panel_screen({"jobs": {}, "roles": [{"active": True, "page": {"live": True}, "label": "İşletme", "key": "isletme"}],
                        "crm": {"count": 12, "due": 2}})
    ids = [b["id"] for b in scr["blocks"]]
    roles = next(b for b in scr["blocks"] if b["id"] == "roles")["data"]
    assert "a_crm" in ids and [t["id"] for t in roles[0]["tools"]] == ["crm"]
    assert "a_crm" not in [b["id"] for b in panel_screen({"jobs": {}, "roles": [], "crm": {"count": 3, "due": 0}})["blocks"]]
