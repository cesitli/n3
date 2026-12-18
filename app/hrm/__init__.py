"""IK: ekibin izinleri, isletmenin kapali gunleri ve haftalik calisma plani (plan adimi I; veritabani: 019_hrm.sql).

Calisma plani ayri bir kayit degildir: ekipteki her kisinin gunleri ve saatleri sayfanin randevu ayarindadir
(resources[].days/open/close). Burada yalniz istisna tutulur: izin (bir kisi) ve kapali gun (butun isletme).
Sahip dogrudan ekler; ekibe bagli calisan ister, sahip ya da "hrm.write" izinli uye onaylar. Onayli izin o
gunlerde musteriye o kisiyi (kapali gunde isletmeyi) kapatir; mevcut randevular kendiliginden iptal edilmez,
cakisan randevu sayisi soylenir. Sebep metni tutulmaz, yalniz tur (saglik bilgisi istenmez).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field

from app.agent.flow import FlowError
from app.places.tr import fold

KINDS = {"annual": "Yıllık izin", "excuse": "Mazeret izni", "other": "İzin", "closed": "İşletme kapalı"}
STAFF_KINDS = ("annual", "excuse", "other")
STATUS_LABELS = {"requested": "Onay bekliyor", "approved": "Onaylandı", "rejected": "Reddedildi", "cancelled": "Geri çekildi"}
DAY_CHOICES = (1, 2, 3, 5, 7, 14)
MAX_DAYS = 61
WEEK = 7
_MONTH = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]
_DAY = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]

Kind = Literal["annual", "excuse", "other", "closed"]


def today() -> date:
    from app.agent.booking import TZ

    return datetime.now(TZ).date()


class LeaveIn(BaseModel):
    """Sahibin izin/kapali gun karti: kim (ekipten biri ya da butun isletme), hangi gunden, kac gun, tur."""
    listing_id: UUID | None = None            # sahibin birden cok sayfasi varsa
    resource_key: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None   # None: isletme kapali
    start: date
    days: Annotated[int, Field(ge=1, le=MAX_DAYS)] = 1
    kind: Kind = "annual"
    model_config = ConfigDict(extra="forbid")

    def end(self) -> date:
        return self.start + timedelta(days=self.days - 1)


class RequestIn(BaseModel):
    """Calisanin izin istegi (kendi kisisi icin)."""
    start: date
    days: Annotated[int, Field(ge=1, le=MAX_DAYS)] = 1
    kind: Literal["annual", "excuse", "other"] = "annual"
    model_config = ConfigDict(extra="forbid")


def short(d: date) -> str:
    return f"{d.day} {_MONTH[d.month - 1]}"


def span(a: date, b: date) -> str:
    if a == b:
        return f"{short(a)} {_DAY[a.isoweekday() - 1]}"
    if a.month == b.month:
        return f"{a.day}–{b.day} {_MONTH[a.month - 1]}"
    return f"{short(a)} – {short(b)}"


def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.NoDataFound):
        return FlowError("Ekipte bu kişi yok." if "ekipte" in msg else "Bulunamadı.", 404)
    if isinstance(e, errors.InvalidParameterValue):
        return FlowError("Tarih geçersiz: bugün ya da sonrası, en çok 61 gün." if "tarih" in msg else "Bilgiler kabul edilmedi.", 422)
    if isinstance(e, errors.ExclusionViolation):
        return FlowError("Bu günlerde zaten bir izin var.", 409)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        return FlowError("Bu izin zaten yanıtlandı ya da bitti.", 409)
    if isinstance(e, errors.InsufficientPrivilege):
        return FlowError("Bu işlem için iznin yok.", 403)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Açık izin sayısı sınırda.", 429)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except errors.UndefinedFunction as e:   # 019 kurulmamis
        raise FlowError("İzin özelliği henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


# ---------------------------------------------------------------------------
# Haftalik plan (saf): sayfanin randevu ayarindan, izinler/kapali gunler islenmis haliyle
# ---------------------------------------------------------------------------
def _hm(t: str) -> str:
    """Tabloda kisa saat: "09:00" -> "09", "09:30" kalir."""
    return t[:2] if t.endswith(":00") else t


def resources(cfg: dict) -> list[dict]:
    return [r for r in (cfg.get("resources") or []) if r.get("key") and r.get("name")]


def week_plan(cfg: dict, start: date, counts: dict[tuple[str | None, str], int] | None = None,
              kinds: dict[tuple[str | None, str], str] | None = None, n: int = WEEK) -> dict:
    """Bir haftanin plani: her kisi icin her gun "09:00–18:00", "İzinli" ya da "-". Ekipsiz sayfada tek satir.
    counts: (kaynak, gun) -> o gunku randevu sayisi; kinds: (kaynak|None, gun) -> izin turu (etiket icin)."""
    from app.agent.booking import res_cfg

    counts, kinds = counts or {}, kinds or {}
    days = [start + timedelta(days=i) for i in range(n)]
    page_off = set(cfg.get("off") or ())
    rows = []
    team = resources(cfg)
    for r in team or [None]:
        c = res_cfg(cfg, r) if r else cfg
        off = set(c.get("off") or ())
        cells = []
        for d in days:
            iso = d.isoformat()
            if iso in page_off:
                cells.append({"date": iso, "state": "closed", "text": "Kapalı"})
            elif iso in off:
                k = kinds.get((r["key"] if r else None, iso))
                cells.append({"date": iso, "state": "leave", "text": KINDS.get(k, "İzinli") if k else "İzinli"})
            elif d.isoweekday() in (c.get("days") or []) and c.get("open") and c.get("close"):
                n_b = counts.get((r["key"] if r else None, iso), 0)
                cells.append({"date": iso, "state": "work", "text": f"{_hm(c['open'])}–{_hm(c['close'])}",
                              **({"bookings": n_b} if n_b else {})})
            else:
                cells.append({"date": iso, "state": "rest", "text": "—"})
        rows.append({"key": r["key"] if r else None, "name": r["name"] if r else "İşletme", "cells": cells})
    return {"days": [{"date": d.isoformat(), "label": f"{_DAY[d.isoweekday() - 1]} {d.day}"} for d in days], "rows": rows}


def match_resource(cfg: dict, name: str) -> dict | None:
    """Asistan icin: "Ayşe" -> ekipteki kisi (tek eslesme)."""
    want = fold(name or "").strip()
    if not want:
        return None
    team = resources(cfg)
    exact = [r for r in team if fold(r["name"]) == want]
    if exact:
        return exact[0]
    near = [r for r in team if want in fold(r["name"]) or fold(r["name"]).split(" ")[0] == want.split(" ")[0]]
    return near[0] if len(near) == 1 else None


def _row(x: dict, team: dict[str, str], *, owner: bool) -> dict:
    a, b = x["starts_on"], x["ends_on"]
    st = x["status"]
    live = b >= today()
    mine = bool(x.get("mine"))
    return {"id": str(x["id"]), "resource_key": x["resource_key"],
            "who": team.get(x["resource_key"], x["resource_key"]) if x["resource_key"] else "İşletme",
            "from": a.isoformat(), "to": b.isoformat(), "label": span(a, b), "days": (b - a).days + 1,
            "kind": x["kind"], "kind_label": KINDS.get(x["kind"], x["kind"]),
            "status": st, "status_label": STATUS_LABELS.get(st, st), "requested": x.get("member_ref") is not None or mine,
            # sahip bekleyen istegi reddeder (geri cekmez); calisan kendi istegini ya da iznini geri ceker
            "can_cancel": live and ((owner and st == "approved") or (mine and st in ("requested", "approved")))}


# ---------------------------------------------------------------------------
# Sahip
# ---------------------------------------------------------------------------
async def _pages(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    cur = await conn.execute(
        """SELECT id, name, attributes -> 'booking' AS cfg FROM core.nodes
            WHERE owner_id = %s AND kind = 'listing' AND status = 'active'
              AND jsonb_typeof(attributes -> 'booking') = 'object'
              AND (attributes ->> 'expires_at')::timestamptz > now()
            ORDER BY created_at DESC LIMIT 5""", (owner_id,))
    return list(await cur.fetchall())


async def _counts(conn: AsyncConnection, listing_id: UUID, start: date, n: int) -> dict:
    cur = await conn.execute(
        """SELECT b.resource ->> 'key' AS k, (b.starts_at AT TIME ZONE 'Europe/Istanbul')::date AS d, count(*) AS n
             FROM core.bookings b
            WHERE b.listing_id = %s AND core.booking_holds(b)
              AND (b.starts_at AT TIME ZONE 'Europe/Istanbul')::date BETWEEN %s AND %s
            GROUP BY 1, 2""", (listing_id, start, start + timedelta(days=n - 1)))
    out: dict = {}
    for r in await cur.fetchall():
        out[(r["k"], r["d"].isoformat())] = int(r["n"])
        out[(None, r["d"].isoformat())] = out.get((None, r["d"].isoformat()), 0) + int(r["n"])
    return out


def _kinds(leaves: list[dict]) -> dict:
    out = {}
    for x in leaves:
        if x["status"] != "approved":
            continue
        d = x["starts_on"]
        while d <= x["ends_on"]:
            out[(x["resource_key"], d.isoformat())] = x["kind"]
            d += timedelta(days=1)
    return out


async def overview(conn: AsyncConnection, owner_id: UUID, start: date | None = None) -> dict:
    """Sahibin IK ekrani: sayfa basina haftalik plan, bekleyen istekler, yaklasan izinler."""
    t0 = start or today()
    out = {"kinds": [{"id": k, "label": v} for k, v in KINDS.items() if k != "closed"], "day_choices": list(DAY_CHOICES),
           "today": today().isoformat(), "start": t0.isoformat(), "pages": [], "pending": 0}
    for p in await _pages(conn, owner_id):
        cfg = p["cfg"] or {}
        team = {r["key"]: r["name"] for r in resources(cfg)}
        try:
            async with conn.transaction():
                cur = await conn.execute(
                    """SELECT * FROM core.staff_leaves WHERE listing_id = %s AND owner_id = %s
                          AND status IN ('requested', 'approved') AND ends_on >= %s
                        ORDER BY status = 'requested' DESC, starts_on LIMIT 100""", (p["id"], owner_id, today()))
                leaves = list(await cur.fetchall())
        except errors.UndefinedTable:
            leaves = []
        rows = [_row(x, team, owner=True) for x in leaves]
        out["pending"] += sum(1 for x in rows if x["status"] == "requested")
        out["pages"].append({"listing_id": str(p["id"]), "name": p["name"],
                             "resources": [{"key": k, "name": v} for k, v in team.items()],
                             "week": week_plan(cfg, t0, await _counts(conn, p["id"], t0, WEEK), _kinds(leaves)),
                             "leaves": rows})
    return out


async def _listing_for(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None) -> UUID:
    pages = await _pages(conn, owner_id)
    if listing_id is not None:
        if not any(p["id"] == listing_id for p in pages):
            raise FlowError("Sayfa bulunamadı.", 404)
        return listing_id
    if not pages:
        raise FlowError("İzin için önce randevu alan bir sayfa yayınla.", 409)
    return pages[0]["id"]


async def add(conn: AsyncConnection, owner_id: UUID, body: LeaveIn) -> dict:
    lid = await _listing_for(conn, owner_id, body.listing_id)
    kind = "closed" if body.resource_key is None else ("annual" if body.kind == "closed" else body.kind)
    rows = await _call(conn, "SELECT * FROM core.leave_add(%s, %s, %s, %s, %s)",
                       (lid, body.resource_key, body.start, body.end(), kind))
    return {"ok": True, "id": str(rows[0]["id"]), "conflicts": int(rows[0]["conflicts"]), "label": span(body.start, body.end())}


async def decide(conn: AsyncConnection, owner_id: UUID, leave_id: UUID, *, accept: bool) -> dict:
    rows = await _call(conn, "SELECT * FROM core.leave_decide(%s, %s)", (leave_id, accept))
    return {"ok": True, "status": rows[0]["status"], "conflicts": int(rows[0]["conflicts"] or 0)}


async def cancel(conn: AsyncConnection, owner_id: UUID, leave_id: UUID) -> dict:
    """Sahip ya da isteyen calisan geri ceker."""
    await _call(conn, "SELECT core.leave_cancel(%s)", (leave_id,))
    return {"ok": True}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Panel icin: ekipli sayfa var mi, bekleyen izin istegi, bugun izinli olanlar."""
    pages = await _pages(conn, owner_id)
    team = sum(len(resources(p["cfg"] or {})) for p in pages)
    if not pages:
        return {"team": 0, "pending": 0, "off_today": 0}
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT count(*) FILTER (WHERE status = 'requested') AS pending,
                          count(*) FILTER (WHERE status = 'approved' AND %s BETWEEN starts_on AND ends_on) AS off_today
                     FROM core.staff_leaves WHERE owner_id = %s AND ends_on >= %s""", (today(), owner_id, today()))
            r = await cur.fetchone()
    except errors.UndefinedTable:
        r = {"pending": 0, "off_today": 0}
    return {"team": team, "pending": int(r["pending"] or 0), "off_today": int(r["off_today"] or 0)}


# ---------------------------------------------------------------------------
# Uye (calisan / yonetici)
# ---------------------------------------------------------------------------
async def member_leaves(conn: AsyncConnection, owner_id: UUID, member: dict, listing_id: UUID | None) -> dict | None:
    """Uyenin izin bolumu. member: workspace._member_row ciktisi. Ekibe bagli degil ve IK izni yoksa None."""
    perms = set(member.get("perms") or [])
    if not member.get("resource_key") and not perms & {"hrm.read", "hrm.write"}:
        return None
    cfg: dict = {}
    if listing_id:
        cur = await conn.execute(
            """SELECT attributes -> 'booking' AS cfg FROM core.nodes WHERE id = %s AND kind = 'listing'
                  AND visibility = 'public'""", (listing_id,))
        r = await cur.fetchone()
        cfg = (r or {}).get("cfg") or {}
    team = {x["key"]: x["name"] for x in resources(cfg)}
    try:
        rows = await _call(conn, "SELECT * FROM core.member_leaves(%s)", (UUID(member["id"]),))
    except FlowError as e:
        if e.status == 503:
            return None
        raise
    own_key = member.get("resource_key")
    week = None
    if cfg:
        if own_key and "hrm.read" not in perms and "hrm.write" not in perms:
            mine = {**cfg, "resources": [x for x in resources(cfg) if x["key"] == own_key]}
            week = week_plan(mine, today())
        else:
            week = week_plan(cfg, today())
    return {"items": [_row(x, team, owner=False) for x in rows], "can_request": bool(own_key),
            "can_decide": "hrm.write" in perms, "kinds": [{"id": k, "label": KINDS[k]} for k in STAFF_KINDS],
            "day_choices": list(DAY_CHOICES), "today": today().isoformat(), "week": week}


async def member_request(conn: AsyncConnection, owner_id: UUID, member_id: UUID, body: RequestIn) -> dict:
    end = body.start + timedelta(days=body.days - 1)
    rows = await _call(conn, "SELECT core.member_leave_request(%s, %s, %s, %s) AS id",
                       (member_id, body.start, end, body.kind))
    return {"ok": True, "id": str(rows[0]["id"]), "label": span(body.start, end)}


async def member_decide(conn: AsyncConnection, owner_id: UUID, member_id: UUID, leave_id: UUID, *, accept: bool) -> dict:
    rows = await _call(conn, "SELECT * FROM core.member_leave_decide(%s, %s, %s)", (member_id, leave_id, accept))
    return {"ok": True, "status": rows[0]["status"], "conflicts": int(rows[0]["conflicts"] or 0)}
