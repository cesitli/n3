"""Butun sayfalar acilir (docs/Onayli-Ekranlar.md)."""
import re

import pytest

from tests.onayli import onayli


def _sayfalar() -> list[str]:
    """Kodda tanimli, parametresiz butun sayfalar: yeni sayfa kendiliginden denenir."""
    from app.api.routes import router, tail_router
    from app.web import router as web
    return sorted({r.path for x in (router, web, tail_router) for r in x.routes
                   if "GET" in (getattr(r, "methods", None) or ()) and "{" not in r.path
                   and not r.path.startswith("/v1") and not re.search(r"\.\w+$", r.path)})


TASMA = """() => { const w = document.documentElement.clientWidth;
  return document.documentElement.scrollWidth > w + 1 ? [...document.querySelectorAll('body *')].filter((n) => n.getBoundingClientRect().right > w + 1)
    .slice(0, 3).map((n) => n.tagName + '.' + n.className) : []; }"""


@onayli("site-acilir")
@pytest.mark.parametrize("tanidik", [True, False], ids=["donen", "ilk-kez"])
async def test_butun_sayfalar_hatasiz_acilir(sayfa, tanidik):
    if tanidik:
        await sayfa.guest()
    yollar = _sayfalar()
    assert len(yollar) >= 10
    kusur = []
    for y in yollar:
        p = await sayfa.open(y)
        if len((await p.locator("body").inner_text()).strip()) < 40:
            kusur.append(f"{y}: bos sayfa")
        if tasan := await p.evaluate(TASMA):
            kusur.append(f"{y}: yana tasiyor {tasan}")
    assert not kusur, kusur
