"""Anonim ogrenme ornegi (Anayasa 16.3, 034).

Sohbet dahil butun veri ogrenmede kullanilir, yalniz kisisel bilgiler kullanilmaz (proje sahibi, 2026-12-28). Is bitince
ya da issiz sohbet durunca ayni gece (126, app/privacy/retention.py), en gec kayit silinirken bu modul bir ornek kurar:

- Kimlik yok: kullanici, is, olay, token kimligi, telefon, e-posta, ad, adres, plaka, tam tarih ve uzun sayilar
  cikarilir. Zaman yalniz ay olarak tutulur (veritabani ekler); konum yalniz il.
- Bilinen adlar (kullanicinin profili, isteki esnaf / kisi adlari) metinden ayrica silinir.
- Ozel nitelikli veri (saglik, siyasi gorus ...) iceren is veri setine HIC girmez; isaretsiz bir satirda
  hassas kelime gecerse o satir atilir.
- Isletme sayfasi isleri (offer_booking) ve kullanicinin "katilmayayim" dedigi hesaplar girmez.

Bu bir suzgectir, kusursuz degildir: serbest metinde ayirt edici bir ayrinti kalabilir. Risk aydinlatma metninde ve
Anayasa 16.3'teki avukat notunda yazilidir.
"""
from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, errors

from app.llm.redact import has_sensitive, redact

SAMPLE_VERSION = 1
MAX_LINE = 500
MAX_LINES = 60
_ENUM = re.compile(r"^[a-z0-9_.-]{1,60}$")

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"https?://\S+|www\.\S+", re.I), "[bağlantı]"),
    # Ad: "Ahmet Bey", "Ayşe Hanım", "Mehmet Usta", "Dr. Ali"
    (re.compile(r"\b(?:Dr|Av|Op|Prof|Doç)\.?\s+[A-ZÇĞİÖŞÜ][\wçğıöşü]+", re.U), "[ad]"),
    (re.compile(r"\b[A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+)?\s+"
                r"(?=(?:Bey|Hanım|Hanim|Usta|Abi|Abla|Hoca|Amca|Teyze)\b)", re.U), "[ad] "),
    (re.compile(r"\b((?i:adım|adim|ismim|ben))\s+[A-ZÇĞİÖŞÜ][\wçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][\wçğıöşü]+)?", re.U), r"\1 [ad]"),
    # Adres: "Çiçek Mahallesi", "Gül Sk.", "Atatürk Cad.", "No: 12", "Daire 5"
    (re.compile(r"(?:\b[\wçğıöşüÇĞİÖŞÜ]+\s+)?\b(?:mahallesi|mah\.|mh\.|sokağı|sokak|sok\.|sk\.|caddesi|cadde|cad\.|cd\.|"
                r"bulvarı|bulvar|blv\.|apartmanı|apt\.?|sitesi|blok)(?=\W|$)", re.I | re.U), "[adres]"),
    (re.compile(r"\b(?:no|numara|daire|kat)\s*[:.]?\s*\d+\s*/?\s*\w?\b", re.I), "[adres]"),
    # Plaka: 34 ABC 123
    (re.compile(r"\b(?:0[1-9]|[1-7]\d|8[01])\s?[A-ZÇĞİÖŞÜ]{1,3}\s?\d{2,4}\b"), "[plaka]"),
    # Tam tarih: 12.03.2026, 12/3/26
    (re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b"), "[tarih]"),
    # 5+ haneli sayilar (siparis/abone/dosya no); fiyat gibi kisa sayilar kalir
    (re.compile(r"\b\d[\d ]{4,}\d\b|\b\d{5,}\b"), "[sayı]"),
]


def _strings(x: Any, keys: tuple[str, ...] | None = None) -> list[str]:
    """Yapidaki (istege bagli: yalniz verilen anahtarlarin altindaki) butun metin degerleri."""
    out: list[str] = []
    if isinstance(x, dict):
        for k, v in x.items():
            if keys is None or k in keys:
                out += _strings(v, None)
            else:
                out += _strings(v, keys)
    elif isinstance(x, list):
        for v in x:
            out += _strings(v, keys)
    elif isinstance(x, str) and keys is None:
        out.append(x)
    return out


def name_tokens(values: list[str]) -> set[str]:
    """Silinecek bilinen ad parcalari (3+ harf)."""
    toks: set[str] = set()
    for v in values:
        for t in re.findall(r"[\wçğıöşüÇĞİÖŞÜ]{3,}", v or "", re.U):
            if not t.isdigit():
                toks.add(t)
    return toks


