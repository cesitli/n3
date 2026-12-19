"""Isletme alani: uyelik ve izinler (plan adimi F; veritabani: 016_members.sql).

Isletme alani = isletmenin yayindaki sayfasi. Sahip sayfasina kisi davet eder (yonetici, calisan, muhasebeci);
davet tek kullanimlik bir baglantidir, davet edilen kendi hesabiyla kabul eder. Izinler acik listedir ve modul
kaydindan gelir (Module.perms); rol yalniz hazir izin setinin adidir. Calisan ekipteki bir kisiye (011
resources.key) baglanirsa yalniz kendi randevularini gorur ve yanitlar. Muhasebecinin erisimi sureli.

Uye isletme verisini tablodan okuyamaz (RLS varsayilan-red); yalniz core.member_* fonksiyonlariyla, izin ve
sure icinde. Model izin veremez: davet, izin degisikligi ve cikarma yalniz sahibin dokunusuyla.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import modules
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.config import get_settings
from app.llm.redact import redact

Role = Literal["manager", "staff", "accountant"]
ROLE_LABELS = {"manager": "Yönetici", "staff": "Çalışan", "accountant": "Muhasebeci"}
ROLE_HELP = {
    "manager": "Randevuları ve siparişleri görür, yanıtlar.",
    "staff": "Randevuları, iş emirlerini ve paket kullanımlarını görür, yürütür (ekipte bir kişiye bağlıysa yalnız kendi randevu ve işlerini).",
    "accountant": "Yalnız görür (randevu, sipariş, gelir-gider defteri); erişimi süreli.",
}
ACCOUNTANT_DAYS = (30, 90, 365)
STATUS_LABELS = {"invited": "Davet gönderildi", "active": "Etkin", "revoked": "Çıkarıldı"}


def all_perms() -> list[str]:
    return [p["id"] for p in modules.perms()]


def preset(role: str) -> list[str]:
    """Rolun hazir izinleri (modul kaydindaki izinlerden; yeni modul izni yoneticiye kendiliginden gelir)."""
    ps = all_perms()
    if role == "manager":
        return ps
    if role == "staff":
        return [p for p in ps if p.startswith(("booking.", "workorder.", "package."))]
    if role == "accountant":
        return [p for p in ps if p.endswith(".read")]
    return []


def roles() -> list[dict]:
    return [{"id": k, "label": v, "help": ROLE_HELP[k], "perms": preset(k)} for k, v in ROLE_LABELS.items()]


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def invite_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/davet/{token}"


class MemberIn(BaseModel):
    """Sahibin davet/duzenleme karti. Izinler verilmezse rolun hazir seti."""
    label: Annotated[str, Field(min_length=1, max_length=40)]
    role: Role
    perms: Annotated[list[str] | None, Field(max_length=20)] = None
    resource_key: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    access_days: Literal[30, 90, 365] | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        v = " ".join(v.split())
        _check_text(v)
        if redact(v) != v:
            raise ValueError("adda telefon veya e-posta olamaz")
        return v

    @model_validator(mode="after")
    def _perms(self):
        known = set(all_perms())
        ps = list(dict.fromkeys(self.perms if self.perms is not None else preset(self.role)))
        bad = [p for p in ps if p not in known]
        if bad:
            raise ValueError(f"bilinmeyen izin: {bad[0]}")
        # yazma izni okumayi da gerektirir
        for p in list(ps):
            if p.endswith(".write") and (r := p[:-6] + ".read") in known and r not in ps:
                ps.append(r)
        if self.role == "accountant":
            ps = [p for p in ps if p.endswith(".read")]   # muhasebeci yalniz gorur
            self.access_days = self.access_days or 30
        if not ps:
            raise ValueError("en az bir izin seç")
        self.perms = ps
        if self.role != "staff":
            self.resource_key = None
        return self

    def until(self) -> datetime | None:
        return datetime.now(timezone.utc) + timedelta(days=self.access_days) if self.access_days else None


def _err(e: Exception) -> FlowError:
    if isinstance(e, errors.NoDataFound):
        msg = str(getattr(e.diag, "message_primary", "") or "")
        return FlowError("Davet bulunamadı ya da süresi geçti." if "davet" in msg else "Bulunamadı.", 404)
    if isinstance(e, errors.InsufficientPrivilege):
        return FlowError("Bu işlem için iznin yok.", 403)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bir sayfada en çok 30 üye olabilir.", 429)
    if isinstance(e, errors.InvalidParameterValue):
        msg = str(getattr(e.diag, "message_primary", "") or "")
        return FlowError("Kendi işletmene üye olamazsın." if "kendi" in msg else "Bilgiler kabul edilmedi.", 422)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple):
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall()
    except errors.UndefinedFunction as e:   # 016 kurulmamis
        raise FlowError("Ekip özelliği henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


def _resources(attrs: dict) -> list[dict]:
    return [{"key": r["key"], "name": r["name"]} for r in ((attrs.get("booking") or {}).get("resources") or [])
            if r.get("key") and r.get("name")]


def _member_row(m: dict, resources: list[dict] | None = None) -> dict:
    now = datetime.now(timezone.utc)
    st = m["status"]
    if st == "invited" and m["invite_expires"] <= now:
        st = "expired"
    if st == "active" and m["access_until"] and m["access_until"] <= now:
        st = "ended"
    res = next((r["name"] for r in (resources or []) if r["key"] == m["resource_key"]), None)
    labels = {p["id"]: p["label"] for p in modules.perms()}
    return {"id": str(m["id"]), "label": m["label"], "role": m["role"], "role_label": ROLE_LABELS[m["role"]],
            "perms": list(m["perms"]), "perm_labels": [labels.get(p, p) for p in m["perms"]],
            "resource_key": m["resource_key"], "resource": res, "status": st,
            "status_label": {"expired": "Davetin süresi geçti", "ended": "Erişim süresi bitti"}.get(st, STATUS_LABELS.get(st, st)),
            "access_until": m["access_until"].isoformat() if m["access_until"] else None}


# ---------------------------------------------------------------------------
# Sahip tarafi
# ---------------------------------------------------------------------------
async def _own_listing(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent.booking import KIND, _intent, _live_listing

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    live = await _live_listing(conn, owner_id, r["constraints"] or {})
    if not live:
        raise FlowError("Ekip için önce sayfanı yayınla.", 409)
    return live


async def team(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Sahibin ekip karti: uyeler, roller, izinler, ekipteki kisiler (calisani baglamak icin)."""
    from app.agent.booking import KIND, _intent, _live_listing

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    live = await _live_listing(conn, owner_id, r["constraints"] or {})
    out = {"roles": roles(), "perms": modules.perms(), "accountant_days": list(ACCOUNTANT_DAYS),
           "published": live is not None, "members": [], "resources": []}
    if not live:
        return out
    res = _resources(live["attributes"] or {})
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT * FROM core.members WHERE listing_id = %s AND owner_id = %s AND status <> 'revoked'
                    ORDER BY status = 'active' DESC, created_at""", (live["id"], owner_id))
            rows = await cur.fetchall()
    except errors.UndefinedTable:
        rows = []
    out.update(resources=res, members=[_member_row(m, res) for m in rows])
    return out


async def invite(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: MemberIn) -> dict:
    live = await _own_listing(conn, owner_id, intent_id)
    if body.resource_key and body.resource_key not in {r["key"] for r in _resources(live["attributes"] or {})}:
        raise FlowError("Ekipte bu kişi yok.", 422)
    token = secrets.token_urlsafe(24)
    rows = await _call(conn, "SELECT core.member_invite(%s, %s, %s, %s, %s, %s, %s) AS id",
                       (live["id"], body.label, body.role, body.perms, body.resource_key, token_hash(token), body.until()))
    return {"id": str(rows[0]["id"]), "url": invite_url(token), "expires_days": 7}


async def update(conn: AsyncConnection, owner_id: UUID, member_id: UUID, body: MemberIn) -> dict:
    await _call(conn, "SELECT core.member_update(%s, %s, %s, %s, %s)",
                (member_id, body.role, body.perms, body.resource_key, body.until()))
    return {"ok": True}


async def revoke(conn: AsyncConnection, owner_id: UUID, member_id: UUID) -> dict:
    """Sahip cikarir ya da uye kendisi ayrilir."""
    await _call(conn, "SELECT core.member_revoke(%s)", (member_id,))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Uye tarafi
# ---------------------------------------------------------------------------
async def peek(conn: AsyncConnection, token: str) -> dict:
    """Davet bağlantısı acildiginda: hangi isletme, hangi rol (kabul etmeden). Token tuketilmez."""
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.member_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    m = rows[0]
    return {"business": m["business"], "label": m["label"], "role": m["role"], "role_label": ROLE_LABELS[m["role"]],
            "help": ROLE_HELP[m["role"]]}


async def accept(conn: AsyncConnection, owner_id: UUID, token: str, *, verified: bool) -> dict:
    if not verified:   # arayuz dogrulama penceresini acar, sonra istegi yineler
        from app.tools.registry import PhoneRequired

        raise FlowError("Ekibe katılmak için önce numaranı doğrula.", 403) from PhoneRequired("telefon")
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT core.member_accept(%s) AS id", (token_hash(token),))
    return {"ok": True, "member_id": str(rows[0]["id"])}


async def memberships(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Uyesi oldugum isletmeler (panel: "Çalıştığın işletmeler")."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT m.*, n.name AS business FROM core.members m
                     LEFT JOIN core.nodes n ON n.id = m.listing_id AND n.visibility = 'public'
                    WHERE m.member_id = %s AND m.status = 'active'
                      AND (m.access_until IS NULL OR m.access_until > now())
                    ORDER BY m.accepted_at DESC LIMIT 20""", (owner_id,))
            rows = await cur.fetchall()
    except errors.UndefinedTable:
        return []
    return [{**_member_row(m), "business": m["business"] or "İşletme", "listing_id": str(m["listing_id"])} for m in rows]


