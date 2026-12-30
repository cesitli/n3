"""Dinamik roller (Anayasa 1.2: dinamik olan veridir; 6.1: yeni oneri 'proposed' baslar).

Kodda rol listesi yoktur. Rol, kullaniciya ait bir `role` dugumu ve kullanicidan ona giden
`holds_role` kenaridir. Adini model (veya hassas parcalarda kural) onerir; cekirdek adi normalize eder,
kullanicinin var olan rolleriyle eslestirir, yoksa 'proposed' olarak acar. Rol izolasyonu (2.3):
her is kendi rol kenarina baglanir.
"""
from __future__ import annotations

import re
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

PERSONAL = "personal"
PERSONAL_LABEL = "Kişisel"
_TR = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosucgiosuaiu")
_ALIASES = {"kisisel": PERSONAL, "sahsi": PERSONAL, "bireysel": PERSONAL, "ozel": PERSONAL}


def slugify(label: str) -> str:
    """Rol adi -> anahtar (^[a-z][a-z0-9_]{1,39}$). 'Meclis üyeliği' -> 'meclis_uyeligi'."""
    s = (label or "").strip().translate(_TR).lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:40]
    if not s:
        return PERSONAL
    if not s[0].isalpha():
        s = ("r_" + s)[:40]
    if len(s) < 2:
        s = (s + "_rol")[:40]
    return _ALIASES.get(s, s)


def clean_label(label: str) -> str:
    t = " ".join((label or "").split())[:40]
    return (t[:1].upper() + t[1:]) if t else PERSONAL_LABEL


def display(name: str | None, label: str | None) -> str:
    if not name or name == PERSONAL:
        return PERSONAL_LABEL
    return (label or name)[:40]


async def user_roles(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Kullanicinin rolleri. Meslek kolu bagi (037) varsa `occupation` {key, label, code, sector_key,
    sector_label}; beyan edilen resmi belgeler (050) `qualifications` [{key, label, code, level, sector,
    mandatory}]. Sozlukte artik etkin olmayan baglar gorunmez (bag silinmez, liste yenilenince geri gelir)."""
    cur = await conn.execute(
        """SELECT e.id AS edge_id, e.status, r.name, r.attributes ->> 'label' AS label,
                  coalesce((r.attributes ->> 'sensitive')::boolean, false) AS sensitive,
                  o.name AS occ_key, o.attributes ->> 'label' AS occ_label, o.attributes ->> 'code' AS occ_code,
                  s.name AS sec_key, s.attributes ->> 'label' AS sec_label,
                  (SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                            'key', q.name, 'label', q.attributes ->> 'label', 'code', q.attributes ->> 'code',
                            'level', q.attributes -> 'level', 'sector', q.attributes ->> 'sector',
                            'mandatory', q.attributes ->> 'mandatory')) ORDER BY q.attributes ->> 'label'), '[]')
                     FROM core.nodes q
                    WHERE q.owner_id IS NULL AND q.kind = 'qualification' AND q.status = 'active'
                      AND coalesce(r.attributes -> 'qualifications', '[]') ? q.name) AS quals
             FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
             LEFT JOIN core.nodes o ON o.owner_id IS NULL AND o.kind = 'occupation' AND o.status = 'active'
                                   AND o.name = r.attributes ->> 'occupation'
             LEFT JOIN core.nodes s ON s.owner_id IS NULL AND s.kind = 'sector'
                                   AND s.name = o.attributes #>> '{parents,0}'
            WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role'
              AND e.status IN ('active','proposed') AND r.kind = 'role'
            ORDER BY e.created_at""",
        (owner_id, owner_id),
    )
    out = []
    for r in await cur.fetchall():
        occ = None
        if r["occ_key"]:
            occ = {"key": r["occ_key"], "label": r["occ_label"], "code": r["occ_code"],
                   "sector_key": r["sec_key"], "sector_label": r["sec_label"]}
        out.append({"edge_id": r["edge_id"], "status": r["status"], "name": r["name"],
                    "label": display(r["name"], r["label"]), "sensitive": r["sensitive"], "occupation": occ,
                    "qualifications": r["quals"] or []})
    return out


def occupation_allowed(role: dict) -> bool:
    """Meslek kolu baglanabilir mi: Kisisel ve hassas (yalniz baglantiyla acilan) roller baglanmaz."""
    return role["name"] != PERSONAL and not role["sensitive"]


def role_context(role: dict) -> dict:
    """Gereksinim setleri icin baglam (029, profile.requirements_for): rol, meslek kolu, sektor."""
    ctx = {"role": role["name"]}
    if occ := role.get("occupation"):
        ctx["occupation"] = occ["key"]
        if occ.get("sector_key"):
            ctx["sector"] = occ["sector_key"]
    return ctx


async def _my_role(conn: AsyncConnection, owner_id: UUID, key: str) -> dict:
    for r in await user_roles(conn, owner_id):
        if r["name"] == key:
            return r
    raise LookupError("rol bulunamadı")


async def occupation_choices(conn: AsyncConnection, owner_id: UUID, key: str, sector: str | None = None) -> dict:
    """Rolun meslek kolu secimi icin secenekler. Model cagrisi yok: oneriler rol adindan sozluk benzerligiyle
    (core.occupation_suggest), tam liste sektor sektor (resmi sozluk). Kullanici secer; hicbir sey yazilmaz."""
    role = await _my_role(conn, owner_id, key)
    if not occupation_allowed(role):
        raise ValueError("Bu role meslek kolu bağlanmaz.")
    out: dict = {"key": role["name"], "label": role["label"], "occupation": role["occupation"]}
    if sector:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", sector):
            raise ValueError("geçersiz sektör")
        cur = await conn.execute(
            """SELECT o.name AS key, o.attributes ->> 'label' AS label, o.attributes ->> 'code' AS code
                 FROM core.nodes o
                WHERE o.owner_id IS NULL AND o.kind = 'occupation' AND o.status = 'active'
                  AND o.attributes -> 'parents' ? %s
                ORDER BY o.attributes ->> 'label'""",
            (sector,),
        )
        out["sector"] = sector
        out["occupations"] = await cur.fetchall()
        return out
    cur = await conn.execute(
        "SELECT key, label, code, sector_key, sector_label FROM core.occupation_suggest(%s, 5)", (role["label"],))
    out["suggestions"] = await cur.fetchall()
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'sector' AND status = 'active'
            ORDER BY attributes ->> 'code', name""")
    out["sectors"] = await cur.fetchall()
    return out


