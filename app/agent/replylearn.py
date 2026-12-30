"""Sohbet yanitlarindan ogrenme (125): iyi giden yanit modele ornek olur, kisiye hazir verilmez.

Selam, hal hatir ve dertlesmede verilen yanitin iyi oldugu verilmesinden degil sonrasindan anlasilir: kisi sohbeti
surdurduyse (yazdi, oneriye dokundu, is acti) sayilir; vazgectiyse ya da yaniti begenmediyse sayilmaz. Yanit iki adimda
ogrenilir: verilirken ogrenilebilir mi diye bakilir (mark), sonraki mesajda ise yaradigi yazilir (worked).

Yanit artik kisinin gecmisini bilerek kuruldugu icin once ona ozel hicbir sey tasimadigina bakilir (general): ad, yer,
tarih gibi suzgece takilan ya da kisinin gecmisinden, islerinden bir sozcuk gecen yanit hic yazilmaz. Benzer mesajlara
en az 5 iyi giden yanit birikmeden (kisi basina bir kez) ornek verilmez. Modelin yaniti yine karsisindaki kisinin
sozune ve gecmisine gore kurulur (prompts.py).
"""
from __future__ import annotations

import logging
import re
from uuid import UUID

import psycopg
from psycopg import AsyncConnection

from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.replylearn")

MAX_WORDS = 12          # uzun anlatim kisiseldir
MARK = "learn"          # chat_reply olayinda: bu yanit ogrenilebilir
_DAILY = frozenset("""aksam aksamlar bakalim baska biraz bugun burada buradayim devam geceler gecti gunaydin gunler guzel
    halledelim hazirim hemen hosca istedigin istersen konusalim merhaba musun nasil nasilsin neler olsun selam seninle
    simdi sohbet soyle sevindim tekrar tesekkur yapmak yardim yardimci yeniden""".split())
_WRONG = re.compile(r"\b(yanlis|anlamadin|anlamiyorsun|sacma|alakasi yok|alakasiz|oyle degil|onu demedim|kotu cevap)")


def _tokens(*texts: str) -> set[str]:
    """Sozcuklerin ilk 4 harfi ("boyası" ile "boyacı" ayni konu); gunluk sohbet sozcukleri sayilmaz."""
    return {w[:4] for t in texts for w in fold(t).split() if len(w) >= 4 and w not in _DAILY}


def general(message: str, reply: str, own: list[str], names: set[str] | frozenset[str] = frozenset()) -> bool:
    """Yanit herkese soylenebilir mi: kisa mesaja verilmis, suzgecten degismeden gecen ve kisinin kendi kayitlarindan
    (own: yazdiklari, isleri, hafizasi) bu mesajda gecmeyen bir sozcuk tasimayan yanit."""
    from app.privacy.anonymize import scrub

    texts = [" ".join((x or "").split()) for x in (message, reply)]
    if not all(texts) or len(fold(message).split()) > MAX_WORDS or len(texts[1]) > 400:
        return False
    if any(has_sensitive(t) or scrub(t, names) != t for t in texts):
        return False
    return not (_tokens(reply) & (_tokens(*own) - _tokens(message)))


async def mark(conn: AsyncConnection, owner_id: UUID, message: str, reply: str, own: list[str]) -> dict:
    """chat_reply olayina eklenecek isaret; ogrenilemeyecek yanitta bos."""
    from app.privacy.anonymize import known_names, opted_out

    if await opted_out(conn, owner_id) or not general(message, reply, own, await known_names(conn, owner_id)):
        return {}
    return {MARK: True}


def objects(text: str) -> bool:
    """Kisi son yanita itiraz ediyor mu ("yanlış anladın", "onu demedim"). Uzun anlatimda gecen sozcuk itiraz sayilmaz."""
    return len(text.split()) <= MAX_WORDS and _WRONG.search(fold(text)) is not None


async def worked(conn: AsyncConnection, owner_id: UUID, text: str) -> bool:
    """Kisi sohbeti surdurdu: son yanit ogrenilebilir isaretliyse iyi gitmis sayilir. Hata sohbeti bozmaz."""
    if _WRONG.search(fold(text)):
        return False
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT kind, payload ->> 'text' AS t, payload ? %s AS ok FROM core.events
                    WHERE owner_id = %s AND intent_id IS NULL AND kind IN ('chat_message', 'chat_reply')
                      AND created_at > now() - interval '30 minutes' ORDER BY created_at DESC, id DESC LIMIT 2""", (MARK, owner_id))
            rows = await cur.fetchall()
            if [r["kind"] for r in rows] != ["chat_reply", "chat_message"] or not rows[0]["ok"] or fold(rows[1]["t"]) == fold(text):
                return False                 # ayni seyi yeniden yazan yanit alamamistir
            cur = await conn.execute("SELECT core.reply_worked(%s, %s) AS ok", (fold(rows[1]["t"])[:160], rows[0]["t"]))
            return bool((await cur.fetchone())["ok"])
    except psycopg.Error as e:
        log.warning("iyi giden yanit yazilamadi: %s", e)
        return False


async def examples(conn: AsyncConnection, text: str) -> list[str]:
    """Benzer kisa mesajlarda iyi giden yanitlar (en cok 3); yeterince birikmediyse bos."""
    m = fold(text)
    if not m or len(m.split()) > MAX_WORDS:
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT reply FROM core.reply_examples(%s) AS reply", (m[:160],))
            return [r["reply"] for r in await cur.fetchall()]
    except psycopg.Error as e:
        log.warning("iyi giden yanitlar okunamadi: %s", e)
        return []
