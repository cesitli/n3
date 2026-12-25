"""Sayfa kurulumu kullanimla ogrenir (081): ayni turde yayinlanan sayfalardan o turun onerileri.

Sayfa yayinlaninca turu, acik yetenekleri, gun ve saatleri, birimleri ve sunulanlarin adlari (fiyatsiz) isletme basina bir
kayit olur. Bir deger ayni turde 5 farkli isletmede gorulunce o turde yeni sayfa kuranlara onerilir: hazir hizmetler,
kalemin birimi, calisma saatleri, once gelen birimler, acik yetenekler. Yeterli kayit yoksa katalog ve sayfa kurma isleminin kaydi
(actions.page_setup) kullanilir. Yalniz oneridir; isletme formda degistirir. Fiyat hicbir zaman ogrenilmez (Anayasa 17).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.agent.options import _clean_label, key
from app.catalog import KEY_RE, MINUTES, OTHER_TYPE, offering_units

log = logging.getLogger("n3.pagelearn")
TTL = 300.0
_MAX = 2000


@dataclass(frozen=True)
class Learned:
    caps: tuple[str, ...] = ()
    hours: dict = field(default_factory=dict)          # days, open, close
    step: int | None = None
    units: tuple[str, ...] = ()
    items: tuple[tuple[str, int | None], ...] = ()     # (ad, sure dk)
    item_units: dict = field(default_factory=dict)     # katlanmis ad -> birim (083)


NONE = Learned()
_cache: dict[str, tuple[float, Learned]] = {}


def _make(d: dict) -> Learned:
    items = [(n, m if m in MINUTES else None) for x in d.get("items") or []
             if (n := _clean_label(x.get("name"))) for m in [x.get("minutes")]]
    return Learned(tuple(d.get("caps") or ()), dict(d.get("hours") or {}), d.get("step"), tuple(d.get("units") or ()), tuple(items),
                   offering_units([x for x in d.get("items") or [] if x.get("name")]))


async def warm(conn: AsyncConnection, keys) -> None:
    """Bu turlerin ogrenilenlerini bellege alir (en cok 5 dakika eski). Hata akisi durdurmaz."""
    now = time.monotonic()
    want = [k for k in dict.fromkeys(keys) if k and k != OTHER_TYPE and KEY_RE.match(k)
            and (k not in _cache or _cache[k][0] < now)][:20]
    if not want:
        return
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT type, data FROM core.setup_learned(%s::text[])", (want,))
            got = {r["type"]: r["data"] for r in await cur.fetchall()}
    except psycopg.Error as e:   # 081 kurulu degil
        log.info("sayfa onerileri okunamadi: %s", e)
        got = {}
    if len(_cache) > _MAX:
        _cache.clear()
    for k in want:
        _cache[k] = (now + TTL, _make(got[k]) if k in got else NONE)


def get(k: str | None) -> Learned:
    return _cache.get(k or "", (0.0, NONE))[1]


async def observe(conn: AsyncConnection, type_key: str, cfg: dict) -> None:
    """Yayinlanan sayfanin kaydi. Ozel nitelikli rolde ve turu bilinmeyen sayfada cagrilmaz."""
    caps = list(cfg.get("capabilities") or [])
    items, units = {}, []
    for s in cfg.get("services") or []:
        name = _clean_label(s.get("name"))
        if name and key(name):
            items.setdefault(key(name), {"k": key(name), "name": name, **({"minutes": s["minutes"]} if s.get("minutes") else {}),
                                         **({"unit": s["unit"]} if s.get("unit") else {})})
        if s.get("unit"):
            units.append(s["unit"])
    data = {"caps": caps, "units": list(dict.fromkeys(units)), "items": list(items.values()),
            **({"hours": {k: cfg[k] for k in ("days", "open", "close")}, "step": cfg.get("step")} if "booking" in caps else {})}
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.setup_observe(%s, %s)", (type_key, Jsonb(data)))
    except psycopg.Error as e:
        log.warning("sayfa kaydi ogrenmeye yazilamadi: %s", e)
