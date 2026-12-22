"""Sayfa kurulumu, ornek cumleler ve teklif zamani islem kaydindan gelir (081; veritabani istemez)."""
import dataclasses

import pytest

from app import actions, modules
from app.cards.core_cards import provider_quote_card


@pytest.fixture
def change():
    def use(key, **kw):
        cur = actions.current()
        actions.set_current(dataclasses.replace(cur, items={**cur.items, key: dataclasses.replace(cur.items[key], **kw)}))
    yield use
    actions.set_current(None)


def test_new_word_and_order_come_from_the_record(change):
    s = actions.page_setup()
    assert modules.suggest(frozenset(), "drone gosterisi") == ["quote"]
    change("offer_booking", setup=dataclasses.replace(s, words={**s.words, "rental": ("drone",)}, steps=("publish", "place", "page")))
    assert modules.suggest(frozenset(), "drone gosterisi") == ["rental", "quote"]
    steps = modules.setup_steps(None)
    assert steps[:2] == ["place", "page"] and steps[-1] == "publish" and set(steps) == set(s.steps)     # unutulan adim kaybolmaz


def test_examples_take_turns_between_actions(change):
    assert actions.examples()[:2] == ["Evimi boyatmak istiyorum", "Arabamı satmak istiyorum"]
    change("buy", examples=("Bisiklet arıyorum",))
    assert "Bisiklet arıyorum" in actions.examples()


def test_quote_time_options_come_from_the_action(change):
    import datetime
    import uuid

    opts = lambda k: [o.label for c in provider_quote_card(uuid.uuid4(), "x", datetime.timedelta(1), None, k).components
                      if c.id == "when" for o in c.options]
    assert opts("get_service") == ["Bugün", "Bu hafta", "Gelecek hafta", "Daha sonra"] == opts(None)
    step = {"id": "quotes", "primitive": "advance", "confirm": "counterpart",
            "options": [{"id": "tonight", "label": "Bu akşam"}, {"id": "later", "label": "Daha sonra"}]}
    change("rent", steps=(step,))
    assert opts("rent") == ["Bu akşam", "Daha sonra"]
    assert actions.when_label("tonight") == "Bu akşam" and actions.when_label("yok") is None
    assert actions.when_rank("today") < actions.when_rank("later") < actions.when_rank("yok")
