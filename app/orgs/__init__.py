"""Tuzel kisilik: kurum kurma, uyelik ve "X adina calis" (039; tasarim belgesi: Aktor turu ve tuzel kisilik).

Isletme, kooperatif, dernek ve kurum bir `org` dugumudur ve kendi verisinin sahibidir (owner_id = org). Kisi
org'a uyelikle baglanir; rolleri (sahip, ortak, yonetici, calisan, muhasebeci, uye) ve kurum turleri sozluktedir
(db/seed/actors.json), kodda degildir.

"Hesap degistir": rolu act_as olan uye org adina calisir. Oturum kisinindir; secilen org bir cerezde durur ve her
istekte cekirdekte yeniden denetlenir (core.org_can_act). Gecerliyse istek org'un kapsaminda calisir
(app.owner_id = org) ve isi yapan kisi app.actor_id'ye yazilir (olaylara kendiliginden duser). Model uyelik
veremez: kurma, davet, kabul, cikarma ve ayrilma yalniz kisinin dokunusuyla.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.config import get_settings

COOKIE = "n3_as"   # secilen kurum (yalniz kimlik; yetki her istekte cekirdekte denetlenir)


class OrgIn(BaseModel):
    type: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    name: Annotated[str, Field(min_length=2, max_length=120)]
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return " ".join(v.split())


class OrgInviteIn(BaseModel):
    role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    label: Annotated[str, Field(min_length=1, max_length=40)]
    access_days: Literal[30, 90, 365] | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return " ".join(v.split())


_MESSAGES = {
    "kurumu kisi kendi adina kurar": ("Kurumu kendi hesabından kurarsın; önce kendi hesabına dön.", 403),
    "kurum turu gecersiz": ("Bu kurum türü seçilemez.", 422),
    "kurum adi 2-120 karakter olmali": ("Kurumun adı 2 ile 120 karakter arasında olmalı.", 422),
    "en cok 20 kurum kurulabilir": ("En çok 20 kurum kurabilirsin.", 409),
    "kurum adina calismiyorsun": ("Bu işlem için kurum adına çalışıyor olmalısın.", 403),
    "bu kurum adina calisma yetkin yok": ("Bu kurum adına çalışma yetkin yok.", 403),
    "uye davet etme yetkin yok": ("Üye davet etme yetkin yok.", 403),
    "rol gecersiz": ("Bu rol seçilemez.", 422),
    "kendinden yuksek rolu davet edemezsin": ("Kendi rolünden yüksek bir rolü davet edemezsin.", 403),
    "davet gecersiz": ("Davet geçersiz.", 422),
    "erisim suresi gecersiz": ("Erişim süresi geçersiz.", 422),
    "en cok 100 uye": ("Bir kurumda en çok 100 üye olabilir.", 409),
    "daveti kisi kendi adina kabul eder": ("Daveti kendi hesabınla kabul edersin; önce kendi hesabına dön.", 403),
    "davet gecersiz ya da suresi dolmus": ("Davet bulunamadı ya da süresi geçti.", 404),
    "zaten bu kurumun uyesisin": ("Zaten bu kurumun üyesisin.", 409),
    "uye bulunamadi": ("Üye bulunamadı.", 404),
    "bu uyeyi cikarma yetkin yok": ("Bu üyeyi çıkarma yetkin yok.", 403),
    "son sahip cikarilamaz; once sahipligi devret": ("Kurumun son sahibi çıkarılamaz.", 409),
    "son sahip ayrilamaz; once sahipligi devret": ("Kurumun son sahibi ayrılamaz; önce başka birini sahip yap.", 409),
    "once kendi hesabina don": ("Önce kendi hesabına dön.", 409),
    "bu kurumun uyesi degilsin": ("Bu kurumun üyesi değilsin.", 404),
    "tasima kisi kendi adina yapilir": ("Taşımayı kendi hesabından yaparsın; önce kendi hesabına dön.", 409),
    "yalniz kurumun sahibi tasiyabilir": ("İşletmeyi yalnız kurumun sahibi taşıyabilir.", 403),
    "rol bulunamadi": ("Bu rol bulunamadı ya da taşınamaz.", 404),
    "kurumda bu adda rol var": ("Kurumda bu adda bir rol zaten var.", 409),
}

BLOCKED = {
    "money": "Bu roldeki işlerde para kaydı var; şimdilik taşınamaz.",
    "empty": "Bu rolde taşınacak iş ya da sayfa yok.",
    "shared_supplier": "Bir tedarikçin hem bu sayfada hem başka bir sayfanda kayıtlı; şimdilik taşınamaz.",
}


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def invite_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/kurum-davet/{token}"


async def _call(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except errors.UndefinedFunction as e:   # 039 kurulmamis
        raise FlowError("Kurum özelliği henüz açılmadı.", 503) from e
    except errors.Error as e:
        msg = (e.diag.message_primary or "").strip()
        text, status = _MESSAGES.get(msg, ("İşlem yapılamadı.", 409))
        raise FlowError(text, status) from e


def _phone(verified: bool, what: str) -> None:
    if not verified and not get_settings().dev_allow_unverified_l2:
        from app.tools.registry import PhoneRequired

        raise FlowError(f"{what} için önce numaranı doğrula.", 403) from PhoneRequired("telefon")


# ---------------------------------------------------------------------------
# Kisi tarafi (kendi adina)
# ---------------------------------------------------------------------------
async def types(conn: AsyncConnection) -> list[dict]:
    """Kurulabilecek kurum turleri (sozlukten): ust turler ve alt turleri."""
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes -> 'parents' ->> 0 AS parent,
                  coalesce((attributes ->> 'approval')::boolean, false) AS approval
             FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'actor_type' AND status = 'active'
              AND coalesce((attributes ->> 'org')::boolean, false)
            ORDER BY coalesce((attributes ->> 'order')::int, 99), name""")
    rows = await cur.fetchall()
    tops = [r for r in rows if not r["parent"]]
    return [{"key": t["key"], "label": t["label"], "approval": t["approval"],
             "kinds": [{"key": r["key"], "label": r["label"], "approval": r["approval"] or t["approval"]}
                       for r in rows if r["parent"] == t["key"]]} for t in tops]