async def member_view(conn: AsyncConnection, owner_id: UUID, member_id: UUID) -> dict:
    """Uyenin isletme ekrani: izinli bolumler (randevular, siparisler)."""
    from app.agent.booking import _row as booking_row
    from app.agent.orders import _row as order_row

    mine = {m["id"]: m for m in await memberships(conn, owner_id)}
    m = mine.get(str(member_id))
    if not m:
        raise FlowError("Bu işletmede üyeliğin yok.", 404)
    out: dict = {"member": m, "bookings": None, "orders": None, "can_decide": "booking.write" in m["perms"]}
    if "booking.read" in m["perms"]:
        rows = await _call(conn, "SELECT * FROM core.member_bookings(%s)", (member_id,))
        # musterinin birakdigi ad/numara yalniz yanitlayabilen uyeye (yonetici, calisan)
        out["bookings"] = [booking_row({**b, "business": None}, b["owner_id"] if out["can_decide"] else owner_id)
                           | {"side": "business", "can_cancel": False} for b in rows]
    if "order.read" in m["perms"]:
        rows = await _call(conn, "SELECT * FROM core.member_orders(%s)", (member_id,))
        out["orders"] = [order_row({**o, "business": None}, owner_id) for o in rows]
    # Izinler (019): ekibe bagli calisan kendi iznini ister; IK izinli uye hepsini gorur/yanitlar
    from app import hrm

    out["leaves"] = await hrm.member_leaves(conn, owner_id, m, UUID(m["listing_id"]) if m.get("listing_id") else None)
    # Gelir-gider defteri (022): izinli uye ayri uctan okur (/v1/memberships/{id}/cashbook); burada yalniz var mi
    out["cashbook"] = bool({"cashbook.read", "cashbook.write"} & set(m["perms"]))
    out["workorders"] = bool({"workorder.read", "workorder.write"} & set(m["perms"]))
    out["packages"] = bool({"package.read", "package.write"} & set(m["perms"]))
    return out


async def member_decide(conn: AsyncConnection, owner_id: UUID, member_id: UUID, booking_id: UUID, *,
                        accept: bool) -> dict:
    from app.agent.booking import db_error

    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.member_decide_booking(%s, %s, %s) AS st",
                                     (member_id, booking_id, accept))
            st = (await cur.fetchone())["st"]
    except errors.InsufficientPrivilege as e:
        raise FlowError("Bu işlem için iznin yok.", 403) from e
    except errors.UndefinedFunction as e:
        raise FlowError("Ekip özelliği henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise db_error(e) from e
    return {"ok": True, "status": st}