async def set_occupation(conn: AsyncConnection, owner_id: UUID, key: str, occupation: str | None) -> dict:
    """Rolun meslek kolunu kullanici secer ya da kaldirir (None). Dogrulama ve olay cekirdekte (037)."""
    from psycopg import errors

    role = await _my_role(conn, owner_id, key)
    if not occupation_allowed(role):
        raise ValueError("Bu role meslek kolu bağlanmaz.")
    if occupation is not None and not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", occupation):
        raise ValueError("geçersiz meslek kolu")
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.role_set_occupation(%s, %s) AS r", (key, occupation))
            row = await cur.fetchone()
    except errors.NoDataFound as e:
        raise LookupError("meslek kolu bulunamadı") from e
    return row["r"]


async def role_edge(conn: AsyncConnection, owner_id: UUID, key: str, personal_edge: UUID | None) -> UUID | None:
    """Kullanicinin secili rolunun kenari (anahtarla). Kisisel: kisisel kenar. Kullanicida olmayan rol: None.
    Onerilmis rolu secmek onu kullanmaktir; hassas rol yalniz rizayla acilinca kullanilir."""
    if key == PERSONAL:
        return personal_edge
    for r in await user_roles(conn, owner_id):
        if r["name"] == key and (r["status"] == "active" or not r["sensitive"]):
            return r["edge_id"]
    return None


async def targets(conn: AsyncConnection, owner_id: UUID, now: UUID | None) -> list[dict]:
    """Bir isin tasinabilecegi roller: kisinin simdiki disindaki, hassas olmayan rolleri (rolu yazmayan is Kisisel'dir)."""
    return [r for r in await user_roles(conn, owner_id) if r["edge_id"] != now and not r["sensitive"] and (now or r["name"] != "personal")]


async def model_safe_role_labels(conn: AsyncConnection, owner_id: UUID) -> list[str]:
    """Modele verilebilecek rol adlari. Hassas roller (or. siyasi gorev) rizayla acilir; aktarim dayanagi
    yoksa modele gonderilmez (8.2)."""
    from app.llm.transfer import special_data_allowed

    ok = special_data_allowed()
    return [r["label"] for r in await user_roles(conn, owner_id) if ok or not r["sensitive"]][:20]


