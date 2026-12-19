"""Sohbet yanit havuzu (041): model yokken sabit sablon yerine gecmis gercek model yanitlari.

Model bir sohbet mesajina yanit verdiginde mesaj ve yanit anonimlestirilebiliyorsa havuza eklenir (remember).
Model cagrilamadiginda (gunluk hak doldu, saglayici hatasi) gelen mesaja en benzer gecmis mesajlarin yanitlarindan
biri secilir (recall); ayni kalip tekrarlanmasin diye benzerler arasindan rastgele ve kullanicinin son
yanitlarindan farkli olan alinir. Esik altinda eslesme yoksa None: cagiran yedek yola (kayitlardan selam, secenekli
kart) devam eder.

Gizlilik (034 ile ayni suzgec, app/privacy/anonymize.py): kimlik yok, zaman yalniz ay. Suzgec metni degistirdiyse
(ad, telefon, adres, plaka, tarih, uzun sayi), ozel nitelikli kelime geciyorsa ya da yanit kullanicinin suren
islerinden soz ediyorsa cift hic eklenmez. "Verilerim ogrenmede kullanilmasin" diyen hesap eklemez.
"""
from __future__ import annotations

import logging
import random
import re
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app.llm.redact import has_sensitive

log = logging.getLogger("n3.replypool")

MAX_WORDS = 12          # yalniz kisa sohbet mesajlari (uzun anlatim kisiseldir)
BAND = 0.1              # en iyi eslesmeye bu kadar yakin olanlar arasindan rastgele secilir
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def norm(text: str) -> str:
    """Karsilastirma bicimi: kucuk harf, Turkce harfler katlanmis ("Canım sıkkın" = "canim sikkin")."""
    t = (text or "").replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())[:160]


def _clean(text: str, names: set[str]) -> bool:
    """Metin anonimlestirme suzgecinden degismeden geciyor ve ozel nitelikli kelime icermiyor mu?"""
    from app.privacy.anonymize import scrub

    t = " ".join((text or "").split())
    return bool(t) and not has_sensitive(t) and scrub(t, names) == t


def poolable(message: str, reply: str, suggestions: list[str], titles: list[str],
             names: set[str] | frozenset[str] = frozenset()) -> bool:
    """Cift havuza girebilir mi? Kisa, kisisel bilgi tasimayan ve kullanicinin islerinden soz etmeyen."""
    if not message or not reply or len(norm(message).split()) > MAX_WORDS:
        return False
    if not all(_clean(x, set(names)) for x in (message, reply, *suggestions)):
        return False
    said = norm(" ".join((reply, *suggestions)))
    for t in titles:
        toks = [w for w in norm(t).split() if len(w) >= 4]
        if toks and any(re.search(rf"\b{re.escape(w)}", said) for w in toks):
            return False
    return True


async def _have(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regproc('core.reply_pool_match') IS NOT NULL AS ok")
    return bool((await cur.fetchone())["ok"])


async def remember(conn: AsyncConnection, owner_id: UUID, message: str, reply: str, suggestions: list[str], *,
                   kind: str, titles: list[str], version: str) -> bool:
    """Modelin sohbet yanitini (uygunsa) havuza ekler. Hata sohbeti bozmaz."""
    try:
        if not await _have(conn):
            return False
        from app.privacy.anonymize import known_names, opted_out

        if await opted_out(conn, owner_id):
            return False
        if not poolable(message, reply, suggestions, titles, await known_names(conn, owner_id)):
            return False
        async with conn.transaction():
            cur = await conn.execute("SELECT core.reply_pool_add(%s, %s, %s, %s, %s) AS ok",
                                     (kind, norm(message), " ".join(reply.split()), Jsonb(suggestions[:4]), version))
            return bool((await cur.fetchone())["ok"])
    except errors.Error as e:   # havuz yardimcidir: sohbet turu yine tamamlanir
        log.warning("yanit havuzuna eklenemedi: %s", e)
        return False


async def recall(conn: AsyncConnection, owner_id: UUID, message: str) -> dict | None:
    """Gelen mesaja en benzer gecmis mesajlarin yanitlarindan biri: {"kind", "reply", "suggestions"} | None.
    Kullaniciya son verilen yanitlar tekrarlanmaz."""
    try:
        if not await _have(conn):
            return None
        async with conn.transaction():
            cur = await conn.execute("SELECT kind, reply, suggestions, score FROM core.reply_pool_match(%s)",
                                     (norm(message),))
            rows = await cur.fetchall()
        if not rows:
            return None
        cur = await conn.execute(
            """SELECT payload ->> 'text' AS t FROM core.events
                WHERE owner_id = %s AND kind = 'chat_reply' ORDER BY created_at DESC LIMIT 5""", (owner_id,))
        recent = {r["t"] for r in await cur.fetchall()}
        fresh = [r for r in rows if r["reply"] not in recent] or rows
        best = max(r["score"] for r in fresh)
        pick = random.choice([r for r in fresh if r["score"] >= best - BAND])
        return {"kind": pick["kind"], "reply": pick["reply"], "suggestions": list(pick["suggestions"] or [])}
    except errors.Error as e:
        log.warning("yanit havuzu okunamadi: %s", e)
        return None
