"""Kampanya (indirim) araci (063): isletme kendi sayfasindaki fiyatlara sureli indirim koyar.

Kampanya isletmenin kendi fiyat beyanidir; model fiyat ya da indirim onermez. Uygulama veride: siparis ve
randevu / kiralama istegi yazilirken tetikleyici kalem fiyatini kampanya fiyatina indirir (core.promo_price).
Burada yalniz: sahibin ekrani (sayfalar, kalemler, kampanyalar ve getirisi), acma, duraklatma, bitirme ve
sayfanin herkese acik yuzune kampanya fiyatlarinin yazilmasi (annotate). Hesap SQL ile ayni (en cok indirim
veren tek kampanya; yuzde yarim yukari yuvarlanir; fiyat 0'in altina inmez).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import limits
from app.agent.flow import FlowError
from app.cards.schema import _check_text

MAX_DAYS = 92
DAYS = 7                 # sure soylenmediyse
MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım",
          "Aralık")
STATE_LABELS = {"live": "Yayında", "soon": "Başlayacak", "paused": "Duraklatıldı", "ended": "Bitti"}
SOURCE_LABELS = {"order": "Sipariş", "booking": "Randevu", "rental": "Kiralama (günlük)"}
TZ = timezone(timedelta(hours=3))   # Turkiye (yaz saati yok)


class PromoIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    listing_id: UUID
    title: Annotated[str, Field(min_length=2, max_length=60)]
    kind: Literal["percent", "amount"]
    value: Annotated[int, Field(ge=1, le=1_000_000)]
    items: Annotated[list[Annotated[str, Field(min_length=1, max_length=120)]], Field(max_length=50)] | None = None
    starts_at: datetime | None = None   # bos: hemen
    days: Annotated[int, Field(ge=1, le=MAX_DAYS)] | None = None
    ends_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def _t(cls, v: str) -> str:
        return _check_text(" ".join(v.split()))


class PromoSetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "end"]


def off(price: int, kind: str, value: int) -> int:
    """core.promo_price ile ayni indirim (TL): yuzde yarim yukari yuvarlanir, tutar fiyati gecemez."""
    if price <= 0:
        return 0
    return (price * value * 2 + 100) // 200 if kind == "percent" else min(value, price)


def best(promos: list[dict], item: str, price: int | None) -> tuple[int, dict] | None:
    """Kaleme uyan en cok indirimli kampanya: (yeni fiyat, kampanya). Esitlikte once acilan."""
    if not isinstance(price, int) or price <= 0:
        return None
    cands = [(off(price, p["kind"], p["value"]), i, p) for i, p in enumerate(promos)
             if not p.get("items") or item in p["items"]]
    cands = [c for c in cands if c[0] > 0]
    if not cands:
        return None
    d, _, p = max(cands, key=lambda c: (c[0], -c[1]))
    return max(0, price - d), p


def day_text(at: datetime) -> str:
    t = at.astimezone(TZ)
    return f"{t.day} {MONTHS[t.month - 1]}"


def describe(p: dict) -> str:
    """'%10 indirim' / '50 TL indirim' + kapsam."""
    amount = f"%{p['value']} indirim" if p["kind"] == "percent" else f"{p['value']} TL indirim"
    scope = ", ".join(p["items"][:3]) + (f" ve {len(p['items']) - 3} kalem daha" if len(p["items"]) > 3 else "") \
        if p.get("items") else "tüm kalemlerde"
    return f"{amount} · {scope}"


def state_of(p: dict, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if p.get("ended_at") or p["ends_at"] <= now:
        return "ended"
    if p.get("paused"):
        return "paused"
    return "soon" if p["starts_at"] > now else "live"


# ---------------------------------------------------------------------------
# Sayfalar ve kalemler
# ---------------------------------------------------------------------------
def items_of(attrs: dict) -> list[dict]:
    """Sayfadaki fiyatli kalemler (siparis, randevu hizmeti, kiralik; ad tetikleyicinin baktigi adla ayni)."""
    out, seen = [], set()
    for src, key in (("order", "items"), ("booking", "services"), ("rental", "items")):
        cfg = attrs.get(src)
        if not isinstance(cfg, dict):
            continue
        for it in cfg.get(key) or []:
            name = it.get("name")
            if not name or name in seen:
                continue
            seen.add(name)
            out.append({"name": name, "price_try": it.get("price_try") if isinstance(it.get("price_try"), int) else None,
                        "source": src, "source_label": SOURCE_LABELS[src], "unit": it.get("unit")})
    return out


async def pages(conn: AsyncConnection, owner_id: UUID, only: list[UUID] | None = None) -> list[dict]:
    """only: yalniz bu sayfalar (sohbet yalniz isletme sayfalarina bakar, tek tek urun ilanlarina degil)."""
    cur = await conn.execute(
        """SELECT id, name, attributes FROM core.nodes
            WHERE owner_id = %s AND kind = 'listing' AND status = 'active'
              AND (attributes ->> 'expires_at')::timestamptz > now()
              AND (jsonb_typeof(attributes -> 'order') = 'object' OR jsonb_typeof(attributes -> 'booking') = 'object'
                   OR jsonb_typeof(attributes -> 'rental') = 'object')
              AND (%s::uuid[] IS NULL OR id = ANY(%s::uuid[]))
            ORDER BY created_at LIMIT 10""", (owner_id, only, only))
    out = []
    for r in await cur.fetchall():
        if "price" in await limits.of_node(conn, r["id"]):      # meslek kisiti (107): fiyat yok, indirim de yok
            continue
        its = items_of(r["attributes"] or {})
        if any(i["price_try"] for i in its):
            out.append({"listing_id": str(r["id"]), "name": r["name"], "items": its})
    return out


# ---------------------------------------------------------------------------
# Sahibin ekrani
# ---------------------------------------------------------------------------
async def _rows(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    cur = await conn.execute(
        """SELECT * FROM core.promotions WHERE owner_id = %s ORDER BY created_at DESC LIMIT 100""", (owner_id,))
    return list(await cur.fetchall())


async def overview(conn: AsyncConnection, owner_id: UUID) -> dict:
    try:
        rows = await _rows(conn, owner_id)
    except errors.UndefinedTable:
        rows = []
    ps = await pages(conn, owner_id)
    by_id = {p["listing_id"]: p for p in ps}
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        p = dict(r)
        st = state_of(p, now)
        cur = await conn.execute("SELECT * FROM core.promo_usage(%s)", (r["id"],))
        u = await cur.fetchone() or {"uses": 0, "discount_try": 0}
        page = by_id.get(str(r["listing_id"]))
        prev = []
        for it in (page or {}).get("items", []):
            b = best([p], it["name"], it["price_try"])
            if b:
                prev.append({"name": it["name"], "list_price_try": it["price_try"], "price_try": b[0]})
        out.append({
            "id": str(r["id"]), "listing_id": str(r["listing_id"]), "page": page["name"] if page else None,
            "title": r["title"], "kind": r["kind"], "value": r["value"], "items": r["items"],
            "starts_at": r["starts_at"].isoformat(), "ends_at": r["ends_at"].isoformat(),
            "state": st, "state_label": STATE_LABELS[st], "text": describe(p),
            "when": (f"{day_text(r['starts_at'])} – {day_text(r['ended_at'])} (erken bitirildi)"
                     if r["ended_at"] and r["ended_at"] < r["ends_at"]
                     else f"{day_text(r['starts_at'])} – {day_text(r['ends_at'])}"),
            "uses": int(u["uses"] or 0), "discount_try": int(u["discount_try"] or 0), "preview": prev[:12]})
    order = {"live": 0, "soon": 1, "paused": 2, "ended": 3}
    out.sort(key=lambda x: order[x["state"]])
    return {"pages": ps, "promos": out, "live": sum(1 for x in out if x["state"] == "live"),
            "max_days": MAX_DAYS}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel: fiyatli sayfasi olan isletmede arac gorunur; yayindaki kampanya sayisi."""
    ps = await pages(conn, owner_id)
    if not ps:
        return None
    try:
        cur = await conn.execute(
            """SELECT count(*) FILTER (WHERE NOT paused AND ended_at IS NULL AND starts_at <= now() AND ends_at > now()) AS live,
                      count(*) FILTER (WHERE ended_at IS NULL AND ends_at > now()
                                         AND ends_at < now() + interval '3 days' AND starts_at <= now()) AS ending
                 FROM core.promotions WHERE owner_id = %s""", (owner_id,))
        r = await cur.fetchone()
    except errors.UndefinedTable:
        return None
    return {"pages": len(ps), "live": int(r["live"] or 0), "ending": int(r["ending"] or 0)}


