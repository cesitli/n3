"""Onayli hafiza (Anayasa 6.5, 8.4): tekrar eden bilgiler oneri olur, yalniz kullanici onaylarsa hatirlanir.

- Kullanici ayni rolde iki ayri iste ayni cevabi verdiyse (or. "3+1", "Samsun / Terme") cekirdek bunu
  'proposed' hafiza olarak onerir. Model hafiza yazmaz (Anayasa 1.1).
- Panelde "Doğru, hatırla" -> 'active'; "Hayır" -> 'archived' (bir daha onerilmez); "Unut" -> silinir.
- Yalniz 'active' hafiza sonraki taleplerde modele "hatirlananlar" olarak gider; ayni soru tekrar sorulmaz.
- Serbest metin, ozel nitelikli isler ve tarih gibi gecici cevaplar hafizaya alinmaz.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

MIN_REPEAT = 2  # ayni cevap en az bu kadar ayri iste verildiyse oneri olur
PLACE_LABEL = "Konum"

# Kalici bilgi sayilmayan cevaplar (zaman, kacis, evet/hayir)
_SKIP_TYPES = {"date", "date_range", "slot_picker", "photo_upload", "text", "confirm"}
_STOP = set("""bilmiyorum geçildi gecildi evet hayır hayir yok var hemen acil bugün bugun yarın yarin esnek
farketmez önemli onemli""".split())  # noqa: SIM905
_STOP_PHRASES = ("fark etmez", "bu hafta", "gelecek hafta", "bu ay", "diğer", "en kısa", "farketmez", "önemli değil")


def _norm(v: object) -> str:
    return " ".join(str(v).replace("İ", "i").replace("I", "ı").casefold().split())


def place_text(raw: dict) -> str:
    city, district = str(raw.get("area_id") or "").strip(), str(raw.get("district") or "").strip()
    return f"{city} / {district}" if district else city


def fact_of(a: dict) -> tuple[str, str] | None:
    """Bir cevaptan hatirlanabilir bilgi: (etiket, deger) ya da None."""
    if a.get("free_text") or not a.get("shared") or a.get("type") in _SKIP_TYPES:
        return None
    raw = a.get("raw")
    if isinstance(raw, dict) and raw.get("area_id"):  # konum: yaricap degil, yer hatirlanir
        return PLACE_LABEL, place_text(raw)
    value = str(a.get("value") or "").strip()
    n = _norm(value)
    if len(n) < 2 or len(n) > 80 or n in _STOP or any(p in n for p in _STOP_PHRASES):
        return None
    return str(a.get("label") or "Bilgi").strip()[:80], value


def _value_key(content: str) -> str:
    return _norm(content.split(": ", 1)[-1])


async def learn(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent_id: UUID,
                constraints: dict) -> list[str]:
    """Bu isin cevaplarindan, ayni roldeki baska islerde de verilmis olanlari hafiza onerisi yapar."""
    if role_edge_id is None or constraints.get("sensitive_flag"):
        return []
    facts = {}
    for a in constraints.get("answers", []) or []:
        f = fact_of(a)
        if f:
            facts.setdefault(_norm(f[1]), f)
    if not facts:
        return []

    cur = await conn.execute(
        """SELECT constraints -> 'answers' AS answers FROM core.intents
            WHERE owner_id = %s AND role_edge_id = %s AND id <> %s
              AND coalesce((constraints ->> 'sensitive_flag')::boolean, false) = false
            ORDER BY updated_at DESC LIMIT 100""",
        (owner_id, role_edge_id, intent_id),
    )
    seen: dict[str, int] = {}
    for r in await cur.fetchall():
        keys = {_norm(f[1]) for f in map(fact_of, r["answers"] or []) if f}
        for k in keys & facts.keys():
            seen[k] = seen.get(k, 0) + 1

    cur = await conn.execute(
        "SELECT id, status, content, evidence_n FROM core.memories WHERE owner_id = %s AND role_edge_id = %s",
        (owner_id, role_edge_id),
    )
    existing = {_value_key(m["content"]): m for m in await cur.fetchall()}

    proposed = []
    for k, (label, value) in facts.items():
        n = seen.get(k, 0) + 1
        if n < MIN_REPEAT:
            continue
        m = existing.get(k)
        if m is not None:
            if m["status"] != "archived" and n > m["evidence_n"]:  # 'Hayir' denmisse bir daha onerilmez
                await conn.execute("UPDATE core.memories SET evidence_n = %s WHERE id = %s AND owner_id = %s",
                                   (n, m["id"], owner_id))
            continue
        content = f"{label}: {value}"[:300]
        await conn.execute(
            """INSERT INTO core.memories (owner_id, role_edge_id, source_intent_id, memory_type, status, content,
                                          importance, evidence_n)
               VALUES (%s,%s,%s,'fact','proposed',%s,0.50,%s)""",
            (owner_id, role_edge_id, intent_id, content, n),
        )
        proposed.append(content)
    if proposed:
        await conn.execute(
            """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,%s,'system','app','internal','memory_proposed',%s)""",
            (owner_id, intent_id, Jsonb({"count": len(proposed)})),
        )
    return proposed


async def recall(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, limit: int = 10) -> list[str]:
    """Kullanicinin onayladigi (active) bilgiler; modele 'hatirlananlar' olarak gider."""
    if role_edge_id is None:
        return []
    cur = await conn.execute(
        """SELECT content FROM core.memories
            WHERE owner_id = %s AND role_edge_id = %s AND status = 'active'
              AND (expires_at IS NULL OR expires_at > now())
            ORDER BY importance DESC, evidence_n DESC, updated_at DESC LIMIT %s""",
        (owner_id, role_edge_id, limit),
    )
    return [r["content"] for r in await cur.fetchall()]


def place_from(memories: list[str]) -> dict | None:
    """Onayli hafizadaki konum ("Konum: Samsun / Terme") -> location on-dolgu."""
    for m in memories:
        label, _, value = m.partition(": ")
        if label == PLACE_LABEL and value:
            city, _, district = value.partition(" / ")
            return {"area_id": city.strip(), **({"district": district.strip()} if district.strip() else {})}
    return None


async def decide(conn: AsyncConnection, owner_id: UUID, memory_id: UUID, accept: bool) -> bool:
    """Oneriye karar: kabul -> active; ret -> archived (panelde gorunmez, bir daha onerilmez).
    Tamamen silmek icin forget (Unut) kullanilir."""
    if accept:
        cur = await conn.execute(
            """UPDATE core.memories SET status = 'active', importance = greatest(importance, 0.80)
                WHERE id = %s AND owner_id = %s RETURNING id""", (memory_id, owner_id))
    else:
        cur = await conn.execute(
            "UPDATE core.memories SET status = 'archived' WHERE id = %s AND owner_id = %s RETURNING id",
            (memory_id, owner_id))
    if not await cur.fetchone():
        return False
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound',%s,'{}'::jsonb)""",
        (owner_id, "memory_confirmed" if accept else "memory_rejected"),
    )
    return True
