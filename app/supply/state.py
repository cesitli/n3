"""Katalogun su an ne durumda oldugu (13.19, Sozlesmeler 1.12): dosya okunuyor mu, kac urun geldi, kaci satista, ne bekleniyor.

Is listesinde, sohbette ve soruya verilen cevapta ayni cumle durur; satici nerede ne oldugunu sormak zorunda kalmaz.
Alis fiyati, tedarikcinin baglantisi ve anahtari burada yoktur (cumle modele de gider)."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from psycopg import AsyncConnection

from app import supply


def number(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def busy(f: dict) -> bool:
    return f["state"] in ("reading", "setup", "live") and (f["locked_at"] is not None or f["due_at"] is not None and f["due_at"] <= datetime.now(timezone.utc))


def say(f: dict, live: int | None) -> str:
    """live: satistaki urun; bilinmiyorsa None."""
    st, host, err, on = f["stats"], f["host"] or "Tedarikçi", f["error"], busy(f)
    if f["state"] == "empty":
        return f"Bağlantı okunamadı: {err}" if err else "Tedarikçinin ürün bağlantısını bekliyorum."
    if f["state"] == "reading":
        return f"{host} dosyası okunamadı: {err} Kendiliğinden yeniden denenecek." if err else f"{host} dosyasındaki ürünler okunuyor. Arkada sürüyor, beklemene gerek yok."
    if f["state"] == "setup":
        return "Dosya yeniden okunuyor." if on else f"{number(st.get('count') or 0)} ürün okundu, henüz satışta değil. Ne satacağını ve kârını seçmen kaldı."
    if f["state"] == "paused":
        return "Satışı durdurdun, ürünlerin satışta değil."
    have = "Kataloğun yayında" if live is None else f"{number(live)} ürün satışta" if live else "Satışta ürün yok"
    if on:
        return f"{have}, ürünler şu an yayına hazırlanıyor ve güncelleniyor." + (" Özgün metinler onayını bekliyor." if st.get("texts") else "")
    if err:
        return f"{have} ama dosya son denemede okunamadı: {err} Kendiliğinden yeniden denenecek."
    waits = [w for k, w in (("jump", "fiyatı çok değişen ürünler"), ("drop", "ürün sayısı azalan dosya"), ("texts", "ürünlerin özgün metinleri")) if st.get(k)]
    return f"{have}." + (f" Onayını bekleyen: {', '.join(waits)}." if waits else " Stok ve fiyat saatte bir yenilenir.")


def flags(f: dict) -> set[str]:
    st, s = f["stats"], f["state"]
    out = {"empty"} if s == "empty" or s == "reading" and f["error"] else {s} & {"setup", "live", "paused"}
    return out | ({"busy"} if busy(f) else set()) | ({"read"} if f["read_at"] and s in ("setup", "live", "paused") else set()) | {k for k in ("jump", "drop", "thin", "texts") if st.get(k)}


def tells(f: dict) -> bool:
    """Ana ekranda kendiliginden gorunsun mu: ilk okuma ve ilk yayin suruyor ya da kisinin bir adimi bekleniyor. Saatlik yenileme gorunmez."""
    return f["state"] in ("reading", "setup") or f["state"] == "empty" and bool(f["error"]) or f["state"] == "live" and (
        busy(f) and "live" not in f["stats"] or bool(f["stats"].get("jump") or f["stats"].get("drop")))


async def of(conn: AsyncConnection, owner_id: UUID, intents: list[str]) -> dict[str, dict]:
    """Bu islerin kataloglari: is -> kayit. Yalniz durumu anlatan alanlar okunur (secim ve urunler agirdir). Kurulu degilse bos."""
    from app.supply import texts

    if not intents or not await supply.installed(conn):
        return {}
    cur = await conn.execute(
        """SELECT f.id, f.intent_id, f.host, f.state, f.error, f.read_at, f.due_at, f.locked_at,
                  jsonb_strip_nulls(jsonb_build_object('count', s -> 'count', 'live', s -> 'live', 'held', s -> 'held', 'drop', s -> 'drop',
                    'jump', nullif(jsonb_array_length(coalesce(s -> 'jump', '[]')), 0), 'thin', nullif(jsonb_array_length(coalesce(s -> 'thin', '[]')), 0))) AS stats
             FROM core.supply_feeds f, LATERAL (SELECT f.stats AS s OFFSET 0) x
            WHERE f.owner_id = %s AND f.intent_id = ANY(%s::uuid[]) AND f.state <> 'closed'""", (owner_id, intents))
    out = {str(f["intent_id"]): f for f in await cur.fetchall()}
    wait = await texts.waiting(conn, [f["id"] for f in out.values() if f["state"] == "live"])
    for f in out.values():
        if f["id"] in wait:
            f["stats"]["texts"] = True
    return out


async def on_sale(conn: AsyncConnection, owner_id: UUID, feed_id: UUID) -> int:
    cur = await conn.execute("""SELECT count(*)::int AS n FROM core.nodes WHERE kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = %s
                                   AND owner_id = %s AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz > now()""", (str(feed_id), owner_id))
    return (await cur.fetchone())["n"]
