"""Katalog urunlerine ozgun metin (120).

Tedarikcinin hazir metni butun bayilerinde aynidir. Yayindaki her urune dosyadaki bilgiden yeni bir metin yazilir:

1. Model yazar (yalniz ad, kategori, secenek ve tedarikcinin metni gider; alis fiyati, stok ve tedarikci adi gitmez).
2. Cekirdek denetler: bilgide olmayan sayi, kaynaksiz iddia, saglik vaadi, iletisim, baglanti gecen cumle atilir.
3. Model ikinci kez, bu kez denetci olarak bakar: kaynakta yazmayan cumle atilir.
4. Kisa kalan, tedarikcininkine ya da baska bir urununkine cok benzeyen metin ayrilir.

Tedarikcinin ad disinda bir sey yazmadigi ya da metni kisa kalan urunun once fotografina bakilir (_look): acikca gorunen
renk, parca ve uzerinde okunan olcu kaynaga eklenir, sonra ayni yoldan yazilir ve denetlenir.

Buradan hicbir sey yayina girmez. Satici ornekleri gorup bir kez onaylar (approve); metni ilana katalogun kendisi yazar
(worker._apply), Google'a yalniz `ready` olan acilir. Bilgi sonradan degisirse eski metin yeni bilgiyle yeniden denetlenir.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import Counter
from functools import lru_cache
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import catalog, seo, supply
from app.agent import prompts
from app.agent.flow import FlowError
from app.agent.listing_text import _nums
from app.config import get_settings
from app.db.pool import anon_tx, owner_tx
from app.lexicon import TEXT, lower_tr, words_rx
from app.llm.client import BudgetExceeded, call_json, get_provider
from app.llm.redact import redact
from app.places.tr import fold
from app.supply import feed
from app.supply.feed import Item

log = logging.getLogger("n3.supply")

AT_A_TIME, TOGETHER = 10, 4      # bir cagrida urun, ayni anda cagri
SHORT, LONG = 150, 900           # karakter
COPIED, ALIKE = 0.6, 0.6         # besli / uclu sozcuk dizilerinin ortak payi
TRIES = 3
DOWNS = 5                        # ust uste cevapsiz cagri
STALE = "15 minutes"             # yarim kalan yazim bu sureden sonra yeniden alinir
SAMPLES = 8
PICS, SEEN = 3, 8                # bakilan fotograf, alinan bilgi
LOOKS = 10                       # ayni anda bakilan urun
LOOKED = "g:"                    # izin basinda: fotografina da bakildi, yeniden bakilmaz
NEW = 6                          # tedarikci metninde adda gecmeyen en az sozcuk
USE = ("ready", "alike")         # onaylaninca sayfada gorunen
LEFT_OK = 0.02                   # yeni gelen birkac urun onayi bekletmesin


class Down(Exception):
    """Model cevap vermiyor: urunlerin deneme hakki yenmez, sonraki calisma kaldigi yerden surdurur."""


def enabled() -> bool:
    """Yapay zeka kapaliysa ya da sinir 0 ise metin yazilmaz, kartta da gorunmez."""
    return bool(get_settings().supply_text_daily_llm_calls) and get_provider().name != "fake"


class TextsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool                                 # True: hazir metinler yayinlansin; False: onay geri alinir
    later: bool = False                      # sonradan gelen urunlerin denetimi gecen metinleri de kendiliginden yayinlansin
    off: Annotated[list[UUID], Field(max_length=200)] = []       # bakarken cikarilanlar


# ---------------------------------------------------------------------------
# Denetim
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _never() -> re.Pattern:
    return words_rx(tuple(feed.words()["text_never"])).rx


def source(it: Item) -> dict:
    """Modele giden bilgi. Secenekler stoktan bagimsizdir: biten beden metni degistirmez."""
    text = feed.plain(it.text, feed.TEXT)
    return {"ad": supply.short_name(it.name), "kategori": it.cat, **({"secenekler": [o[0] for o in it.options][:20]} if it.options else {}),
            "bilgi": redact(seo.LINKISH.sub(" ", text))}


def mark(src: dict) -> str:
    return hashlib.sha256(json.dumps(src, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


def _flat(src: dict) -> str:
    return " | ".join((src["ad"], src["kategori"], ", ".join(src.get("secenekler") or []), src["bilgi"], *(src.get("gorunen") or [])))


def looks() -> bool:
    return bool(get_settings().supply_look_daily_llm_calls)


def seen(data: dict | None) -> list[str]:
    """Modelin fotografta gordugu: iddia, iletisim ve baglanti gecen atilir. Adla uyusmuyorsa ya da tek bilgi kaldiysa bos."""
    got = data.get("gorunen") if isinstance(data, dict) and data.get("uyuyor") is True else None
    out = [" ".join(x.split()) for x in got if isinstance(x, str)] if isinstance(got, list) else []
    out = [x for x in out if 3 <= len(x) <= 140 and not seo.LINKISH.search(x) and redact(x) == x and not _never().search(lower_tr(x))]
    return out[:SEEN] if len(out) > 1 else []


def split(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.])\s+(?=[A-ZÇĞİÖŞÜ0-9])", " ".join(str(text or "").split())) if s]


def fair(line: str, src: str) -> bool:
    """Cumle yayina uygun mu: kaynakta olmayan sayi ya da iddia, saglik vaadi, iletisim ve baglanti yok."""
    from app.cards.schema import _check_text

    dot = lambda xs: {x.replace(",", ".") for x in xs}  # noqa: E731
    low, known = lower_tr(line), lower_tr(src)
    if dot(_nums(line)) - dot(_nums(src)) or "!" in line or seo.LINKISH.search(line) or redact(line) != line or _never().search(low):
        return False
    if any(not re.search(r"\b" + re.escape(m.group(1)), known) for m in TEXT.claims.rx.finditer(low)):
        return False
    try:
        _check_text(line)
    except ValueError:
        return False
    return True


@lru_cache(maxsize=1)
def _seen_never() -> re.Pattern:
    return words_rx(tuple(feed.words()["text_seen_never"])).rx


def shown(line: str, src: dict) -> bool:
    """Fotograftan yazilan cumle: gorunen parcanin urunle geldigi, adinda ya da tedarikcinin metninde yazmiyorsa soylenemez."""
    told = lower_tr(f"{src['ad']} {src['bilgi']}")
    return not src.get("gorunen") or all(m.group(0).strip() in told for m in _seen_never().finditer(lower_tr(line)))


def poor(src: dict) -> bool:
    """Tedarikci adin disinda bir sey yazmamis: anlatacak bilgi yok, modele sorulmaz."""
    name = set(re.findall(r"[a-z0-9]+", fold(src["ad"])))
    return len(set(re.findall(r"[a-z0-9]+", fold(src["bilgi"]))) - name) + 2 * len(src.get("secenekler") or []) < NEW


def _runs(text: str, n: int) -> set[tuple[str, ...]]:
    w = re.findall(r"[a-z0-9]+", fold(text))
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def verdict(lines: list[str], src: dict, asked: int) -> tuple[str, str | None]:
    """Denetimi gecen cumlelerden kalan metin -> (durum, metin). asked: modelin yazdigi cumle sayisi."""
    text = " ".join(lines)
    if asked and len(lines) * 2 < asked:                # yarisindan cogu atildi: kalana da guvenilmez
        return "doubt", None
    if len(text) < SHORT:
        return "short", None
    if len(text) > LONG:
        return "doubt", None
    own = _runs(text, 5)
    if len(own & _runs(_flat({**src, "gorunen": []}), 5)) > COPIED * len(own):      # kopya sayilan tedarikcinin metnidir
        return "copy", None
    return "ready", text


class Shelf:
    """Hazir metinler: yeni metin birine cok benziyor mu. Binlerce metinle tek tek karsilastirmamak icin MinHash bantlari."""
    BANDS, ROWS = 10, 3

    def __init__(self) -> None:
        self.at: dict[tuple, list[int]] = {}
        self.runs: list[set[int]] = []

    @staticmethod
    def _hashed(text: str) -> set[int]:
        return {int.from_bytes(hashlib.blake2b(" ".join(r).encode(), digest_size=8).digest()) for r in _runs(text, 3)}

    def _keys(self, runs: set[int]) -> list[tuple]:
        low = [min(((r ^ (0x9E3779B97F4A7C15 * (k + 1))) * 0xD6E8FEB86659FD93) & 0xFFFFFFFFFFFFFFFF for r in runs) for k in range(self.BANDS * self.ROWS)]
        return [(b, *low[b * self.ROWS:(b + 1) * self.ROWS]) for b in range(self.BANDS)]

    def near(self, text: str) -> bool:
        runs = self._hashed(text)
        seen = {i for k in self._keys(runs) for i in self.at.get(k, ())} if runs else set()
        return any(len(runs & self.runs[i]) > ALIKE * len(runs | self.runs[i]) for i in seen)

    def add(self, text: str) -> None:
        if runs := self._hashed(text):
            self.runs.append(runs)
            for k in self._keys(runs):
                self.at.setdefault(k, []).append(len(self.runs) - 1)


# ---------------------------------------------------------------------------
# Yazma
# ---------------------------------------------------------------------------
async def _write(owner: UUID, intent: UUID, part: list[tuple[UUID, dict]]) -> dict[UUID, tuple[str, str | None]]:
    """Bir parti urun: yazdir, denetle, denetlet. Donmeyen urun sonra yeniden denenir."""
    async def ask(version: str, system: str, body: list[dict]) -> dict | None:
        async with owner_tx(owner) as conn:
            data, err = await call_json(conn, owner_id=owner, intent_id=intent, purpose="supply_text", prompt_version=version, system=system,
                                        user=json.dumps({"urunler": body}, ensure_ascii=False), think=False, max_tokens=6000, timeout_s=90)
        if err and not err.startswith("json"):       # bozuk cevap yeniden denenir; kesintide parti sonraya kalir
            raise Down(err)
        return data
    got = ((await ask(prompts.SUPPLY_TEXT_VERSION, prompts.SUPPLY_TEXT_SYSTEM, [{"no": n, **s} for n, (_, s) in enumerate(part, 1)])) or {}).get("metinler")
    if not isinstance(got, dict):
        return {}
    said = {n: split(got[str(n)]) for n in range(1, len(part) + 1) if isinstance(got.get(str(n)), str)}
    good = {n: [x for x in xs if fair(x, _flat(part[n - 1][1])) and shown(x, part[n - 1][1])] for n, xs in said.items()}
    out: dict[UUID, tuple[str, str | None]] = {}
    ask2 = {}
    for n, xs in good.items():
        lid, src = part[n - 1]
        state, text = verdict(xs, src, len(said[n]))
        if text is None:                     # denetcinin bakmasina gerek yok
            out[lid] = (state, None)
        else:
            ask2[n] = xs
    if ask2:
        bad = ((await ask(prompts.SUPPLY_CHECK_VERSION, prompts.SUPPLY_CHECK_SYSTEM,
                          [{"no": n, "kaynak": _flat(part[n - 1][1]), "cumleler": [f"{i}: {x}" for i, x in enumerate(xs, 1)]} for n, xs in ask2.items()])) or {}).get("kotu")
        if not isinstance(bad, dict):        # denetlenmemis metin hazir sayilmaz
            return out
        for n, xs in ask2.items():
            no = bad.get(str(n))
            no = {str(x) for x in no} if isinstance(no, list) else set() if no is None else {str(i) for i in range(1, len(xs) + 1)}
            lid, src = part[n - 1]
            out[lid] = verdict([x for i, x in enumerate(xs, 1) if str(i) not in no], src, len(said[n]))
    return out


async def _look(owner: UUID, intent: UUID, src: dict, photos: list[str]) -> dict | None:
    """Urunun fotografinda gorunenlerle birlikte bilgisi; ise yarar bir sey gorunmuyorsa None."""
    async with owner_tx(owner) as conn:
        cur = await conn.execute("SELECT body FROM core.page_images WHERE id = ANY(%s::uuid[]) ORDER BY array_position(%s::uuid[], id)", (photos, photos))
        pics = [bytes(r["body"]) for r in await cur.fetchall()]
        if not pics:
            return None
        data, err = await call_json(conn, owner_id=owner, intent_id=intent, purpose="supply_look", prompt_version=prompts.SUPPLY_LOOK_VERSION, system=prompts.SUPPLY_LOOK_SYSTEM,
                                    user=json.dumps({"ad": src["ad"], "kategori": src["kategori"]}, ensure_ascii=False), image=pics, think=False, max_tokens=2000, timeout_s=60)
    if err and re.search(r"HTTP 4(00|13|15|22)", err):      # saglayici bu resmi okuyamadi: kesinti degil, bu urunun sorunu
        return None
    if err and not err.startswith("json"):
        raise Down(err)
    got = seen(data)
    return {**src, "gorunen": got} if got else None


async def write(owner: UUID, feed_id: UUID, deadline: float) -> int:
    """Katalogun metni olmayan urunleri. Donus: yazilan urun."""
    async with owner_tx(owner) as conn:
        f = await (await conn.execute("SELECT intent_id, config, read_at > now() - interval '25 minutes' AS fresh FROM core.supply_feeds WHERE id = %s AND state = 'live'", (feed_id,))).fetchone()
        if f is None:
            return 0
        cur = await conn.execute("""SELECT n.id, s.sku AS mine, t.src, t.state, t.body, t.tries, t.ok_at, t.at < now() - %s::interval AS stale, n.attributes -> 'photos' AS photos
                                      FROM core.supply_sources s JOIN core.nodes n ON n.id = s.listing_id LEFT JOIN core.supply_texts t ON t.listing_id = n.id
                                     WHERE s.feed_id = %s AND n.status = 'active' AND coalesce(n.attributes #>> '{supply,face}', n.attributes #>> '{supply,feed}') = %s""",
                                 (STALE, feed_id, str(feed_id)))
        rows = await cur.fetchall()
        see = looks()
        if not any(r["src"] is None or r["state"] == "making" and r["stale"] or see and r["photos"] and r["state"] == "short" and not r["src"].startswith(LOOKED) for r in rows) and not f["fresh"]:
            return 0                             # metni eksik urun yok, dosya da yeni okunmadi
        items = {i.sku: i for i in await supply.items_of(conn, feed_id)}
        cur = await conn.execute("SELECT listing_id, body FROM core.supply_texts WHERE state = 'ready' AND body IS NOT NULL")
        ready = {r["listing_id"]: r["body"] for r in await cur.fetchall()}
    wish = f["config"].get("texts") or {}
    later, later_dim = bool(wish.get("later")), bool(wish.get("later") and wish.get("look"))      # fotograftan yazilani satici bir kez gormeden kendiliginden yayina girmez

    def plan() -> tuple[list, list, Shelf]:
        todo, same = [], []
        for r in rows:
            if (it := items.get(r["mine"])) is None:
                continue
            src = source(it)
            now, pics = mark(src), (r["photos"] or [])[:PICS] if see else []
            deep = LOOKED + mark({**src, "foto": pics})
            if r["src"] in (now, deep) and (r["state"] != "making" or not r["stale"]):
                if pics and r["state"] == "short" and r["src"] == now:
                    todo.append((r["id"], src, deep, pics))
                continue
            if r["src"] in (now, deep) and r["tries"] >= TRIES:
                same.append((r["id"], r["src"], "doubt"))
            elif r["src"] not in (None, now, deep) and r["state"] == "off":
                same.append((r["id"], now, "off"))
            elif r["body"] and r["src"] != now and r["state"] in USE and all(fair(x, _flat(src)) for x in split(r["body"])) and _same_facts(r["body"], src):
                same.append((r["id"], now, r["state"]))      # bilgi degisti ama metin hala dogru
            elif poor(src) and not pics:
                same.append((r["id"], now, "short"))
            else:
                todo.append((r["id"], src, deep, pics) if poor(src) else (r["id"], src, now, None))
        shelf = Shelf()
        again = {i for i, *_ in todo}
        for i, b in ready.items() if todo else ():
            if i not in again:
                shelf.add(b)
        return todo, same, shelf
    todo, same, shelf = await asyncio.to_thread(plan)
    if same:
        async with owner_tx(owner) as conn, conn.cursor() as cur:
            await cur.executemany("""INSERT INTO core.supply_texts AS t (listing_id, feed_id, src, state) VALUES (%s, %s, %s, %s)
                                     ON CONFLICT (listing_id) DO UPDATE SET src = EXCLUDED.src, state = EXCLUDED.state, at = now(),
                                            body = CASE WHEN EXCLUDED.state = ANY(%s) THEN t.body END, ok_at = CASE WHEN EXCLUDED.state = ANY(%s) THEN t.ok_at END""",
                                  [(i, feed_id, m, s, list(USE), list(USE)) for i, m, s in same])
    done, stop, downs = 0, False, 0

    async def one(part: list) -> None:
        nonlocal done, stop, downs
        if stop or time.monotonic() > deadline:
            return
        async with owner_tx(owner) as conn:      # ayni urunu iki gorev yazmasin
            cur = await conn.execute(f"""INSERT INTO core.supply_texts (listing_id, feed_id, src, state, tries) SELECT x.id, %s, x.src, 'making', 1 FROM unnest(%s::uuid[], %s::text[]) AS x(id, src)
                                         ON CONFLICT (listing_id) DO UPDATE SET feed_id = EXCLUDED.feed_id, src = EXCLUDED.src, state = 'making', at = now(), ok_at = NULL, body = NULL,
                                                tries = CASE WHEN core.supply_texts.src = EXCLUDED.src THEN core.supply_texts.tries + 1 ELSE 1 END
                                          WHERE CASE WHEN core.supply_texts.state = 'making' THEN core.supply_texts.at < now() - interval '{STALE}' ELSE core.supply_texts.src <> EXCLUDED.src END RETURNING listing_id""",
                                     (feed_id, [p[0] for p in part], [p[2] for p in part]))
            mine = {r["listing_id"] for r in await cur.fetchall()}
        part = [p for p in part if p[0] in mine]
        if not part:
            return
        got = {}
        try:
            if part[0][3]:                       # once fotograf: gorunen bilgisi olmayan urune metin yazdirilmaz
                async def eye(p: tuple) -> dict | None:
                    async with gate:
                        return await _look(owner, f["intent_id"], p[1], p[3])
                saw = await asyncio.gather(*(eye(p) for p in part), return_exceptions=True)
                if bad := next((x for x in saw if isinstance(x, BaseException)), None):
                    raise bad
                got = {p[0]: ("short", None) for p, s in zip(part, saw, strict=True) if s is None}
                rest = [(p[0], s) for p, s in zip(part, saw, strict=True) if s]
            else:
                rest = [(p[0], p[1]) for p in part]
            got |= await _write(owner, f["intent_id"], rest) if rest else {}
        except (BudgetExceeded, Down) as e:
            downs += 1                           # tek bir gec cevap isi durdurmaz; ust uste olursa saglayici kapalidir
            stop, got, free = isinstance(e, BudgetExceeded) or downs >= DOWNS, {}, True
            log.warning("urun metinleri %s: %s", "sonraya kaldi" if stop else "partisi atlandi", e)
        except Exception:                        # bir parti yuzunden gorev durmasin
            log.exception("urun metni yazilamadi")
            got, free = {}, False
        else:
            downs, free = 0, False
        out = []
        for lid, (state, text) in got.items():
            if text and shelf.near(text):
                state = "alike"
            elif text:
                shelf.add(text)
            out.append((state, text, (later_dim if part[0][3] else later) and state in USE, lid))
        async with owner_tx(owner) as conn, conn.cursor() as cur:
            if free and part[0][3]:              # fotografa bakilamadi: "bilgisi az" olarak kalir, sonra yeniden bakilir
                await cur.executemany("UPDATE core.supply_texts SET state = 'short', src = %s, at = now() WHERE listing_id = %s AND state = 'making'", [(mark(p[1]), p[0]) for p in part])
            elif free:                           # cevap gelmedi: hakki yenmesin, sonra yeniden alinir
                await cur.execute("DELETE FROM core.supply_texts WHERE listing_id = ANY(%s) AND state = 'making'", ([p[0] for p in part],))
            if out:
                await cur.executemany("UPDATE core.supply_texts SET state = %s, body = %s, at = now(), ok_at = CASE WHEN %s THEN now() END WHERE listing_id = %s AND state = 'making'", out)
        done += len(out)
    gate = asyncio.Semaphore(LOOKS)
    known, dim = [x for x in todo if not x[3]], [x for x in todo if x[3]]          # bilgisi yeten once; ikisi ayni partiye girmez
    parts = iter([xs[i:i + AT_A_TIME] for xs in (known, dim) for i in range(0, len(xs), AT_A_TIME)])

    async def hand() -> None:
        for p in parts:
            await one(p)
    await asyncio.gather(*(hand() for _ in range(TOGETHER)))
    if done and later:
        async with owner_tx(owner) as conn:
            await conn.execute("UPDATE core.supply_feeds SET due_at = least(due_at, now()) WHERE id = %s AND state = 'live'", (feed_id,))
    return done


