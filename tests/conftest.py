"""Paralel kosu (pytest -n N): her isciye ayri PostgreSQL kumesi (scripts/kontrol.sh kurar).

Testler rol sifresi degistirir; ayni kumeyi paylasan paralel parcalar "tuple concurrently updated" ile duser.
"""
import os

if (_urls := os.environ.get("N3_TEST_ADMIN_URLS")) and (_w := os.environ.get("PYTEST_XDIST_WORKER")):
    os.environ["N3_TEST_ADMIN_URL"] = _urls.split(",")[int(_w.removeprefix("gw"))]
