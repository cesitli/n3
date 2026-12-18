"""Calisan kod surumu (surec acilirken diskteki git commit)."""
from __future__ import annotations

import subprocess
from pathlib import Path


def _running_commit() -> str:
    """`git pull` sonrasi yeniden baslatilmayan sureci ele verir; sayfa dosyalarinin onbellek anahtaridir."""
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).resolve().parents[1],
                             capture_output=True, text=True, timeout=2, check=True)
        return out.stdout.strip() or "dev"
    except (OSError, subprocess.SubprocessError):
        return "dev"


RUNNING_COMMIT = _running_commit()
