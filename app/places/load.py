"""Isletme rehberini kaynaktan dogrudan veritabanina yukler; ara dosya olusmaz (101).

  python -m app.places.load             # yeni surum cikmissa yukler, cikmamissa bir sey yapmadan cikar (gunde bir, cron)
  python -m app.places.load --zorla     # ayni surumu yeniden yukle

Satirlar geldikce bekleme tablosuna yazilir. Hepsi gelince core.places_apply tek islemde rehbere gecirir: o ana kadar eski
rehber kullanimdadir, yarida kalirsa degismez. Baslamadan disk ve bellek denetlenir. Ayni anda iki kopya calismaz.
Baglanti: N3_PLACES_DATABASE_URL (n3_places rolu). Istek surecinde calistirilmaz: tum Turkiye birkac dakika surer.
"""
from __future__ import annotations

import argparse
import collections
import os
import shutil
import sys
import time
import uuid
from collections.abc import Iterator

import psycopg
from psycopg.rows import dict_row

from app.places import etl

# Olculen (2026-12-16.0, 1,7 milyon isletme) ustune pay.
NEED_DISK_GB = 8.0
NEED_RAM_GB = 1.5
CHUNK = 20_000
_LOCK = 7_301_101


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


class Stage:
    """Bekleme tablosundaki satirlar; etl.settle birkac kez okur, bellekte yalniz bir parca durur."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def __iter__(self) -> Iterator[dict]:
        last = 0
        while True:
            with self.conn.cursor(row_factory=dict_row) as cur:
                rows = cur.execute(
                    "SELECT n, city, district, attributes::text AS attributes FROM core.places_stage WHERE n > %s ORDER BY n LIMIT %s",
                    (last, CHUNK)).fetchall()
            if not rows:
                return
            last = rows[-1]["n"]
            yield from rows


def shortage(disk_path: str, need_disk: float = NEED_DISK_GB, need_ram: float = NEED_RAM_GB) -> str | None:
    """Yer ya da bellek yetmiyorsa sade bir cumle; yetiyorsa None."""
    free = shutil.disk_usage(disk_path).free / 1e9
    if free < need_disk:
        return f"{disk_path} diskinde {free:.1f} GB boş yer var, en az {need_disk:g} GB gerekiyor."
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            ram = next(int(x.split()[1]) for x in f if x.startswith("MemAvailable")) / 1e6
    except (OSError, StopIteration):
        return None
    if ram < need_ram:
        return f"{ram:.1f} GB kullanılabilir bellek var, en az {need_ram:g} GB gerekiyor."
    return None


def _clear(conn: psycopg.Connection) -> None:
    conn.execute("TRUNCATE core.places_stage, core.places_stage_area")


def fill(conn: psycopg.Connection, rows: Iterator[dict], stats: collections.Counter, min_district: int) -> int:
    """Satirlari bekleme tablosuna yazar, il/ilceyi kesinlestirir. Rehbere dokunmaz."""
    with conn.cursor() as cur, cur.copy(
            "COPY core.places_stage (n, source_ref, name, city, district, lon, lat, confidence, attributes) FROM STDIN") as cp:
        for i, r in enumerate(rows, 1):
            cp.write_row((i, *(r[k] for k in etl.CSV_FIELDS)))
    done, part = 0, []

    def flush() -> None:
        with conn.cursor() as cur, cur.copy("COPY core.places_stage_area (n, city, district) FROM STDIN") as cp:
            for x in part:
                cp.write_row(x)
        part.clear()

    for r in etl.settle(Stage(conn), None, stats, min_district):
        part.append((r["n"], r["city"], r["district"]))
        done += 1
        if len(part) >= CHUNK:
            flush()
    flush()
    return done


def run(url: str, *, release: str | None = None, source: str | None = None, force: bool = False, shrink: bool = False,
        disk_path: str | None = None, min_conf: float = 0.2, min_district: int = 15) -> dict | None:
    """Yukler ve ozeti dondurur; rehber guncelse None. Hata olursa rehber degismez."""
    from app.catalog import refresh_sync

    with psycopg.connect(url, autocommit=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK,)).fetchone()[0]:
            raise RuntimeError("Başka bir yükleme sürüyor.")
        release = release or ("yerel" if source else etl.latest_release(etl._s3()))
        have = conn.execute("SELECT core.places_loaded()").fetchone()[0] or {}
        if have.get("release") == release and not force:
            return None
        if disk_path and (why := shortage(disk_path)):
            raise RuntimeError(f"Yükleme başlamadı: {why}")
        try:
            from app.config import get_settings
            refresh_sync(get_settings().database_url)   # turlerin kullandigi kategori alinmayan dalda olsa da gelir
        except Exception as e:  # noqa: BLE001  katalog okunamazsa tohumla devam
            _say(f"Katalog tohumdan okundu ({e.__class__.__name__}).")
        stats: collections.Counter = collections.Counter()
        t0 = time.time()
        try:
            _clear(conn)
            _say(f"Overture {release} okunuyor. Eski rehber kullanımda.")
            n = fill(conn, etl.read(source, release, f"{release}:{uuid.uuid4().hex[:8]}", min_conf, stats), stats, min_district)
            _say(f"{n} işletme hazır ({time.time() - t0:.0f} sn), rehbere geçiriliyor.")
            return conn.execute("SELECT core.places_apply(%s, %s)", (release, shrink)).fetchone()[0]
        finally:
            if not conn.closed and not conn.broken:
                _clear(conn)


def main(argv: list[str] | None = None) -> int:
    from app.config import get_settings
    ap = argparse.ArgumentParser(prog="python -m app.places.load", description=__doc__.split("\n")[0])
    ap.add_argument("--release", help="Overture surumu (varsayilan: en yenisi)")
    ap.add_argument("--input", help="S3 yerine yerel parquet dosyasi/klasoru (deneme icin)")
    ap.add_argument("--zorla", action="store_true", help="ayni surum yuklu olsa da yeniden yukle")
    ap.add_argument("--kucult", action="store_true", help="rehber yarisindan cok kuculecek olsa da yukle")
    ap.add_argument("--disk", default=next((p for p in ("/var/lib/postgresql", "/") if os.path.isdir(p)), "/"),
                    help="veritabaninin durdugu klasor; bos yer denetimi icin (veritabani baska makinedeyse: yok)")
    a = ap.parse_args(argv)
    url = get_settings().places_database_url
    if not url:
        _say("N3_PLACES_DATABASE_URL tanımlı değil (README, Yerel işletmeleri doldurma).")
        return 2
    try:
        out = run(url, release=a.release, source=a.input, force=a.zorla, shrink=a.kucult,
                  disk_path=None if a.disk == "yok" else a.disk)
    except (RuntimeError, psycopg.Error, OSError) as e:
        _say(f"HATA: {str(e).splitlines()[0] if str(e) else e.__class__.__name__} Rehber değişmedi.")
        return 1
    if out is None:
        _say("Rehber güncel.")
        return 0
    _say(f"TAMAM: {out['release']}. {out['eklenen']} eklendi, {out['guncellenen']} güncellendi, {out['arsivlenen']} arşivlendi.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