def _same_facts(body: str, src: dict) -> bool:
    """Metnin sozcuklerinin cogu yeni bilgide de geciyor mu: rengi ya da modeli degisen urunun metni eskimistir."""
    have = {w[:5] for w in re.findall(r"[a-z0-9]+", fold(_flat(src)))}
    said = [w[:5] for w in re.findall(r"[a-z0-9]+", fold(body)) if len(w) > 3]
    return bool(said) and sum(w in have for w in said) >= 0.6 * len(said)


async def run(seconds: float) -> int:
    """Yayindaki butun kataloglar."""
    if not enabled():
        return 0
    deadline, n = time.monotonic() + seconds, 0
    async with anon_tx() as conn:
        if not await installed(conn):
            return 0
        feeds = await (await conn.execute("SELECT * FROM core.supply_live()")).fetchall()
    for x in feeds:
        if time.monotonic() > deadline:
            break
        try:
            n += await write(x["owner_id"], x["id"], deadline)
        except Exception:                        # bir katalogun hatasi otekileri bekletmez
            log.exception("urun metinleri islenemedi %s", x["id"])
    return n


async def installed(conn: AsyncConnection) -> bool:
    return (await (await conn.execute("SELECT to_regclass('core.supply_texts') IS NOT NULL AS ok")).fetchone())["ok"]


