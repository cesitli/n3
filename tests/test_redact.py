from app.llm.redact import has_sensitive, redact


def test_redacts_contact_info():
    t = redact("Numaram 0532 111 22 33, mail ali@ornek.com, +905321112233")
    assert "532" not in t and "ali@" not in t and t.count("[telefon]") == 2


def test_sensitive_flag():
    assert has_sensitive("Çocuğumun sağlık raporu için")
    assert not has_sensitive("Kendini geliştirmek isteyen boya ustası")
