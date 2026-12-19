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
    cur = await conn.execute(
        """SELECT e.id AS edge_id, e.status, r.name, r.attributes ->> 'label' AS label,
                  coalesce((r.attributes ->> 'sensitive')::boolean, false) AS sensitive
             FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
            WHERE e.owner_id = %s AND e.source_id = %s AND e.role = 'holds_role'
              AND e.status IN ('active','proposed') AND r.kind = 'role'
            ORDER BY e.created_at""",
        (owner_id, owner_id),
    )
    return [{**r, "label": display(r["name"], r["label"])} for r in await cur.fetchall()]


async def role_edge(conn: AsyncConnection, owner_id: UUID, key: str, personal_edge: UUID | None) -> UUID | None:
    """Kullanicinin secili rolunun kenari (anahtarla). Kisisel: kisisel kenar. Kullanicida olmayan rol: None."""
    if key == PERSONAL:
        return personal_edge
    for r in await user_roles(conn, owner_id):
        if r["name"] == key and r["status"] == "active":
            return r["edge_id"]
    return None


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
