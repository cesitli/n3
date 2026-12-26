import pytest

from app.llm.redact import has_sensitive, keyed, redact


def test_redacts_contact_info():
    t = redact("Numaram 0532 111 22 33, mail ali@ornek.com, +905321112233")
    assert "532" not in t and "ali@" not in t and t.count("[telefon]") == 2


def test_sensitive_flag():
    assert has_sensitive("Çocuğumun sağlık raporu için")
    assert not has_sensitive("Kendini geliştirmek isteyen boya ustası")


@pytest.mark.parametrize("url", [
    "https://bayi.ornek.com/export/abc?key=k1", "https://ornek.com/x?apiKey=9f&tur=1", "https://ornek.com/cikti/a8f3c9d2e1b7465098fa",
    "https://ornek.com/u/3f2b8c1e-aaaa-4bbb-8ccc-1234567890ab", "https://ali:parola1@ornek.com/liste", "https://ornek.com/x?u=Ab12Cd34Ef56Gh78"])
def test_link_keys_never_leave(url):
    out = redact(f"şuna bak {url} olur mu")
    assert keyed(url) and "[gizli]" in out and out.startswith("şuna bak https://") and out.endswith(" olur mu")
    for gizli in ("k1", "9f&", "a8f3c9d2", "3f2b8c1e", "parola1", "Ab12Cd34"):
        assert gizli not in out


@pytest.mark.parametrize("url", [
    "https://www.ornek.com/pamuklu-tisort-2024-yeni-sezon-m-beden", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://ornek.com/ara?q=tisort&sayfa=2"])
def test_plain_links_stay(url):
    assert not keyed(url) and redact(url) == url


def test_own_page_links_stay():
    from app.config import get_settings
    url = get_settings().public_base_url.rstrip("/") + "/is/3f2b8c1e-aaaa-4bbb-8ccc-1234567890ab"
    assert redact(url) == url