def scrub(text: str, names: set[str] | frozenset[str] = frozenset()) -> str:
    t = redact(str(text or ""))
    for rx, repl in _RULES:
        t = rx.sub(repl, t)
    if names:
        rx = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\b",
                        re.I | re.U)
        t = rx.sub("[ad]", t)
    t = re.sub(r"(\[(?:ad|adres)\])(?:\s*\1)+", r"\1", t)
    return " ".join(t.split())[:MAX_LINE]


def _line(text: str, names: set[str]) -> str | None:
    if not text or has_sensitive(text):
        return None
    out = scrub(text, names)
    return out or None


def _answer(a: dict, names: set[str]) -> dict | None:
    out: dict[str, Any] = {"id": str(a.get("id") or "")[:60], "type": str(a.get("type") or "")[:30]}
    if a.get("label"):
        lb = _line(str(a["label"]), names)
        if lb:
            out["label"] = lb
    raw = a.get("raw")
    if a.get("free_text"):
        t = _line(str(a.get("value") or ""), names)
        if not t:
            return None
        out["text"] = t
    elif isinstance(raw, bool) or (isinstance(raw, (int, float)) and abs(raw) < 10**7):
        out["value"] = raw
    elif isinstance(raw, str) and _ENUM.match(raw):
        out["value"] = raw
    elif isinstance(raw, list) and all(isinstance(v, str) and _ENUM.match(v) for v in raw):
        out["value"] = raw[:20]
    elif isinstance(raw, dict) and raw.get("area_id"):
        out["il"] = str(raw["area_id"]).split("-")[0][:40]   # yalniz il; ilce ve yaricap atilir
    else:
        return None
    return out


async def known_names(conn: AsyncConnection, owner_id: UUID, intent: dict | None = None,
                      events: list[dict] | None = None) -> set[str]:
    """Kullanicinin profilindeki ve isteki kisilerin adlari: metinden ayrica silinir."""
    vals: list[str] = []
    cur = await conn.execute("SELECT name, attributes FROM core.nodes WHERE id = %s AND owner_id = %s",
                             (owner_id, owner_id))
    if (row := await cur.fetchone()) is not None:
        if row["name"] not in ("Misafir", ""):
            vals.append(row["name"])
        prof = (row["attributes"] or {}).get("profile") or {}
        # il / ilce ad degildir (yalniz il zaten tutulur); e-posta ve telefon redact ile gider
        vals += _strings({k: v for k, v in prof.items() if k not in ("city", "district", "email", "phone")})
    keys = ("name", "provider", "provider_name", "contact_name")
    if intent:
        vals += _strings(intent.get("result") or {}, ("provider", "provider_name", "name"))
    for e in events or []:
        if e["kind"] not in ("chat_message", "chat_reply", "screen_composed"):
            vals += _strings(e.get("payload") or {}, keys)
    return name_tokens(vals)


async def opted_out(conn: AsyncConnection, owner_id: UUID) -> bool:
    cur = await conn.execute("SELECT attributes FROM core.nodes WHERE id = %s AND owner_id = %s", (owner_id, owner_id))
    row = await cur.fetchone()
    return bool(row and (row["attributes"] or {}).get("dataset_opt_out"))


def _dialog(events: list[dict], names: set[str]) -> list[dict]:
    out = []
    for e in events:
        if e["kind"] not in ("chat_message", "chat_reply", "screen_composed"):
            continue
        t = _line(str((e.get("payload") or {}).get("text") or ""), names)
        if t:
            out.append({"r": "u" if e["kind"] == "chat_message" else "a", "t": t})
    return out


async def _events(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, before=None, after=None) -> list[dict]:
    if intent_id is None:
        cur = await conn.execute(
            """SELECT kind, payload FROM core.events
                WHERE owner_id = %s AND intent_id IS NULL AND kind IN ('chat_message','chat_reply')
                  AND (%s::timestamptz IS NULL OR created_at < %s::timestamptz)
                  AND (%s::timestamptz IS NULL OR created_at > %s::timestamptz)
                ORDER BY created_at, id""", (owner_id, before, before, after, after))
    else:
        cur = await conn.execute(
            "SELECT kind, payload FROM core.events WHERE owner_id = %s AND intent_id = %s ORDER BY created_at, id",
            (owner_id, intent_id))
    return list(await cur.fetchall())


