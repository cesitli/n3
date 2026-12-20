"""Kaynak takibi ve sonuc onayi (056): veritabani gerektirmeyen parcalar."""
import time

import pytest

from app import attribution
from app.results import answers_for, funnel_csv, source_label, view_row


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("N3_HMAC_KEY", "k" * 64)
    from app.config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_touch_from_reads_only_known_params():
    t = attribution.touch_from("utm_source=Instagram&utm_campaign=Kis%20Indirimi&fbclid=XYZ123&x=1",
                               "https://l.instagram.com/abc", "cesitliilanlar.com", now=1000)
    # degerler kucuk harf ve guvenli karakter; tiklama kimliginin degeri saklanmaz, yalniz turu
    assert t == {"s": "instagram", "n": "kis-indirimi", "x": "f", "r": "instagram", "a": 1000} or \
        (t["s"] == "instagram" and t["x"] == "f" and t["r"] == "instagram" and "XYZ123" not in str(t))


def test_touch_from_campaign_code_and_own_link():
    t = attribution.touch_from("n3c=ABCdef12&k=p", None, None, now=5)
    assert t["c"] == "abcdef12" and t["k"] == "p" and t["a"] == 5
    assert attribution.touch_from("n3c=<script>", None, None) is None      # gecersiz kod dokunus degil
    assert attribution.touch_from("ajan=booking", "https://google.com/", None) is None   # ilgisiz parametre


def test_own_site_referrer_is_not_a_source():
    t = attribution.touch_from("utm_source=x", "https://cesitliilanlar.com/is/a", "cesitliilanlar.com")
    assert "r" not in t


def test_sign_verify_roundtrip_and_tamper():
    t = {"s": "google", "a": int(time.time())}
    v = attribution.sign(t)
    assert attribution.verify(v) == t
    body, mac = v.rsplit(".", 1)
    assert attribution.verify(body + "." + ("A" if mac[0] != "A" else "B") + mac[1:]) is None
    assert attribution.verify("bozuk") is None and attribution.verify(None) is None
    # suresi gecmis dokunus yok sayilir
    old = attribution.sign({"s": "google", "a": int(time.time()) - 31 * 86400})
    assert attribution.verify(old) is None


def test_answers_and_labels():
    assert [a["id"] for a in answers_for("booking", "provider")] == ["done", "done_known", "not_done"]
    assert [a["id"] for a in answers_for("order", "customer")] == ["done", "not_done", "not_served"]
    assert answers_for("order", "customer")[0]["label"] == "Teslim aldım"
    assert source_label("platform_ad", "instagram") == "Reklam · Instagram"
    assert source_label("owner_link", "instagram") == "Kendi linkin"
    assert source_label(None, None) is None


def test_view_row_hides_source_from_customer():
    base = {"id": "r1", "source": "booking", "state": "open", "can_answer": False, "my_answer": "done",
            "my_answer_at": None, "cls": "platform_ad", "channel": "google", "new_customer": True}
    cust = view_row({**base, "party": "customer"})
    assert "source_label" not in cust and "new_customer" not in cust
    assert cust["my_answer_label"] == "Gittim, hizmet aldım" and "answers" not in cust
    prov = view_row({**base, "party": "provider", "my_answer": None, "can_answer": True})
    assert prov["source_label"] == "Reklam · Google" and prov["new_customer"] is True and len(prov["answers"]) == 3


def test_funnel_csv_blocks_formulas():
    rows = [{"label": "=HYPERLINK(\"x\")", "group": "u:instagram", "landings": 3}, {"label": "\tx", "group": "-1"}]
    out = funnel_csv({"rows": rows})
    assert "'=HYPERLINK" in out and "'-1" in out and "'\tx" in out
