"""Abonelik ve paket (veritabani: 025_packages.sql; kural testi: db/tests/025_packages_test.sql).

Isletmenin musterisine sattigi kullanim hakkinin kaydi: "10 seans pilates", "aylik bakim aboneligi", "5 yikama
karti". Para hareketi ya da kredi degildir: musteri odemeyi isletmeye kendisi yapar; platform para tutmaz,
tahsil etmez (Anayasa 7) ve platformun hizmet kredisiyle karismaz. Fiyati isletme yazar; model tahmin etmez.

Sektorden bagimsizdir: tanim = ad + kac kullanim (bos: sinirsiz) + kac gun (bos: suresiz) + fiyat. Satilan paket
tanimin o anki kopyasidir. Kalan hak kullanim defterinden turetilir (yalniz eklenir; yanlis kullanim ters
kayitla geri alinir). Sureli paket yenilenir (abonelik): oncekinin bittigi gunun ertesinden yeni satis.

Sonuc: her satis/yenileme tutari gelir-gider defterine aday olur (023, kaynak 'package'); iptal adayi dusurur.
Musteri durum baglantisindan kalan hakkini ve bitis gununu gorur (platform gondermez; isletme paylasir).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.flow import FlowError
from app.cashbook import _clean, tl, to_kurus, today
from app.config import get_settings
from app.places.tr import fold

STATES = {"active": "Geçerli", "upcoming": "Başlamadı", "used_up": "Hakkı bitti", "expired": "Süresi doldu",
          "cancelled": "İptal"}
USE_CHOICES = (1, 4, 5, 8, 10, 12, 20)          # kart secenekleri (yazmadan secilir)
DAY_CHOICES = (7, 30, 90, 180, 365)
RENEW_SOON = 7                                  # bitisine bu kadar gun kalan sureli paket "yenileme yakin"


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def link_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/pk/{token}"


def describe(uses: int | None, days: int | None) -> str:
    """ "10 kullanım · 30 gün", "Sınırsız · 30 gün", "5 kullanım · süresiz"."""
    u = f"{uses} kullanım" if uses else "Sınırsız kullanım"
    d = f"{days} gün" if days else "süresiz"
    return f"{u} · {d}"


class PlanIn(BaseModel):
    """Paket tanimi karti: ad, kac kullanim, kac gun, fiyat (isletmenin yazdigi)."""
    listing_id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=80)]
    uses: Annotated[int | None, Field(ge=1, le=1000)] = None
    days: Annotated[int | None, Field(ge=1, le=1095)] = None
    price: str | int | float | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean(v) or ""

    @field_validator("price")
    @classmethod
    def _price(cls, v):
        if v in (None, ""):
            return None
        to_kurus(v)
        return v

    @model_validator(mode="after")
    def _need_one(self):
        if self.uses is None and self.days is None:
            raise ValueError("kullanim sayisi ya da gun gerekli")
        return self

    def kurus(self) -> int | None:
        return to_kurus(self.price) if self.price is not None else None


class SellIn(BaseModel):
    """Satis karti: tanim, musteri (istege bagli), baslangic gunu (bos: bugun)."""
    plan_id: UUID
    customer_name: Annotated[str | None, Field(max_length=60)] = None
    customer_phone: Annotated[str | None, Field(max_length=20)] = None
    starts_on: date | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("customer_name")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return _clean(v)

    @field_validator("customer_phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if not v:
            return None
        from app.tools.dilim1 import normalize_tr_mobile

        return normalize_tr_mobile(v)

    @field_validator("starts_on")
    @classmethod
    def _start(cls, v: date | None) -> date | None:
        if v is not None and abs((v - today()).days) > 60:
            raise ValueError("baslangic bugunden en cok 60 gun once ya da sonra")
        return v


class UseIn(BaseModel):
    note: Annotated[str | None, Field(max_length=120)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("note")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return _clean(v)


# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.NoDataFound):
        if "tanim" in msg:
            return FlowError("Paket tanımı bulunamadı.", 404)
        if "kullanim" in msg:
            return FlowError("Kullanım bulunamadı.", 404)
        return FlowError("Sayfa bulunamadı." if "sayfa" in msg else "Paket bulunamadı.", 404)
    if isinstance(e, errors.InsufficientPrivilege):
        return FlowError("Bu işlem için iznin yok.", 403)
    if isinstance(e, errors.InvalidParameterValue):
        return FlowError("Başlangıç günü geçersiz." if "tarih" in msg else "Kullanım sayısı ya da gün gerekli.", 422)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        if "kullanilamaz" in msg:
            state = msg.rsplit(":", 1)[-1].strip()
            return FlowError(f"Bu paket kullanılamaz: {STATES.get(state, state).lower()}.", 409)
        if "yenilen" in msg:
            return FlowError("Bu paket zaten yenilendi ya da süresiz." if "zaten" in msg else "Yalnız süreli paket yenilenir.", 409)
        return FlowError("Bu işlem zaten yapıldı.", 409)
    if isinstance(e, errors.CheckViolation):
        return FlowError("Bilgiler kabul edilmedi.", 422)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Sınıra ulaştın.", 429)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:   # 025 kurulmamis
        raise FlowError("Paketler henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


def plan_row(p: dict) -> dict:
    return {"id": str(p["id"]), "name": p["name"], "uses": p["uses"], "days": p["days"],
            "price_kurus": p["price_kurus"], "price": tl(p["price_kurus"]) if p["price_kurus"] else None,
            "text": describe(p["uses"], p["days"])}


def pkg_row(p: dict) -> dict:
    t = today()
    left_days = (p["ends_on"] - t).days if p["ends_on"] else None
    soon = (p["state"] == "active" and p["days"] is not None and left_days is not None and left_days <= RENEW_SOON
            and not p["renewed"])
    return {"id": str(p["id"]), "name": p["name"], "customer_name": p["customer_name"], "customer_phone": p["customer_phone"],
            "uses": p["uses"], "used": p["used"], "remaining": p["remaining"], "state": p["state"],
            "state_label": STATES.get(p["state"], p["state"]), "starts_on": p["starts_on"].isoformat(),
            "ends_on": p["ends_on"].isoformat() if p["ends_on"] else None, "days_left": left_days,
            "price": tl(p["price_kurus"]) if p["price_kurus"] else None, "renewable": p["days"] is not None and not p["renewed"]
            and p["state"] != "cancelled", "renewed": p["renewed"], "renew_soon": soon, "linked": p["linked"],
            "low": p["state"] == "active" and p["remaining"] is not None and p["remaining"] <= 1,
            "last_used": p["last_used"].isoformat() if p["last_used"] else None}


async def board(conn: AsyncConnection, listing_id: UUID) -> dict:
    """Bir sayfanin paketleri: tanimlar ve satilanlar (gecerliler once)."""
    plans = [plan_row(p) for p in await _call(conn, "SELECT * FROM core.pkg_plans(%s)", (listing_id,))]
    items = [pkg_row(p) for p in await _call(conn, "SELECT * FROM core.pkg_list(%s)", (listing_id,))]
    return {"listing_id": str(listing_id), "plans": plans, "items": items,
            "active": sum(1 for i in items if i["state"] == "active"),
            "renew_soon": sum(1 for i in items if i["renew_soon"]),
            "states": [{"id": k, "label": v} for k, v in STATES.items()],
            "use_choices": list(USE_CHOICES), "day_choices": list(DAY_CHOICES), "today": today().isoformat()}


async def overview(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None = None) -> dict:
    from app.cashbook import listing_for, pages

    ps = await pages(conn, owner_id)
    if not ps and listing_id is None:
        return {"pages": [], "board": None}
    p = await listing_for(conn, owner_id, listing_id)
    return {"pages": [{"listing_id": str(x["id"]), "name": x["name"], "live": x["status"] == "active"} for x in ps],
            "listing_id": str(p["id"]), "name": p["name"], "board": await board(conn, p["id"])}


async def plan_put(conn: AsyncConnection, listing_id: UUID, body: PlanIn, plan_id: UUID | None = None) -> dict:
    rows = await _call(conn, "SELECT core.pkg_plan_put(%s, %s, %s, %s, %s, %s) AS id",
                       (listing_id, plan_id, body.name, body.uses, body.days, body.kurus()))
    return {"ok": True, "id": str(rows[0]["id"])}


async def plan_archive(conn: AsyncConnection, plan_id: UUID) -> dict:
    await _call(conn, "SELECT core.pkg_plan_archive(%s)", (plan_id,))
    return {"ok": True}


async def sell(conn: AsyncConnection, body: SellIn) -> dict:
    rows = await _call(conn, "SELECT core.pkg_sell(%s, %s, %s, %s) AS id",
                       (body.plan_id, body.customer_name, body.customer_phone, body.starts_on))
    return {"ok": True, "id": str(rows[0]["id"])}


async def use(conn: AsyncConnection, package_id: UUID, body: UseIn) -> dict:
    rows = await _call(conn, "SELECT * FROM core.pkg_use(%s, %s)", (package_id, body.note))
    return {"ok": True, "use_id": str(rows[0]["use_id"]), "remaining": rows[0]["remaining"]}


async def unuse(conn: AsyncConnection, use_id: UUID) -> dict:
    rows = await _call(conn, "SELECT core.pkg_unuse(%s) AS r", (use_id,))
    return {"ok": True, "remaining": rows[0]["r"]}


async def renew(conn: AsyncConnection, package_id: UUID) -> dict:
    rows = await _call(conn, "SELECT core.pkg_renew(%s) AS id", (package_id,))
    return {"ok": True, "id": str(rows[0]["id"])}


async def cancel(conn: AsyncConnection, package_id: UUID) -> dict:
    await _call(conn, "SELECT core.pkg_cancel(%s)", (package_id,))
    return {"ok": True}


async def uses(conn: AsyncConnection, package_id: UUID) -> list[dict]:
    rows = await _call(conn, "SELECT * FROM core.pkg_uses(%s)", (package_id,))
    return [{"id": str(u["id"]), "kind": "use" if u["delta"] < 0 else "undo", "note": u["note"],
             "reversed": u["reversed"], "at": u["created_at"].isoformat()} for u in rows]


def share_text(business: str, name: str, url: str) -> str:
    return f"Merhaba, {business} · {name}: kalan hakkını ve bitiş gününü buradan görebilirsin: {url}"


async def link(conn: AsyncConnection, package_id: UUID) -> dict:
    """Musteri baglantisi (yenisi eskisini gecersiz kilar). Token yalniz bu yanitta doner."""
    token = secrets.token_urlsafe(24)
    r = (await _call(conn, "SELECT * FROM core.pkg_link(%s, %s)", (package_id, token_hash(token))))[0]
    url = link_url(token)
    out = {"ok": True, "url": url, "text": share_text(r["business"] or "İşletme", r["name"], url)}
    if r["phone"]:
        from urllib.parse import quote

        out["wa"] = f"https://wa.me/{r['phone'][1:]}?text={quote(out['text'])}"
    return out


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError("Bağlantı bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.pkg_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Bağlantı bulunamadı ya da süresi geçti.", 404)
    p = rows[0]
    return {"business": p["business"], "name": p["name"], "uses": p["uses"], "used": p["used"], "remaining": p["remaining"],
            "starts_on": p["starts_on"].isoformat(), "ends_on": p["ends_on"].isoformat() if p["ends_on"] else None,
            "state": p["state"], "state_label": STATES.get(p["state"], p["state"]),
            "used_on": [d.isoformat() for d in p["used_on"] or []]}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel icin: gecerli paket sayisi, yenilemesi yaklasanlar, hakki bitmek uzere olanlar. Paket yoksa None."""
    from app.cashbook import pages

    ps = await pages(conn, owner_id)
    if not ps:
        return None
    try:
        b = await board(conn, ps[0]["id"])
    except FlowError:
        return None
    if not b["items"] and not b["plans"]:
        return None
    return {"active": b["active"], "renew_soon": b["renew_soon"], "plans": len(b["plans"]),
            "low": sum(1 for i in b["items"] if i["low"])}


async def member_board(conn: AsyncConnection, member: dict) -> dict | None:
    perms = set(member.get("perms") or [])
    if not perms & {"package.read", "package.write"} or not member.get("listing_id"):
        return None
    try:
        b = await board(conn, UUID(member["listing_id"]))
    except FlowError as e:
        if e.status in (403, 503):
            return None
        raise
    return {**b, "can_write": "package.write" in perms}


def match(items: list[dict], who: str) -> dict | None:
    """Asistan icin: musterinin adindan tek gecerli paket ("Ayşe bir seans kullandı")."""
    f = fold(" ".join((who or "").split()))
    if not f:
        return None
    live = [i for i in items if i["state"] == "active" and i.get("customer_name")]
    exact = [i for i in live if fold(i["customer_name"]) == f]
    if len(exact) == 1:
        return exact[0]
    near = [i for i in live if f in fold(i["customer_name"])]
    return near[0] if len(near) == 1 else None


def ends_text(d: str | None) -> str:
    if not d:
        return "süresiz"
    x = date.fromisoformat(d)
    n = (x - today()).days
    return "bugün bitiyor" if n == 0 else (f"{n} gün kaldı" if n > 0 else "süresi doldu")