async def approved(conn: AsyncConnection, owner_id: UUID) -> dict[UUID, tuple[str, bool]]:
    """Saticinin onayladigi metinler: ilan -> (metin, Google'a acilir mi)."""
    if not await installed(conn):
        return {}
    cur = await conn.execute("""SELECT t.listing_id, t.body, t.state FROM core.supply_texts t JOIN core.supply_feeds f ON f.id = t.feed_id
                                 WHERE f.owner_id = %s AND t.ok_at IS NOT NULL AND t.body IS NOT NULL AND t.state = ANY(%s)""", (owner_id, list(USE)))
    return {r["listing_id"]: (r["body"], r["state"] == "ready") for r in await cur.fetchall()}


# ---------------------------------------------------------------------------
# Onay
# ---------------------------------------------------------------------------
_MINE = """FROM core.nodes n LEFT JOIN core.supply_texts t ON t.listing_id = n.id
          WHERE n.owner_id = %s AND n.kind = 'listing' AND n.source = 'supply' AND n.status = 'active' AND coalesce(n.attributes #>> '{supply,face}', n.attributes #>> '{supply,feed}') = %s"""


def _open(type_id: str | None) -> bool:
    return seo.listing_indexable({"search_terms": "1", "type": type_id})


async def summary(conn: AsyncConnection, owner_id: UUID, f: dict) -> dict | None:
    """Karttaki sayilar. ask: onaya sunulacak kadar hazir."""
    if not await installed(conn) or not enabled() and not await (await conn.execute("SELECT 1 FROM core.supply_texts WHERE feed_id = %s LIMIT 1", (f["id"],))).fetchone():
        return None
    cur = await conn.execute(f"SELECT coalesce(t.state, 'making') AS state, t.ok_at IS NOT NULL AS ok, n.attributes ->> 'type' AS type, count(*)::int AS n {_MINE} GROUP BY 1, 2, 3", (owner_id, str(f["id"])))
    n: Counter = Counter()
    for r in await cur.fetchall():           # turu aramaya kapali urun ozgun metniyle de acilmaz: sayi dogruyu soyler
        n[("alike" if r["state"] == "ready" and not _open(r["type"]) else r["state"], r["ok"])] += r["n"]
    total, left = sum(n.values()), sum(v for (s, _), v in n.items() if s == "making")
    wait = {s: n[(s, False)] for s in USE}
    return {"total": total, "left": left, "open": wait["ready"], "alike": wait["alike"], "used": sum(n[(s, True)] for s in USE), "opened": n[("ready", True)],
            "none": sum(v for (s, _), v in n.items() if s in ("short", "copy", "doubt", "off")), "short": sum(v for (s, _), v in n.items() if s == "short"),
            "ask": bool(wait["ready"] + wait["alike"]) and left <= max(20, LEFT_OK * total), "later": bool((f["config"].get("texts") or {}).get("later"))}