def job_sample(intent: dict, events: list[dict], names: set[str]) -> dict | None:
    """Bir isin anonim ornegi; ozel nitelikli / isletme sayfasi isi ise None."""
    c = intent.get("constraints") or {}
    if c.get("erased") or c.get("sensitive_flag") or c.get("consent_model") or intent.get("kind") == "offer_booking":
        return None
    if any(e["kind"] == "consent_given" for e in events):
        return None
    dialog = _dialog(events, names)
    if not dialog and c.get("first_message"):
        if t := _line(str(c["first_message"]), names):
            dialog = [{"r": "u", "t": t}]
    answers = [x for a in c.get("answers") or [] if isinstance(a, dict) and (x := _answer(a, names))]
    if not dialog and not answers:
        return None
    res = intent.get("result") or {}
    obj = (c.get("matrix") or {}).get("object")
    s: dict[str, Any] = {
        "v": SAMPLE_VERSION, "scope": "job",
        "kind": str(intent.get("kind") or "")[:40],
        "route": c.get("route") if isinstance(c.get("route"), str) else None,
        "type": c.get("type") if isinstance(c.get("type"), str) else None,
        "object": _line(str(obj), names) if obj else None,
        "outcome": res.get("outcome") if isinstance(res.get("outcome"), str) else None,
        "state": intent.get("state"),
        "rounds": int(c.get("round") or 0),
        "answers": answers[:40],
        "dialog": dialog[:MAX_LINES],
    }
    return {k: v for k, v in s.items() if v not in (None, [], "")}


def _parts(dialog: list[dict]) -> list[dict]:
    """Uzun sohbet parca parca girer (kutunun ornek basina yer siniri var); hicbir satir atilmaz."""
    return [{"v": SAMPLE_VERSION, "scope": "chat", "dialog": dialog[i:i + MAX_LINES]} for i in range(0, len(dialog), MAX_LINES)]


def loose_sample(events: list[dict], names: set[str]) -> dict | None:
    return next(iter(_parts(_dialog(events, names))), None)


def samples(intent: dict | None, events: list[dict], names: set[str]) -> list[dict]:
    """Bir isin ya da issiz sohbetin butun ornekleri; isin sigmayan konusmasi ayrica sohbet ornegi olur."""
    if intent is None:
        return _parts(_dialog(events, names))
    job = job_sample(intent, events, names)
    return [job, *_parts(_dialog(events, names)[MAX_LINES:])] if job else []


async def _mark(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None):
    """Bu isin ya da issiz sohbetin ornegi nereye kadar alindi (126); hic alinmadiysa None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT until FROM core.learn_marks WHERE owner_id = %s AND intent_id IS NOT DISTINCT FROM %s",
                                     (owner_id, intent_id))
            row = await cur.fetchone()
            return row["until"] if row else None
    except errors.UndefinedTable:      # 126 kurulmamis
        return None


async def learn(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None) -> bool:
    """Kayit dururken ornegi alir ve yerini isaretler: ayni konusma ikinci kez, silinirken de girmez."""
    intent = None
    if intent_id is not None:
        cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s AND owner_id = %s FOR UPDATE", (intent_id, owner_id))
        if (intent := await cur.fetchone()) is None:
            return False
    ok = await harvest(conn, owner_id, intent)
    await conn.execute(
        """INSERT INTO core.learn_marks (owner_id, intent_id, until) VALUES (%s, %s, now())
           ON CONFLICT (owner_id, intent_id) DO UPDATE SET until = EXCLUDED.until""", (owner_id, intent_id))
    return ok


async def harvest(conn: AsyncConnection, owner_id: UUID, intent: dict | None, *, before=None) -> bool:
    """Anonim ornegi veri seti kutusuna ekler (silmeden hemen once ya da learn ile). Eklendiyse True."""
    if await opted_out(conn, owner_id):
        return False
    if intent and (intent.get("constraints") or {}).get("talk_erased_at"):
        return False      # ornegi sohbeti silinirken alindi (085): ayni is ikinci kez girmez
    done = await _mark(conn, owner_id, intent["id"] if intent else None)
    if intent and done:
        return False      # ornegi is bitince alindi (126)
    events = await _events(conn, owner_id, intent["id"] if intent else None, before, done)
    names = await known_names(conn, owner_id, intent, events)
    found = samples(intent, events, names)
    from psycopg.types.json import Jsonb

    for sample in found:
        await conn.execute("INSERT INTO core.learning_inbox (sample) VALUES (%s)", (Jsonb(sample),))
    return bool(found)