def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or e)
    if "meslek kisiti" in msg:
        return FlowError(limits.NO_PRICE, 409)
    if "baslamis" in msg:
        return FlowError("Başlamış kampanyanın indirimi değişmez; bitirip yenisini aç.", 409)
    if "bitmis" in msg:
        return FlowError("Bitmiş kampanya değiştirilemez.", 409)
    if isinstance(e, errors.CheckViolation):
        return FlowError("Kampanya kabul edilmedi: indirim %1-90 ya da tutar olmalı, süre en çok 92 gün.", 422)
    return FlowError("Kampanya kabul edilmedi. Bilgileri kontrol et.", 422)


async def create(conn: AsyncConnection, owner_id: UUID, body: PromoIn) -> dict:
    ps = await pages(conn, owner_id)
    page = next((p for p in ps if p["listing_id"] == str(body.listing_id)), None)
    if page is None:
        raise FlowError("Sayfa bulunamadı ya da fiyatlı kalemi yok.", 404)
    names = {i["name"] for i in page["items"] if i["price_try"]}
    items = list(dict.fromkeys(body.items)) if body.items else None
    if items and not set(items) <= names:
        bad = next(i for i in items if i not in names)
        raise FlowError(f"Bu kalem sayfada yok ya da fiyatı yok: {bad}", 422)
    if items and set(items) == names:
        items = None   # hepsi secildi: "tum kalemlerde" (sayfaya sonra eklenen kalem de girer)
    now = datetime.now(timezone.utc)
    start = body.starts_at or now
    if start.tzinfo is None:
        start = start.replace(tzinfo=TZ)
    start = max(start, now - timedelta(minutes=1))
    if body.ends_at is not None:
        end = body.ends_at if body.ends_at.tzinfo else body.ends_at.replace(tzinfo=TZ)
    else:
        # gun sayisi: baslangic gununden itibaren, son gunun sonuna kadar (Turkiye saatiyle)
        d0 = start.astimezone(TZ).date() + timedelta(days=(body.days or DAYS))
        end = datetime(d0.year, d0.month, d0.day, tzinfo=TZ)
    if end <= start or end - start > timedelta(days=MAX_DAYS):
        raise FlowError(f"Bitiş başlangıçtan sonra ve en çok {MAX_DAYS} gün içinde olmalı.", 422)
    if body.kind == "amount":
        top = max((i["price_try"] for i in page["items"] if i["price_try"] and (not items or i["name"] in items)),
                  default=0)
        if body.value >= top > 0:
            raise FlowError("İndirim tutarı kalemin fiyatından az olmalı.", 422)
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """INSERT INTO core.promotions (owner_id, listing_id, title, kind, value, items, starts_at, ends_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (owner_id, body.listing_id, body.title, body.kind, body.value, items, start, end))
            pid = (await cur.fetchone())["id"]
    except (errors.CheckViolation, errors.InvalidParameterValue, errors.ForeignKeyViolation,
            errors.InsufficientPrivilege) as e:
        raise _err(e) from e
    await _event(conn, owner_id, "promo_created", {"promo_id": str(pid), "listing_id": str(body.listing_id),
                                                   "kind": body.kind, "value": body.value})
    return {"id": str(pid), **await overview(conn, owner_id)}


async def set_state(conn: AsyncConnection, owner_id: UUID, promo_id: UUID, body: PromoSetIn) -> dict:
    sets = {"pause": "paused = true", "resume": "paused = false", "end": "ended_at = now(), paused = false"}[body.action]
    try:
        async with conn.transaction():
            cur = await conn.execute(
                f"""UPDATE core.promotions SET {sets}
                     WHERE id = %s AND owner_id = %s AND ended_at IS NULL AND ends_at > now() RETURNING id""",
                (promo_id, owner_id))
            row = await cur.fetchone()
    except (errors.CheckViolation, errors.InvalidParameterValue) as e:
        raise _err(e) from e
    if row is None:
        raise FlowError("Kampanya bulunamadı ya da bitmiş.", 404)
    await _event(conn, owner_id, "promo_" + body.action, {"promo_id": str(promo_id)})
    return await overview(conn, owner_id)


async def _event(conn: AsyncConnection, owner_id: UUID, kind: str, payload: dict) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound',%s,%s)""", (owner_id, kind, Jsonb(payload)))