async def waiting(conn: AsyncConnection, feeds: list[UUID]) -> set[UUID]:
    """Onay bekleyen ozgun metni olan kataloglar."""
    if not feeds or not await installed(conn):
        return set()
    cur = await conn.execute("""SELECT f AS id FROM unnest(%s::uuid[]) f WHERE EXISTS (SELECT 1 FROM core.supply_texts t JOIN core.nodes n ON n.id = t.listing_id
                                 WHERE t.feed_id = f AND t.state = ANY(%s) AND t.ok_at IS NULL AND t.body IS NOT NULL AND n.status = 'active')""", (feeds, list(USE)))
    return {r["id"] for r in await cur.fetchall()}


async def samples(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, seed: int = 0) -> dict:
    """Her turden ornek; seed degisince baskalari gelir."""
    f = await supply.row(conn, owner_id, intent_id)
    if not await installed(conn):
        return {"items": []}
    cur = await conn.execute(f"""SELECT * FROM (SELECT n.id, n.name, n.attributes ->> 'type' AS type, t.body, t.state,
                                        row_number() OVER (PARTITION BY n.attributes ->> 'type' ORDER BY md5(n.id::text || %s)) AS nth
                                   {_MINE} AND t.state = ANY(%s) AND t.ok_at IS NULL AND t.body IS NOT NULL) x ORDER BY nth, md5(id::text || %s) LIMIT %s""",
                             (str(seed), owner_id, str(f["id"]), list(USE), str(seed), SAMPLES))
    rows = await cur.fetchall()
    return {"items": [{"id": str(r["id"]), "name": r["name"], "type": (t.label if (t := catalog.get(r["type"])) else ""), "text": r["body"], "open": r["state"] == "ready" and _open(r["type"])} for r in rows]}


