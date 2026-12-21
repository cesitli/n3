"""Belge: belge akisindaki isin sonucu (062; flow = 'record').

Onaylanan cevaplardan numarali, kalici bir belge kesilir. Hangi cevabin tutar, adet ya da oran oldugunu islemin
sorusu soyler (adimin `measure`'u; eski tanimlarda modelin bu isteki onerisi ya da kart bileseninin birimi).
Hesabi cekirdek yapar (core.doc_calc); model hesap yapmaz, tutar tahmin etmez. Hicbir belge turu (fatura,
makbuz, dilekce ...) burada adiyla gecmez.

Kesilen belge degismez; yalniz iptal edilir. Sahibi isterse okuma baglantisi acar ve kendisi paylasir.
Yasal belge degildir: para ya da hukuk riskli islemde belgeye bu not yazilir.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from decimal import Decimal, InvalidOperation
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions
from app.agent.flow import FlowError
from app.config import get_settings
from app.places.tr import fold

TZ = ZoneInfo("Europe/Istanbul")
CALC = ("money", "qty", "rate_add", "rate_sub")
LEGAL_NOTE = "Bilgi amaçlıdır; resmî bir belge yerine geçmez."
_SKIP = {None, "", "Geçildi", "Bilmiyorum"}
_NUM = re.compile(r"-?\d[\d.,]*")


DocError = FlowError   # API ayni hata bicimini kullanir (mesaj + durum kodu)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def link_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/b/{token}"


def number_of(year: int, seq: int) -> str:
    return f"{year}/{seq:04d}"


def tl(kurus: int | None) -> str | None:
    if kurus is None:
        return None
    sign = "-" if kurus < 0 else ""
    lira, k = divmod(abs(int(kurus)), 100)
    whole = f"{lira:,}".replace(",", ".")
    return f"{sign}{whole}{',' + format(k, '02d') if k else ''} TL"


def parse_number(v) -> float | None:
    """Kullanicinin yazdigi sayi: 1500 | 1.500 | 1.500,50 | 1500.5 | %20 | 20 TL | 5 bin. Okunamazsa None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return None
    t = fold(v)
    m = _NUM.search(v.replace(" ", ""))
    if not m:
        return None
    s = m.group(0).rstrip(".,")
    if "," in s and "." in s:            # 1.500,50
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:                       # 1,5 | 1,500 (binlik)
        head, _, tail = s.rpartition(",")
        s = s.replace(",", "") if len(tail) == 3 and head.replace(",", "").isdigit() else s.replace(",", ".")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.rpartition(".")[2]) == 3):
        s = s.replace(".", "")           # 1.500 | 1.500.000
    try:
        n = float(Decimal(s))
    except InvalidOperation:
        return None
    if re.search(r"\d\s*bin\b", t):
        n *= 1000
    elif re.search(r"\d\s*milyon\b", t):
        n *= 1_000_000
    return n


