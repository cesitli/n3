"""Is emri (veritabani: 024_work_orders.sql; kural testi: db/tests/024_work_orders_test.sql).

Isletmenin ustlendigi bir isin kaydi: ne yapilacak, kimin icin, ekipten kim yapacak, kalemler (ad, adet, birim
fiyat: isletmenin yazdigi), teslim gunu ve durum. Sektorden bagimsizdir; tur ya da sektore gore alan yoktur.

Her etkilesim bir sonuca kapanir: musteri durum baglantisindan tutari onaylar (mutabakat), is teslim edilir ya da
iptal olur. Teslim edilen isin tutari gelir-gider defterine aday olur (023 core.cash_outcomes, kaynak
'work_order'); defter kodu is emrini bilmez. Platform musteriye mesaj gondermez: isletme baglantiyi kendi
cihazindan paylasir (wa.me).

Erisim: sahip; "workorder.read" / "workorder.write" izinli uye; ekipte bir kisiye bagli calisan yalniz kendi
islerini gorur. Kural veritabaninda tek yerdedir (core.wo_scope).
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.cashbook import _clean, tl, to_kurus, today
from app.config import get_settings
from app.places.tr import fold

STATUS = {"open": "Açık", "in_progress": "Yapılıyor", "waiting": "Bekliyor (parça / müşteri)", "done": "Bitti",
          "delivered": "Teslim edildi", "cancelled": "İptal"}
# Durumdan gecilebilecekler (veritabanindaki kuralla ayni; arayuz yalniz bunlari secenek olarak gosterir)
NEXT = {"open": ("in_progress", "waiting", "done", "cancelled"), "in_progress": ("waiting", "done", "cancelled"),
        "waiting": ("in_progress", "done", "cancelled"), "done": ("delivered", "in_progress"), "delivered": (), "cancelled": ()}
ACTION = {"in_progress": "Başla", "waiting": "Beklemeye al", "done": "Bitti", "delivered": "Teslim et",
          "cancelled": "İptal et"}
EVENTS = {"created": "Açıldı", "status": "Durum", "changed": "Güncellendi", "link": "Müşteri bağlantısı verildi",
          "approved": "Müşteri onayladı", "approval_dropped": "Tutar değişti, onay düştü"}
CLOSED = ("delivered", "cancelled")

Status = Literal["open", "in_progress", "waiting", "done", "delivered", "cancelled"]


def _mul(qty, unit_kurus: int) -> int:
    """Adet x birim (kurus), veritabanindaki gibi yarim yukari yuvarlanir."""
    return int((Decimal(str(qty)) * unit_kurus).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def link_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/ie/{token}"


class LineIn(BaseModel):
    """Kalem: ad, adet (en cok 2 ondalik), birim fiyat (isletmenin yazdigi; bos: 0)."""
    name: Annotated[str, Field(min_length=1, max_length=80)]
    qty: Annotated[Decimal, Field(gt=0, le=10_000, decimal_places=2)] = Decimal(1)
    unit_price: str | int | float | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean(v) or ""

    @field_validator("unit_price")
    @classmethod
    def _price(cls, v):
        if v in (None, "", 0, "0"):
            return None
        to_kurus(v)
        return v

    def unit_kurus(self) -> int:
        return to_kurus(self.unit_price) if self.unit_price is not None else 0

    def db(self) -> dict:
        q = self.qty.normalize()
        return {"name": self.name, "qty": int(q) if q == q.to_integral_value() else float(q), "unit_kurus": self.unit_kurus()}


class OrderIn(BaseModel):
    """Is emri karti. Kalemler istege bagli (fiyat sonra yazilabilir)."""
    listing_id: UUID | None = None
    title: Annotated[str, Field(min_length=1, max_length=120)]
    customer_name: Annotated[str | None, Field(max_length=60)] = None
    customer_phone: Annotated[str | None, Field(max_length=20)] = None
    resource_key: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    lines: Annotated[list[LineIn], Field(max_length=50)] = []
    due_on: date | None = None
    note: Annotated[str | None, Field(max_length=500)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("title", "customer_name", "note")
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

    @field_validator("due_on")
    @classmethod
    def _due(cls, v: date | None) -> date | None:
        if v is not None and not today() - timedelta(days=1) <= v <= today() + timedelta(days=366):
            raise ValueError("teslim gunu bugunden itibaren en cok bir yil")
        return v

    def total_kurus(self) -> int:
        return sum(_mul(line.qty, line.unit_kurus()) for line in self.lines)

    def args(self) -> tuple:
        return (self.title, self.customer_name, self.customer_phone, self.resource_key,
                Jsonb([line.db() for line in self.lines]), self.due_on, self.note)


class StatusIn(BaseModel):
    status: Status
    model_config = ConfigDict(extra="forbid")


class ApproveIn(BaseModel):
    """Musterinin onayi: gordugu tutar (o arada degistiyse onay olmaz)."""
    total_kurus: Annotated[int, Field(ge=0, le=1_000_000_000)]
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.NoDataFound):
        if "ekipte" in msg:
            return FlowError("Ekipte bu kişi yok.", 422)
        return FlowError("Sayfa bulunamadı." if "sayfa" in msg else "İş emri bulunamadı.", 404)
    if isinstance(e, errors.InsufficientPrivilege):
        return FlowError("Bu işlem için iznin yok.", 403)
    if isinstance(e, errors.InvalidParameterValue):
        return FlowError("Teslim günü geçersiz." if "tarih" in msg else "Kalemler geçersiz (adet, birim fiyat).", 422)
    if isinstance(e, errors.CheckViolation):
        return FlowError("Bilgiler kabul edilmedi.", 422)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        return FlowError("Kapanmış iş değiştirilemez." if "kapanmis" in msg else "Bu durumdan oraya geçilemez.", 409)
    if isinstance(e, errors.SerializationFailure):
        return FlowError("Tutar değişti; sayfayı yenileyip yeni tutara bak.", 409)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Açık iş emri sınırına ulaştın (500).", 429)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:   # 024 kurulmamis
        raise FlowError("İş emirleri henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


def _team(attrs: dict | None) -> list[dict]:
    return [{"key": r["key"], "name": r["name"]} for r in (((attrs or {}).get("booking") or {}).get("resources") or [])
            if r.get("key") and r.get("name")]


async def _listing(conn: AsyncConnection, listing_id: UUID) -> dict | None:
    cur = await conn.execute("SELECT id, name, attributes FROM core.nodes WHERE id = %s AND kind = 'listing'", (listing_id,))
    return await cur.fetchone()


def row(w: dict, team: dict[str, str]) -> dict:
    st = w["status"]
    overdue = w["due_on"] is not None and st not in (*CLOSED, "done") and w["due_on"] < today()
    return {"id": str(w["id"]), "no": w["no"], "title": w["title"], "customer_name": w["customer_name"],
            "customer_phone": w["customer_phone"], "resource_key": w["resource_key"],
            "resource": team.get(w["resource_key"] or ""), "status": st, "status_label": STATUS[st],
            "next": [{"id": s, "label": ACTION[s]} for s in NEXT[st]],
            "lines": [{**ln, "total": tl(_mul(ln["qty"], ln["unit_kurus"])), "unit": tl(ln["unit_kurus"])}
                      for ln in w["lines"]],
            "total_kurus": int(w["total_kurus"]), "total": tl(int(w["total_kurus"])),
            "due_on": w["due_on"].isoformat() if w["due_on"] else None, "overdue": overdue, "note": w["note"],
            "approved": w["approved_at"] is not None, "linked": w["token_hash"] is not None,
            "closed_at": w["closed_at"].isoformat() if w["closed_at"] else None}


async def board(conn: AsyncConnection, listing_id: UUID, *, closed: bool = False) -> dict:
    """Bir sayfanin is emirleri: aciklar (teslim gunune gore) ya da son 60 gunun kapananlari."""
    rows = await _call(conn, "SELECT * FROM core.wo_list(%s, %s)", (listing_id, not closed))
    lst = await _listing(conn, listing_id)
    team = {t["key"]: t["name"] for t in _team(lst["attributes"] if lst else None)}
    items = [row(w, team) for w in rows]
    return {"listing_id": str(listing_id), "closed": closed, "items": items,
            "team": [{"key": k, "name": v} for k, v in team.items()],
            "statuses": [{"id": k, "label": v} for k, v in STATUS.items()],
            "counts": {s: sum(1 for i in items if i["status"] == s) for s in STATUS},
            "overdue": sum(1 for i in items if i["overdue"]), "today": today().isoformat()}


async def overview(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None = None, *, closed: bool = False) -> dict:
    """Sahip: sayfalari ve secili sayfanin panosu."""
    from app.cashbook import listing_for, pages

    ps = await pages(conn, owner_id)
    if not ps and listing_id is None:
        return {"pages": [], "board": None}
    p = await listing_for(conn, owner_id, listing_id)
    return {"pages": [{"listing_id": str(x["id"]), "name": x["name"], "live": x["status"] == "active"} for x in ps],
            "listing_id": str(p["id"]), "name": p["name"], "board": await board(conn, p["id"], closed=closed)}


async def create(conn: AsyncConnection, listing_id: UUID, body: OrderIn) -> dict:
    rows = await _call(conn, "SELECT * FROM core.wo_create(%s, %s, %s, %s, %s, %s, %s, %s)", (listing_id, *body.args()))
    return {"ok": True, "id": str(rows[0]["id"]), "no": rows[0]["no"], "total": tl(body.total_kurus())}


async def detail(conn: AsyncConnection, order_id: UUID) -> dict:
    w = (await _call(conn, "SELECT * FROM core.wo_get(%s)", (order_id,)))[0]
    lst = await _listing(conn, w["listing_id"])
    out = row(w, {t["key"]: t["name"] for t in _team(lst["attributes"] if lst else None)})
    hist = await _call(conn, "SELECT * FROM core.wo_history(%s)", (order_id,))
    out["history"] = [{"kind": h["kind"], "label": EVENTS.get(h["kind"], h["kind"]),
                       "text": _event_text(h["kind"], h["payload"] or {}), "by_customer": h["by_customer"],
                       "at": h["created_at"].isoformat()} for h in hist]
    out["listing_id"] = str(w["listing_id"])
    out["business"] = lst["name"] if lst else None
    return out


def _event_text(kind: str, p: dict) -> str:
    if kind == "status":
        return f"{STATUS.get(p.get('from'), p.get('from'))} → {STATUS.get(p.get('to'), p.get('to'))}"
    if kind in ("created", "changed", "approved") and p.get("total_kurus") is not None:
        return tl(int(p["total_kurus"]))
    if kind == "approval_dropped":
        return f"{tl(int(p.get('approved_kurus') or 0))} → {tl(int(p.get('total_kurus') or 0))}"
    return ""


async def update(conn: AsyncConnection, order_id: UUID, body: OrderIn) -> dict:
    rows = await _call(conn, "SELECT core.wo_update(%s, %s, %s, %s, %s, %s, %s, %s) AS t", (order_id, *body.args()))
    return {"ok": True, "total": tl(int(rows[0]["t"]))}


async def set_status(conn: AsyncConnection, order_id: UUID, status: str) -> dict:
    rows = await _call(conn, "SELECT core.wo_set_status(%s, %s) AS s", (order_id, status))
    st = rows[0]["s"]
    return {"ok": True, "status": st, "status_label": STATUS[st]}


def share_text(business: str, no: int, title: str, url: str) -> str:
    """Musteriye hazir mesaj (isletme kendi gonderir)."""
    return f"Merhaba, {business} · iş #{no} ({title}) durumunu ve tutarını buradan görebilir, onaylayabilirsin: {url}"


async def link(conn: AsyncConnection, order_id: UUID) -> dict:
    """Musteri durum baglantisi (yenisi eskisini gecersiz kilar). Token yalniz bu yanitta doner."""
    token = secrets.token_urlsafe(24)
    await _call(conn, "SELECT core.wo_link(%s, %s)", (order_id, token_hash(token)))
    d = await detail(conn, order_id)
    url = link_url(token)
    out = {"ok": True, "url": url, "text": share_text(d["business"] or "İşletme", d["no"], d["title"], url)}
    if d.get("customer_phone"):
        from urllib.parse import quote

        out["wa"] = f"https://wa.me/{d['customer_phone'][1:]}?text={quote(out['text'])}"
    return out


async def peek(conn: AsyncConnection, token: str) -> dict:
    """Musterinin gordugu: isletme, no, baslik, durum, kalemler, toplam, teslim gunu, onay."""
    if not 20 <= len(token) <= 64:
        raise FlowError("Bağlantı bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.wo_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Bağlantı bulunamadı ya da süresi geçti.", 404)
    w = rows[0]
    return {"business": w["business"], "no": w["no"], "title": w["title"], "status": w["status"],
            "status_label": STATUS[w["status"]],
            "lines": [{"name": ln["name"], "qty": ln["qty"], "unit": tl(ln["unit_kurus"]),
                       "total": tl(_mul(ln["qty"], ln["unit_kurus"]))} for ln in w["lines"]],
            "total_kurus": int(w["total_kurus"]), "total": tl(int(w["total_kurus"])),
            "due_on": w["due_on"].isoformat() if w["due_on"] else None,
            "approved": w["approved_at"] is not None and w["approved_kurus"] == w["total_kurus"],
            "can_approve": w["status"] not in CLOSED and w["approved_at"] is None and int(w["total_kurus"]) > 0}


async def approve(conn: AsyncConnection, token: str, body: ApproveIn) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError("Bağlantı bulunamadı ya da süresi geçti.", 404)
    await _call(conn, "SELECT core.wo_approve(%s, %s)", (token_hash(token), body.total_kurus))
    return {"ok": True}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel icin: acik is, bugun teslim ve geciken sayisi. Is emri yoksa None."""
    from app.cashbook import pages

    ps = await pages(conn, owner_id)
    if not ps:
        return None
    try:
        b = await board(conn, ps[0]["id"])
    except FlowError:
        return None
    if not b["items"]:
        return None
    t = today().isoformat()
    return {"open": len(b["items"]), "due_today": sum(1 for i in b["items"] if i["due_on"] == t),
            "overdue": b["overdue"], "done": b["counts"]["done"]}


async def member_board(conn: AsyncConnection, member: dict, *, closed: bool = False) -> dict | None:
    """Uyenin is emri bolumu. Izni yoksa None."""
    perms = set(member.get("perms") or [])
    if not perms & {"workorder.read", "workorder.write"} or not member.get("listing_id"):
        return None
    try:
        b = await board(conn, UUID(member["listing_id"]), closed=closed)
    except FlowError as e:
        if e.status in (403, 503):
            return None
        raise
    return {**b, "can_write": "workorder.write" in perms}


def match(items: list[dict], ref: str) -> dict | None:
    """Asistan icin: "3", "#3" ya da basliktan/musteriden tek is."""
    r = (ref or "").strip().lstrip("#").strip()
    if not r:
        return None
    if r.isdigit():
        return next((i for i in items if i["no"] == int(r)), None)
    f = fold(r)
    near = [i for i in items if f in fold(i["title"]) or (i.get("customer_name") and f in fold(i["customer_name"]))]
    return near[0] if len(near) == 1 else None