async def resolve_role(conn: AsyncConnection, owner_id: UUID, label: str, *, personal_edge: UUID | None,
                       sensitive: bool = False, status: str = "proposed") -> dict:
    """Ada gore rol kenari: var olani kullanir, yoksa kullaniciya ait yeni rol dugumu + kenar acar.
    Donus: {edge_id, key, label, status}."""
    key = slugify(label)
    if key == PERSONAL and personal_edge is not None:
        return {"edge_id": personal_edge, "key": PERSONAL, "label": PERSONAL_LABEL, "status": "active"}
    nice = clean_label(label)
    cur = await conn.execute(
        """SELECT e.id AS edge_id, e.status, r.name, r.attributes ->> 'label' AS label
             FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
            WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role' AND r.kind = 'role'
              AND e.status <> 'revoked'
              AND (r.name = %s OR lower(r.attributes ->> 'label') = lower(%s))
            ORDER BY e.created_at LIMIT 1""",
        (owner_id, owner_id, key, nice),
    )
    row = await cur.fetchone()
    if row:
        return {"edge_id": row["edge_id"], "key": row["name"], "label": display(row["name"], row["label"]),
                "status": row["status"]}
    cur = await conn.execute(
        """INSERT INTO core.nodes (owner_id, kind, name, attributes, source)
           VALUES (%s,'role',%s,%s,'proposed_by_agent') RETURNING id""",
        (owner_id, key, Jsonb({"label": nice, "sensitive": sensitive})),
    )
    node = await cur.fetchone()
    cur = await conn.execute(
        """INSERT INTO core.edges (owner_id, source_id, target_id, role, status)
           VALUES (%s,%s,%s,'holds_role',%s) RETURNING id""",
        (owner_id, owner_id, node["id"], status),
    )
    edge = await cur.fetchone()
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'agent','app','internal','role_proposed',%s)""",
        (owner_id, Jsonb({"key": key, "sensitive": sensitive, "status": status})),
    )
    return {"edge_id": edge["id"], "key": key, "label": nice, "status": status}


async def set_role(conn: AsyncConnection, owner_id: UUID, key: str, accept: bool) -> None:
    """Rol onerisini kabul/ret. Ret: kenar iptal, o roldeki acik isler kapanir."""
    if key == PERSONAL or not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", key or ""):
        raise ValueError("geçersiz rol")
    cur = await conn.execute(
        """SELECT e.id FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
            WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role' AND r.kind = 'role'
              AND r.name = %s AND e.status <> 'revoked'""",
        (owner_id, owner_id, key),
    )
    rows = await cur.fetchall()
    if not rows:
        raise LookupError("rol bulunamadı")
    for r in rows:
        await conn.execute("UPDATE core.edges SET status = %s WHERE id = %s AND owner_id = %s",
                           ("active" if accept else "revoked", r["id"], owner_id))
        if not accept:
            await conn.execute(
                """UPDATE core.intents SET state = 'cancelled' WHERE owner_id = %s AND role_edge_id = %s
                     AND state NOT IN ('closed','failed','expired','cancelled')""",
                (owner_id, r["id"]),
            )


QUAL_MAX = 10


async def qualification_choices(conn: AsyncConnection, owner_id: UUID, key: str,
                                sector: str | None = None) -> dict:
    """Rolun belge secimi icin secenekler (050). Model cagrisi yok: oneriler rol adindan ve meslek kolundan sozluk
    benzerligiyle (core.qualification_suggest), tam liste sektor sektor (resmi sozluk).
    Kullanici secer; hicbir sey yazilmaz."""
    role = await _my_role(conn, owner_id, key)
    if not occupation_allowed(role):
        raise ValueError("Bu role belge bağlanmaz.")
    out: dict = {"key": role["name"], "label": role["label"], "qualifications": role["qualifications"],
                 "max": QUAL_MAX}
    cols = "key, label, code, level, sector, mandatory"
    if sector is not None:
        sector = " ".join(sector.split())
        if not 1 <= len(sector) <= 80:
            raise ValueError("geçersiz sektör")
        cur = await conn.execute(
            """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'code' AS code,
                      (attributes ->> 'level')::integer AS level, attributes ->> 'sector' AS sector,
                      attributes ->> 'mandatory' AS mandatory
                 FROM core.nodes
                WHERE owner_id IS NULL AND kind = 'qualification' AND status = 'active' AND attributes ->> 'sector' = %s
                ORDER BY attributes ->> 'label', (attributes ->> 'level')::integer""",
            (sector,),
        )
        out["sector"] = sector
        out["items"] = await cur.fetchall()
        return out
    seen: dict[str, dict] = {}
    texts = [role["label"]] + ([role["occupation"]["label"]] if role.get("occupation") else [])
    for t in texts:
        cur = await conn.execute(f"SELECT {cols} FROM core.qualification_suggest(%s, 8)", (t,))
        for r in await cur.fetchall():
            seen.setdefault(r["key"], r)
    out["suggestions"] = list(seen.values())[:12]
    cur = await conn.execute(
        """SELECT attributes ->> 'sector' AS label, count(*)::integer AS n FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'qualification' AND status = 'active' AND attributes ? 'sector'
            GROUP BY 1 ORDER BY 1""")
    out["sectors"] = await cur.fetchall()
    return out


async def set_qualifications(conn: AsyncConnection, owner_id: UUID, key: str, keys: list[str]) -> dict:
    """Rolun belgelerini kullanici secer (bos liste: kaldirir). Bu bir beyandir; denetim ve olay cekirdekte (050)."""
    from psycopg import errors

    role = await _my_role(conn, owner_id, key)
    if not occupation_allowed(role):
        raise ValueError("Bu role belge bağlanmaz.")
    keys = list(dict.fromkeys(keys))
    if len(keys) > QUAL_MAX or any(not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", k) for k in keys):
        raise ValueError(f"En çok {QUAL_MAX} belge seçebilirsin.")
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.role_set_qualifications(%s, %s) AS r", (key, keys))
            row = await cur.fetchone()
    except errors.NoDataFound as e:
        raise LookupError("belge bulunamadı") from e
    return row["r"]
