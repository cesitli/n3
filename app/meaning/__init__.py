"""Anlamla eslestirme (124): vektor aday bulur, N3 denklemi suzer, model adayi bir kez okur, karar kayda gecer.

Surec: suren isin anlami karsi taraftaki yayindaki kayitlarla karsilastirilir (rol ve taraf: denklem; il: once orasi).
Vektor her zaman bir seyler getirir, uyani olmasa da; bu yuzden aday tek basina gosterilmez. Model adaylara bir kez bakar
(Anayasa 1.1), karari core.job_matches'ta durur ve oneriler onu okur (match.suggestions). Kaydin ya da isin metni
degismedikce ayni soru bir daha sorulmaz; yeni gelen kayit icin yalniz o sorulur. Ekran hicbir zaman modeli beklemez.

Isler arasinda arama yapilmaz: arama her zaman isten, herkese acik kayitlara dogrudur (Anayasa 2.5).
"""
from __future__ import annotations

import hashlib
import json
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import actions, catalog
from app.agent import prompts
from app.llm.client import call_json
from app.llm.redact import redact
from app.meaning import news

HERE, FAR = 8, 6           # isin ilinden ve baska yerlerden aday
ASK = 12                   # modele bir kerede sorulan aday
BODY = 2000                # adayin modele giden metni: ozellikleri ve aciklamasinin tamami (127)
NEED = 1200                # isin kendi cumlesi


class Down(Exception):
    """Model cevap vermedi: karar yok, is sonra yeniden denenir."""


def _hash(*parts: str) -> str:
    return hashlib.md5("|".join(parts).encode()).hexdigest()[:16]


def job_text(r: dict) -> str:
    """Isin anlami: modelin cumleden okudugu nesne ve eylem, sonra kisinin kendi cumlesi (maskelenmis)."""
    from app.agent.match import _first, _topic_of

    c = r["constraints"] or {}
    m = c.get("matrix") or {}
    t = catalog.get(c.get("type"))
    head = " ".join(str(x) for x in (m.get("object") or (t.label if t else None) or _topic_of(r), m.get("action")) if x)
    said = redact((c.get("first_message") or r["goal_summary"] or "").strip()) or _first(r)
    return redact(f"{head}: {said}")[:NEED]


async def candidates(conn: AsyncConnection, r: dict, vec: str, model: str) -> list[dict]:
    """Karsi taraftaki adaylar: anlamca yakin olanlar (once isin ili) ve bugunku harf benzerliginin bulduklari."""
    from app.agent import match

    side = "supply" if match.job_side(r) == "demand" else "demand"
    city = (match._area(r["constraints"] or {}) or {}).get("city")
    cur = await conn.execute("SELECT id FROM core.listing_near(%s::extensions.halfvec, %s, %s, %s, %s) ORDER BY here DESC, dist",
                             (vec, model, side, city, HERE))
    near = [x["id"] for x in await cur.fetchall()]
    near = near[:HERE + FAR]
    ids = list(dict.fromkeys([*near, *(x["id"] for x in await match.alike(conn, r, HERE) if (x["attributes"] or {}).get("side") == side)]))
    cur = await conn.execute(
        """SELECT n.id, n.name, n.attributes, core.listing_meaning(n.name, n.attributes) AS body,
                  coalesce(n.attributes #>> '{area,city}', n.attributes #>> '{place,city}') AS city
             FROM core.nodes n WHERE n.id = ANY(%s)""", (ids,))
    rows = {x["id"]: x for x in await cur.fetchall()}
    return [rows[i] for i in ids if i in rows]


async def judge(conn: AsyncConnection, owner_id: UUID, r: dict, found: list[dict]) -> set[int]:
    """Model hangi adaylarin bu isi gercekten sonuclandirabilecegini soyler (sira numaralari). Yalniz herkese acik metin gider."""
    from app.agent import match

    c = r["constraints"] or {}
    a = actions.get(c.get("route") or r["kind"])
    data, err = await call_json(
        conn, owner_id=owner_id, intent_id=r["id"], purpose="match", prompt_version=prompts.MATCH_VERSION, system=prompts.MATCH_SYSTEM,
        user=json.dumps({"is": {"metin": job_text(r), "islem": a.label if a else None, "kisi": "sunuyor" if match.job_side(r) == "supply" else "ariyor",
                                "yer": (match._area(c) or {}).get("city")},
                         "kayitlar": [{"no": i + 1, "metin": redact(x["body"])[:BODY], "yer": x["city"]} for i, x in enumerate(found)]}, ensure_ascii=False))
    got = (data or {}).get("uyan")
    if not isinstance(got, list):
        raise Down(err or "bicim")
    return {n - 1 for n in got if type(n) is int and 0 < n <= len(found)}


