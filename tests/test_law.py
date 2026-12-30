"""Kanun ve emsal: madde ve karar resmi metinden okunur, okunmayan anilmaz."""
import json

import httpx
import pytest

from app import law
from app.agent import answers
from app.law import cases
from app.llm import client as llm
from app.llm.base import LLMResult
from app.screens.blocks import Link
from tests.test_flow_db import ADMIN, _guest, client  # noqa: F401

db = pytest.mark.skipif(not ADMIN, reason="N3_TEST_ADMIN_URL tanimli degil")


def _refs(*a, **k):
    return [x.ref for x in law.find(*a, **k)]


def test_articles_are_found_by_subject_and_by_number():
    assert "TCK md. 204" in _refs("resmi belgede sahtecilik")
    assert _refs("", "TCK 157")[0] == "TCK md. 157"
    assert "Tüketici Kanunu md. 48" in _refs("mesafeli sözleşme cayma hakkı")
    assert "Kabahatler Kanunu md. 36" in _refs("gürültü")
    assert law.find("") == []


def test_citations_are_read_in_every_spelling():
    for t in ("TCK 204", "TCK md. 204/1", "Türk Ceza Kanunu'nun 204. maddesi", "5237 sayılı Türk Ceza Kanunu'nun 204 üncü maddesi"):
        assert law.cited(t) == [("TCK", "204")], t
    assert law.cited("Evim 3 odalı, 2026 yılında aldım") == []


def test_every_article_has_a_page_and_a_valid_link():
    arts = law._index()[0]
    assert len({a.path for a in arts}) == len(arts)
    for a in arts:
        Link(href=a.path, label=(a.ref + " · " + a.title)[:80], sub=a.name[:80])
        assert law.by_path(a.path) is a


def test_unread_article_or_decision_is_not_shown():
    known = "TCK md. 204 ... Yargıtay 11. Ceza Dairesi, 2021/2670 E., 2023/11029 K."
    ok = "Bu suçtur (TCK md. 204). Yargıtay 2021/2670 E. sayılı kararında böyle dedi."
    assert not law.unread(ok, known) and answers.lawful(ok, known) == ok
    r = answers.lawful("Sahte diploma suçtur. Cezası TCK md. 210 ile belirlenir. Yasal yol okuldur.", known)
    assert "210" not in r and "suçtur" in r and "Yasal yol" in r
    assert answers.lawful("Cezası TCK md. 210 ile belirlenir.", known) == answers.NO_LAW


def test_a_fine_the_law_does_not_state_is_dropped_alone():
    t = "Kabahatler Kanunu md. 36'ya göre 1.250 TL ceza var. Zabıtaya başvur."
    r = answers.sourced(t, "elli Türk Lirası", "ne ceza alır", answers.NO_FINE)
    assert "1.250" not in r and "md." not in r and "Zabıtaya başvur" in r and answers.NO_FINE in r


def _court(handler):
    return httpx.AsyncClient(base_url="https://mahkeme.test/api", transport=httpx.MockTransport(handler))


async def test_decisions_are_read_without_personal_words(monkeypatch):
    monkeypatch.setenv("N3_HMAC_KEY", "t" * 64)
    cases._cache.clear()
    asked = []

    def handler(req):
        asked.append(str(req.url))
        if "/karar/" in req.url.path:
            return httpx.Response(200, json={"kvtcontent": "<style>x</style><p>Kiracının tahliyesine…</p>"})
        return httpx.Response(200, json={"content": [{"id": 7, "daireAdi": "(Kapatılan) 6. Hukuk Dairesi", "dosyaYil": 2010, "dosyaSira": 5787,
                                                      "kararYil": 2010, "kararSira": 10274, "kararTarihi": "2010-10-04T00:00:00"}]})
    async with _court(handler) as c:
        got = await cases.search("kira temerrüt 05321234567", c)
        assert await cases.search("kira temerrüt 05321234567", c) == got and len(asked) == 2      # bir gun bellekte
    assert got[0]["karar"] == "6. Hukuk Dairesi, 2010/5787 E., 2010/10274 K." and got[0]["tarih"] == "04.10.2010"
    assert "tahliye" in got[0]["metin"] and "5321234567" not in "".join(asked)


async def test_a_closed_or_captcha_court_is_not_forced():
    cases._cache.clear()
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(200, json={"error": "captcha_required"})
    async with _court(handler) as c:
        assert await cases.search("haksız fiil", c) is None and len(n) == 1


@db
async def test_article_page_opens_and_unknown_one_does_not(client):  # noqa: F811
    r = await client.get("/kanun/5237-204")
    assert r.status_code == 200 and "Resmi belgede sahtecilik" in r.text and "mevzuat.gov.tr" in r.text
    assert (await client.get("/kanun/5237-9999")).status_code == 404


@db
async def test_answer_written_from_memory_is_rewritten_from_the_law(client):  # noqa: F811
    """Model okumadan yanlis madde ezberledi: cekirdek maddeyi okutur, yine uydurursa yeniden yazdirir."""
    class P:
        name = "x"
        model = "x"
        tier = 0
        n = 0

        async def complete_json(self, system, user, *, purpose, **_):
            if purpose != "answer":
                return LLMResult(json.dumps({"kind": "answer", "reply": "Sahte belge TCK 210'a göre suçtur."}), "x", "x")
            P.n += 1
            assert "resmî" in user or "resmi" in user.lower()
            return LLMResult(json.dumps({"reply": "Bu suçtur, TCK md. 999 uygulanır." if P.n == 1 else "Bu suçtur (TCK md. 210)."}), "x", "x")
    llm.set_provider(P())
    try:
        cl = await _guest(client)
        d = (await cl.post("/v1/chat", json={"message": "Sahte belge suç mu"})).json()
    finally:
        llm.set_provider(None)
    assert P.n == 2 and "999" not in d["reply"] and "210" in d["reply"]
    assert [i["href"] for b in d["screen"]["blocks"] if b["type"] == "links" for i in b["items"]] == ["/kanun/5237-210"]