async def approve(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: TextsIn) -> None:
    """Hazir metinlerin hepsi onaylanir ve katalog yeniden islenir; ok degilse butun onaylar geri alinir."""
    f = await supply.row(conn, owner_id, intent_id)
    if f["state"] != "live" or not await installed(conn):
        raise FlowError("Katalog yayında değil.", 409)
    if body.ok:
        await conn.execute("UPDATE core.supply_texts SET state = 'off', ok_at = NULL WHERE feed_id = %s AND listing_id = ANY(%s)", (f["id"], body.off))
        n = (await conn.execute("UPDATE core.supply_texts SET ok_at = now() WHERE feed_id = %s AND ok_at IS NULL AND body IS NOT NULL AND state = ANY(%s)", (f["id"], list(USE)))).rowcount
        if not n and not body.off:
            raise FlowError("Onay bekleyen metin kalmadı. Sayfayı yenile.", 409)
    else:
        n = (await conn.execute("UPDATE core.supply_texts SET ok_at = NULL WHERE feed_id = %s AND ok_at IS NOT NULL", (f["id"],))).rowcount
    await conn.execute("UPDATE core.supply_feeds SET config = config || %s::jsonb, due_at = now() WHERE id = %s", (Jsonb({"texts": {"later": body.ok and body.later, "look": looks()}}), f["id"]))
    await supply.event(conn, owner_id, intent_id, "supply_texts", {"ok": body.ok, "count": n, "off": len(body.off), "later": body.later})