async def check(conn: AsyncConnection, owner_id: UUID, r: dict, encode, model: str) -> int:
    """Isin karsiligini arar, yeni adaylari modele okutur. Donus: yeni karar sayisi. encode: metin -> vektor (halfvec yazimi)."""
    from app.agent import match

    iid = r["id"]
    c = r["constraints"] or {}
    if c.get("sensitive_flag") or r["role_sensitive"] or not match.searchable(r):      # karsiligi aranmaz; is degisirse yeniden bakilir
        await _checked(conn, iid, None, model, None)
        return 0
    text = job_text(r)
    h = _hash(text, match.job_side(r), str((match._area(c) or {}).get("city")))
    old = await (await conn.execute("SELECT text_hash, model, embedding::text AS vec FROM core.job_meaning WHERE intent_id = %s", (iid,))).fetchone()
    vec = old["vec"] if old and (old["text_hash"], old["model"]) == (h, model) and old["vec"] else await encode(text)
    if old and old["text_hash"] and old["text_hash"] != h:                             # is degisti: eski kararlar gecersiz
        await conn.execute("DELETE FROM core.job_matches WHERE intent_id = %s", (iid,))
    found = await candidates(conn, r, vec, model)
    cur = await conn.execute("SELECT listing_id, text_hash FROM core.job_matches WHERE intent_id = %s", (iid,))
    known = {(x["listing_id"], x["text_hash"]) for x in await cur.fetchall()}
    new = [(x, k) for x in found if (x["id"], k := _hash(h, x["body"])) not in known][:ASK]
    await _checked(conn, iid, h, model, vec)
    if new:
        fits = await judge(conn, owner_id, r, [x for x, _ in new])
        for i, (x, k) in enumerate(new):
            await conn.execute(
                """INSERT INTO core.job_matches (intent_id, listing_id, owner_id, fits, text_hash)
                   SELECT %s, n.id, %s, %s, %s FROM core.nodes n JOIN core.intents i ON i.id = %s WHERE n.id = %s
                   ON CONFLICT (intent_id, listing_id) DO UPDATE SET fits = excluded.fits, text_hash = excluded.text_hash, created_at = now()""",
                (iid, owner_id, i in fits, k, iid, x["id"]))
        await news.add(conn, iid, [x["id"] for i, (x, _) in enumerate(new) if i in fits])      # isten sonra gelen: kisiye haber
    return len(new)


async def _checked(conn: AsyncConnection, intent_id: UUID, h: str | None, model: str, vec: str | None) -> None:
    """Sonraki tarama: yeni iste 15 dakika sonra, durdukca seyrekleserek en gec gunde bir. Karsiligi aranmayan is degisene kadar durur."""
    await conn.execute(
        """UPDATE core.job_meaning m SET text_hash = %(h)s, model = %(m)s, embedding = %(v)s::extensions.halfvec, checked_at = now(),
                  due_at = CASE WHEN %(v)s::text IS NULL THEN 'infinity' ELSE now() + greatest(interval '15 minutes', least(interval '1 day', (now() - i.updated_at) / 10)) END
             FROM core.intents i WHERE i.id = m.intent_id AND m.intent_id = %(id)s""", {"h": h, "m": model, "v": vec, "id": intent_id})


async def later(conn: AsyncConnection, intent_id: UUID, minutes: int) -> None:
    await conn.execute("UPDATE core.job_meaning SET due_at = now() + make_interval(mins => %s) WHERE intent_id = %s", (minutes, intent_id))


async def verdicts(conn: AsyncConnection, intent_id: UUID) -> dict[UUID, bool]:
    """Bu is icin verilmis kararlar (124 kurulmamissa ya da gorev calismiyorsa bos)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT listing_id, fits FROM core.job_matches WHERE intent_id = %s ORDER BY created_at DESC LIMIT 500", (intent_id,))
            return {x["listing_id"]: x["fits"] for x in await cur.fetchall()}
    except (errors.UndefinedTable, errors.InsufficientPrivilege):
        return {}
