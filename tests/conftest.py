"""Paralel kosu (pytest -n N): her isciye ayri PostgreSQL kumesi (scripts/kontrol.sh kurar).

Testler rol sifresi degistirir; ayni kumeyi paylasan paralel parcalar "tuple concurrently updated" ile duser.
"""
import os
import sys

import pytest

if (_urls := os.environ.get("N3_TEST_ADMIN_URLS")) and (_w := os.environ.get("PYTEST_XDIST_WORKER")):
    os.environ["N3_TEST_ADMIN_URL"] = _urls.split(",")[int(_w.removeprefix("gw"))]


@pytest.fixture(autouse=True)
def _ogrenilen_onbellek():
    """Sayfa kurulumunda ogrenilenler sunucu surecinde saklanir (app/agent/pagelearn): ayni iscideki onceki dosyanin
    sayfalari sonrakinin varsayilanlarini degistirmesin."""
    if m := sys.modules.get("app.agent.pagelearn"):
        m._cache.clear()


@pytest.fixture(autouse=True)
def _sahipsiz_havuz():
    """Veritabani olmadan sayfa acan deneme (TestClient), dongusu kapanmis bir baglanti havuzu birakir. Kapali dongunun havuzu
    kapatilamaz (Python 3.11: "Event loop is closed"); sonraki deneme kendi havuzunu acsin diye birakilir."""
    if p := sys.modules.get("app.db.pool"):
        for ad in ("_pool", "_pay_pool"):
            havuz = getattr(p, ad)
            if havuz is not None and any(t.get_loop().is_closed() for t in havuz._workers):
                setattr(p, ad, None)