# ---------------------------------------------------------------------------
# Sayfanin herkese acik yuzu
# ---------------------------------------------------------------------------
async def live(conn: AsyncConnection, listing_id: UUID | str) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.promos_public(%s)", (listing_id,))
            return [dict(r) for r in await cur.fetchall()]
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return []


def _mark(x: dict, promos: list[dict], name: str, key: str = "price_try") -> None:
    b = best(promos, name, x.get(key))
    if b:
        x["list_price_try"], x[key], x["promo"] = x[key], b[0], b[1]["title"]


def annotate(face: dict, promos: list[dict]) -> None:
    """Sayfanin yuzundeki fiyatlara kampanya fiyatini yazar (liste fiyati `list_price_try`'da kalir) ve
    kampanyalari ozetler. Musteri istegi gonderince ayni fiyat veride uygulanir (063 tetikleyicisi)."""
    if not promos:
        return
    for o in (face.get("business") or {}).get("offerings") or []:
        _mark(o, promos, o.get("name") or "")
        for v in o.get("variants") or []:
            _mark(v, promos, f"{o.get('name')} · {v.get('name')}")
    for s in (face.get("booking") or {}).get("services") or []:
        _mark(s, promos, s.get("name") or "")
    for r in (face.get("booking") or {}).get("resources") or []:   # kisinin kendi fiyati da kampanyaya girer (104)
        if r.get("prices"):
            r["prices"] = {n: b[0] if (b := best(promos, n, p)) else p for n, p in r["prices"].items()}
    for it in (face.get("rental") or {}).get("items") or []:
        _mark(it, promos, it.get("name") or "")
    for it in (face.get("order") or {}).get("items") or []:
        _mark(it, promos, it.get("name") or "")
    face["promos"] = [{"title": p["title"], "text": describe(p), "until": day_text(p["ends_at"]),
                       "ends_at": p["ends_at"].isoformat()} for p in promos]