_TAIL_Q = re.compile(r"\s+(ne kadar|ne olsun|nedir|ne|kaç|kac|hangisi|mı|mi|mu|mü)$", re.IGNORECASE)
_PCT = re.compile(r"^(%\s*\d+([.,]\d+)?|\d+([.,]\d+)?\s*%)$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_HEAD_Q = re.compile(r"^(kaç|kac)\s+", re.IGNORECASE)


def label_of(q: str) -> str:
    """Soru belgede alan adi olur: "Birim fiyat ne kadar?" -> "Birim fiyat", "Kaç adet?" -> "Adet"."""
    t = str(q or "").strip().rstrip("?").strip()
    for _ in range(2):
        t = _TAIL_Q.sub("", t).strip()
    t = _HEAD_Q.sub("", t).strip()
    return (t[:1].upper() + t[1:])[:60] if t else "Bilgi"


def _yes(v: str) -> bool | None:
    f = fold(v)
    if any(w in f for w in ("hayir", "haric", "degil", "yok")):
        return False
    if any(w in f for w in ("evet", "dahil", "icinde", "var")):
        return True
    return None


def _measure_of(a: dict, measures: dict) -> str | None:
    """Cevabin olcusu: islemin sorusu > kart bileseninin birimi (number: 'TL' tutar, '%' oran)."""
    m = measures.get(a.get("id"))
    if m:
        return m
    v = str(a.get("value") or "").strip()
    if _PCT.match(v):        # "%20", "20 %": yuzde -> eklenen oran (tanimda olcu yoksa)
        return "rate_add"
    if "dahil" in fold(str(a.get("label") or "")) and _yes(v) is not None:
        return "included"
    if a.get("type") == "number":
        v = str(a.get("value") or "")
        if v.endswith((" TL", " ₺", " TRY", " lira")):
            return "money"
        if v.endswith("%"):
            return "rate_add"
    return None


def spec_of(kind: str | None, constraints: dict) -> dict:
    """Belgenin adi ve olculer: isin kaydi (doc_spec, 062) > islemin tanimi."""
    a = actions.get(kind)
    spec = dict(constraints.get("doc_spec") or {})
    measures = {s["id"]: s["measure"] for s in (a.steps if a else ()) if s.get("measure")}
    measures.update(spec.get("measures") or {})
    return {"name": spec.get("name") or (a.doc if a else None), "measures": measures,
            "risk": a.risk if a else "normal"}


def compose(constraints: dict, spec: dict) -> tuple[list[dict], list[dict], bool]:
    """Cevaplardan belge alanlari ve hesap kalemleri. Hesaba giren cevap alan olarak tekrar yazilmaz."""
    fields, amounts, included = [], [], False
    measures = spec.get("measures") or {}
    answers = constraints.get("answers", [])
    rest = [a for a in answers if not a.get("decides")] or answers
    for a in rest:
        value = a.get("value")
        if value in _SKIP or str(value).startswith("Diğer: -"):
            continue
        label = label_of(a.get("label"))
        m = _measure_of(a, measures)
        if m in CALC:
            raw = a.get("raw") if a.get("type") == "number" else value
            n = parse_number(raw)
            if n is not None and len(amounts) < 8:
                amounts.append({"label": label, "m": m, "v": n})
                # tek secenekte oran ve "dahil mi" birlikte ("KDV %20 dahil"): dahil bilgisi de alinir
                f = fold(str(value))
                if m == "rate_add" and ("dahil" in f or "haric" in f):
                    included = "dahil" in f and "haric" not in f
                continue
        elif m == "included":
            yes = _yes(str(value))
            if yes is not None:
                included = yes
                fields.append({"label": label[:80], "value": "Evet" if yes else "Hayır"})
                continue
        text = str(value)
        if (d := _ISO.match(text)) and (m == "date" or a.get("type") in ("date", "date_range")):
            text = f"{d[3]}.{d[2]}.{d[1]}"
        if len(fields) < 12:
            fields.append({"label": label[:80], "value": text[:300]})
    return fields, amounts, included


def title_of(spec: dict, fallback: str) -> str:
    name = " ".join(str(spec.get("name") or "").split())
    return (name or fallback or "Belge")[:80]


async def issue(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict, kind: str,
                fallback_title: str) -> dict:
    """Belgeyi kes (ayni is icin ikinci cagri ilk belgeyi dondurur) ve okuma baglantisi ac."""
    spec = spec_of(kind, constraints)
    fields, amounts, included = compose(constraints, spec)
    note = LEGAL_NOTE if spec["risk"] in ("money", "legal") else None
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.doc_issue(%s, %s, %s, %s, %s, %s, %s) AS id",
                                     (intent["id"], kind, title_of(spec, fallback_title), Jsonb(fields),
                                      Jsonb(amounts), included, note))
            doc_id = (await cur.fetchone())["id"]
    except (errors.InvalidParameterValue, errors.RaiseException) as e:
        raise DocError(str(e).split("\n")[0][:200]) from e
    token = secrets.token_urlsafe(24)
    await conn.execute("SELECT core.doc_link(%s, %s)", (doc_id, token_hash(token)))
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'system','app','internal','document_issued',%s)""",
        (owner_id, intent["id"], Jsonb({"document_id": str(doc_id), "action": kind})))
    d = await get(conn, doc_id)
    return {**d, "url": link_url(token)}


def view(r: dict) -> dict:
    """Belgenin gosterimi (sahip ve baglanti ayni bicimi gorur)."""
    calc = [{"label": c["label"], **({"amount": tl(c["kurus"])} if "kurus" in c else {}),
             **({"qty": c["qty"]} if "qty" in c else {}), **({"sum": True} if c.get("sum") else {})}
            for c in r.get("calc") or []]
    made = r["created_at"].astimezone(TZ)
    out = {"title": r["title"], "number": number_of(r["year"], r["seq"]), "fields": r["fields"], "calc": calc,
           "total": tl(r["total_kurus"]), "total_kurus": r["total_kurus"], "note": r.get("note"),
           "date": made.strftime("%d.%m.%Y"), "voided": r.get("voided_at") is not None}
    out["share_text"] = share_text(out)
    return out


def share_text(d: dict) -> str:
    lines = [f"{d['title']} · No {d['number']} · {d['date']}"]
    lines += [f"{f['label']}: {f['value']}" for f in d["fields"]]
    lines += [f"{c['label']}: {c.get('amount') or c.get('qty')}" for c in d["calc"]
              if c.get("amount") or c.get("qty")]
    if d.get("voided"):
        lines.append("İPTAL EDİLDİ")
    return "\n".join(lines)[:1500]


async def get(conn: AsyncConnection, doc_id: UUID) -> dict:
    cur = await conn.execute("SELECT * FROM core.documents WHERE id = %s", (doc_id,))
    r = await cur.fetchone()
    if r is None:
        raise DocError("Belge bulunamadı.", 404)
    return {"id": str(r["id"]), "intent_id": str(r["intent_id"]) if r["intent_id"] else None,
            "linked": r["token_hash"] is not None, "void_reason": r["void_reason"], **view(r)}


async def overview(conn: AsyncConnection, owner_id: UUID) -> dict:
    cur = await conn.execute(
        "SELECT * FROM core.documents WHERE owner_id = %s ORDER BY created_at DESC LIMIT 200", (owner_id,))
    rows = await cur.fetchall()
    return {"documents": [{"id": str(r["id"]), "intent_id": str(r["intent_id"]) if r["intent_id"] else None,
                           "linked": r["token_hash"] is not None, **view(r)} for r in rows]}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel ve araclar: belgesi olan kisi 'Belgelerim'i gorur."""
    cur = await conn.execute(
        """SELECT count(*) AS n, count(*) FILTER (WHERE created_at > now() - interval '30 days') AS recent
             FROM core.documents WHERE owner_id = %s""", (owner_id,))
    r = await cur.fetchone()
    return {"count": r["n"], "recent": r["recent"]} if r and r["n"] else None


async def void(conn: AsyncConnection, doc_id: UUID, reason: str | None) -> dict:
    try:
        await conn.execute("SELECT core.doc_void(%s, %s)", (doc_id, reason))
    except errors.NoDataFound as e:
        raise DocError("Belge bulunamadı.", 404) from e
    except (errors.InvalidParameterValue, errors.RaiseException) as e:
        raise DocError(str(e).split("\n")[0][:200]) from e
    return await get(conn, doc_id)


async def relink(conn: AsyncConnection, doc_id: UUID) -> dict:
    """Yeni okuma baglantisi; eskisi gecersiz olur."""
    token = secrets.token_urlsafe(24)
    try:
        await conn.execute("SELECT core.doc_link(%s, %s)", (doc_id, token_hash(token)))
    except errors.NoDataFound as e:
        raise DocError("Belge bulunamadı.", 404) from e
    return {**await get(conn, doc_id), "url": link_url(token)}


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise DocError("Belge bulunamadı.", 404)
    cur = await conn.execute("SELECT * FROM core.doc_peek(%s)", (token_hash(token),))
    r = await cur.fetchone()
    if r is None:
        raise DocError("Belge bulunamadı ya da bağlantı yenilendi.", 404)
    return view(r)
