"""Turkiye il / ilce / mahalle listesi ve "Konumumu bul" (koordinat -> en yakin mahalle).

Veri: app/places/data/tr_areas.json.gz (python -m app.places.areas_etl; Overture divisions, OSM ODbL).
Dosya yoksa (eski kurulum) bos doner; secici o zaman yalniz isletme bulunan ilceleri gosterir.
Koordinat hicbir yerde saklanmaz ve modele gitmez: yalniz en yakin mahalleyi bulmak icin kullanilir.
"""
from __future__ import annotations

import gzip
import json
import logging
import math
from functools import lru_cache
from pathlib import Path

from app.places.tr import fold

log = logging.getLogger("n3.places")
DATA = Path(__file__).with_name("data") / "tr_areas.json.gz"
SOURCE = "Mahalle listesi: © OpenStreetMap katkıcıları (ODbL), Overture Maps Foundation"
MAX_KM = 15.0           # en yakin mahalle bundan uzaksa konum bulunamadi sayilir
TR_BBOX = (35.5, 25.5, 42.5, 45.0)  # lat_min, lon_min, lat_max, lon_max
KIND = {"m": "Mahalle", "k": "Köy", "b": "Belde"}


@lru_cache(maxsize=1)
def _data() -> dict:
    try:
        with gzip.open(DATA, "rt", encoding="utf-8") as f:
            return json.load(f).get("il") or {}
    except FileNotFoundError:
        log.warning("il/ilce/mahalle verisi yok (%s); python -m app.places.areas_etl", DATA)
        return {}


def available() -> bool:
    return bool(_data())


def cities() -> list[str]:
    return list(_data())


def districts(city: str) -> list[str]:
    return list(_data().get(city) or {})


def canonical_district(city: str, name: str | None) -> str | None:
    """Kullanicinin yazdigi/sectigi ilce adini listedeki yazima getirir ('ilkadim' -> 'İlkadım')."""
    f = fold(name)
    if not f:
        return None
    return next((d for d in districts(city) if fold(d) == f), None)


def neighborhoods(city: str, district: str) -> list[dict]:
    d = (_data().get(city) or {}).get(district) or {}
    return [{"name": m[0], "kind": KIND.get(m[3], "Mahalle")} for m in d.get("m", [])]


def canonical_neighborhood(city: str, district: str, name: str | None) -> str | None:
    f = fold(name)
    if not f:
        return None
    return next((m["name"] for m in neighborhoods(city, district) if fold(m["name"]) == f), None)


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def locate(lat: float, lon: float) -> dict | None:
    """Koordinat -> {city, district, neighborhood, km}. Turkiye disi ya da MAX_KM icinde yerlesim yoksa None."""
    if not (TR_BBOX[0] <= lat <= TR_BBOX[2] and TR_BBOX[1] <= lon <= TR_BBOX[3]):
        return None
    best: tuple[float, str, str, str | None] | None = None
    dlat, dlon = 0.2, 0.25  # ~20 km kaba suzgec
    for city, ds in _data().items():
        for dist, d in ds.items():
            for m in d.get("m", []):
                if abs(m[1] - lat) > dlat or abs(m[2] - lon) > dlon:
                    continue
                k = _km(lat, lon, m[1], m[2])
                if best is None or k < best[0]:
                    best = (k, city, dist, m[0])
    if best is None or best[0] > MAX_KM:
        return None
    return {"city": best[1], "district": best[2], "neighborhood": best[3], "km": round(best[0], 1)}