async def roles(conn: AsyncConnection) -> list[dict]:
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'help' AS help,
                  (attributes ->> 'rank')::int AS rank, attributes -> 'days' AS days,
                  coalesce((attributes ->> 'act_as')::boolean, false) AS act_as
             FROM core.nodes WHERE owner_id IS NULL AND kind = 'org_role' AND status = 'active'
            ORDER BY (attributes ->> 'rank')::int DESC, name""")
    return [dict(r) for r in await cur.fetchall()]


def _org_row(o: dict) -> dict:
    return {"id": str(o["org_id"]), "name": o["name"], "type": o["actor_type"], "type_label": o["type_label"],
            "pending": o["status"] == "proposed", "role": o["role"], "role_label": o["role_label"],
            "act_as": bool(o["act_as"]) and o["status"] == "active", "manage": bool(o["manage"]),
            "access_until": o["access_until"].isoformat() if o["access_until"] else None}


async def mine(conn: AsyncConnection) -> list[dict]:
    """Kisinin kurumlari (kisi kendi adina; org adina calisirken bos)."""
    try:
        return [_org_row(o) for o in await _call(conn, "SELECT * FROM core.my_orgs()")]
    except FlowError:
        return []


async def create(conn: AsyncConnection, body: OrgIn, *, verified: bool) -> dict:
    _phone(verified, "Kurum kurmak")
    rows = await _call(conn, "SELECT core.org_create(%s, %s) AS id", (body.type, body.name))
    org_id = rows[0]["id"]
    me = next((o for o in await mine(conn) if o["id"] == str(org_id)), None)
    return {"ok": True, "org": me}


async def can_act(conn: AsyncConnection, org_id: UUID) -> str | None:
    """Kisi bu kurum adina calisabilir mi (rol anahtari ya da None)."""
    try:
        rows = await _call(conn, "SELECT core.org_can_act(%s) AS role", (org_id,))
    except FlowError:
        return None
    return rows[0]["role"] if rows else None


async def leave(conn: AsyncConnection, org_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_leave(%s)", (org_id,))
    return {"ok": True}


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.org_invite_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    m = rows[0]
    return {"org": m["org_name"], "type_label": m["type_label"], "label": m["label"], "role": m["role"],
            "role_label": m["role_label"], "help": m["help"]}


async def accept(conn: AsyncConnection, token: str, *, verified: bool) -> dict:
    _phone(verified, "Kuruma katılmak")
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT core.org_invite_accept(%s) AS id", (token_hash(token),))
    return {"ok": True, "org_id": str(rows[0]["id"])}


# ---------------------------------------------------------------------------
# Kurum adina (act_as)
# ---------------------------------------------------------------------------
async def info(conn: AsyncConnection, org_id: UUID) -> dict | None:
    """Org adina calisirken baslik bilgisi: ad, tur, durum ve benim rolum."""
    cur = await conn.execute(
        """SELECT o.name, o.status, core.actor_type_of(o.kind, o.attributes) AS type, t.attributes ->> 'label' AS type_label
             FROM core.nodes o
             LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type'
                                   AND t.name = core.actor_type_of(o.kind, o.attributes)
            WHERE o.id = %s AND o.owner_id = %s AND o.kind = 'org'""", (org_id, org_id))
    o = await cur.fetchone()
    if o is None:
        return None
    try:
        a = (await _call(conn, "SELECT role, def FROM core.org_actor()"))[0]
    except FlowError:
        return None
    return {"id": str(org_id), "name": o["name"], "type": o["type"], "type_label": o["type_label"],
            "role": a["role"], "role_label": (a["def"] or {}).get("label"),
            "manage": bool((a["def"] or {}).get("manage")), "rank": int((a["def"] or {}).get("rank") or 0)}


async def members(conn: AsyncConnection) -> list[dict]:
    rows = await _call(conn, "SELECT * FROM core.org_members_list()")
    return [{"id": str(m["id"]), "label": m["label"], "name": m["person_name"], "role": m["role"],
             "role_label": m["role_label"], "rank": m["rank"], "status": m["status"], "me": bool(m["is_me"]),
             "access_until": m["access_until"].isoformat() if m["access_until"] else None,
             "invite_expires": m["invite_expires"].isoformat() if m["status"] == "invited" and m["invite_expires"] else None}
            for m in rows]


async def invite(conn: AsyncConnection, body: OrgInviteIn) -> dict:
    token = secrets.token_urlsafe(24)
    until = (datetime.now(timezone.utc) + timedelta(days=body.access_days)) if body.access_days else None
    rows = await _call(conn, "SELECT core.org_invite(%s, %s, %s, %s) AS id",
                       (body.role, body.label, token_hash(token), until))
    return {"id": str(rows[0]["id"]), "url": invite_url(token), "expires_days": 7}


async def revoke(conn: AsyncConnection, member_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_member_revoke(%s)", (member_id,))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Isletmeyi kuruma tasima (040): kisinin rolu, isleri, sayfalari ve sayfaya bagli her kayit
# ---------------------------------------------------------------------------
async def adopt(conn: AsyncConnection, org_id: UUID, role: str, *, apply: bool) -> dict:
    """apply=False: on izleme (sayilar ve varsa engel). apply=True: tek seferlik, geri alinmaz tasima."""
    if not role or len(role) > 40:
        raise FlowError("Bu rol bulunamadı ya da taşınamaz.", 404)
    rows = await _call(conn, "SELECT core.org_adopt(%s, %s, %s) AS r", (role, org_id, apply))
    r = dict(rows[0]["r"])
    if r.get("blocked"):
        r["blocked_text"] = BLOCKED.get(r["blocked"], "Şimdilik taşınamaz.")
    return r
