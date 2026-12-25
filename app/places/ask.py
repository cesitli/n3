"""Isletmeye sorulacaklar (Anayasa 13.18 g): isaretlenen urun ve hizmetler ile istenen gun.

Isletmenin kendi sayfasi varsa urunleri, fiyatlari ve bos saatleri oradan gelir (match.public_listing). Yoksa turunde ya da
kategorisinde sik sunulanlar gosterilir; bunlar isletmenin listesi degildir, musteri isaretler ve sorar. Liste veridedir:
once turun katalogdaki sunulanlari (typebuild.offers_for), yoksa db/seed/place_offers.json.

Gun sorusunun bicimini islem sozlugu soyler (hold adiminin boyutu): slot (gun + gunun bolumu) | day_range (ilk gun + kac gun).
Platform isletmeye yazmaz: secilenler kullanicinin kendi gonderdigi hazir mesaja ve teklif baglantisina girer.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import actions, catalog
from app.agent.flow import FlowError
from app.lexicon import seed_json
from app.places.tr import fold

TZ = ZoneInfo("Europe/Istanbul")
PARTS = {"morning": "sabah", "noon": "öğleden sonra", "evening": "akşam"}
LENGTHS = (1, 2, 3, 5, 7, 14, 30)
NEAR_DAYS = 7           # dugme olarak gorunen gunler; sonrasi takvimden
HORIZON = 365
MAX_ITEMS = 8
MAX_PLACES = 20         # bir iste secimi saklanan isletme
HOLDS = ("slot", "day_range")


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: Annotated[list[Annotated[str, Field(min_length=1, max_length=60)]], Field(max_length=MAX_ITEMS)] = []
    day: date | None = None
    part: Literal["morning", "noon", "evening"] | None = None
    days: Annotated[int | None, Field(ge=1, le=60)] = None


@lru_cache(maxsize=1)
def _lists() -> tuple[dict, dict]:
    by_type, by_cat = {}, {}
    for x in seed_json("place_offers.json")["lists"]:
        if x.get("hold") not in (None, *HOLDS):
            raise ValueError(f"place_offers.json: hold gecersiz: {x['hold']}")
        row = {"items": [{"name": n, "goods": g} for g, k in ((True, "goods"), (False, "services")) for n in x.get(k) or []],
               "hold": x.get("hold")}
        by_type.update({k: row for k in x.get("types") or []})
        by_cat.update({k: row for k in x.get("cats") or []})
    return by_type, by_cat


def usual(t: catalog.Type | None, n: dict) -> dict:
    """Turunde ya da kategorisinde sik sunulanlar: {items: [{name, goods}], hold}. Bilinmiyorsa bos."""
    from app.agent.typebuild import offer_goods, offers_for

    by_type, by_cat = _lists()
    cat = next((by_cat[c] for c in (n.get("category"), *(n.get("cats") or [])) if c in by_cat), None)
    row = cat or (by_type.get(t.key) if t else None) or {"items": [], "hold": None}
    if t and (own := offers_for(t)):
        return {"items": [{"name": x, "goods": bool(offer_goods(x, t))} for x, _ in own][:12],
                "hold": row["hold"] or ("slot" if "booking" in t.capabilities else None)}
    return row


def _day(d: date) -> str:
    from app.agent.booking import DAY_LONG
    from app.promos import MONTHS

    return f"{d.day} {MONTHS[d.month - 1]} {DAY_LONG[d.weekday()]}"


def today() -> date:
    return datetime.now(TZ).date()


def when(hold: str | None) -> dict | None:
    """Gun sorusunun secenekleri; yer ayirtilmayan iste None."""
    if hold not in HOLDS:
        return None
    t = today()
    return {"hold": hold, "min": t.isoformat(), "max": (t + timedelta(days=HORIZON)).isoformat(),
            "days": [{"date": d.isoformat(), "label": "Bugün" if i == 0 else "Yarın" if i == 1 else _day(d)}
                     for i in range(NEAR_DAYS) for d in (t + timedelta(days=i),)],
            **({"parts": [{"id": k, "label": v[:1].upper().replace("I", "İ") + v[1:]} for k, v in PARTS.items()]} if hold == "slot"
               else {"lengths": list(LENGTHS)})}


def options(t: catalog.Type | None, n: dict, kind: str | None = None) -> dict:
    """Pencerede sorulabilecekler: {items, when}. kind: isin islemi; onun yer ayirtma bicimi turunkinden once gelir."""
    u = usual(t, n)
    return {"items": u["items"], "when": when(actions.hold(kind) or u["hold"])}


def clean(a: AskIn, opt: dict) -> dict:
    """Yalniz gosterilen secenekler saklanir; serbest metin giremez."""
    names = {fold(x["name"]): x["name"] for x in opt["items"]}
    if any(fold(x) not in names for x in a.items):
        raise FlowError("Bu seçenek artık listede değil. Pencereyi yeniden aç.", 422)
    out: dict = {"items": list(dict.fromkeys(names[fold(x)] for x in a.items))}
    if a.day:
        if not opt["when"] or not today() <= a.day <= today() + timedelta(days=HORIZON):
            raise FlowError("Bu gün seçilemez.", 422)
        out["day"] = a.day.isoformat()
        if opt["when"]["hold"] == "slot" and a.part:
            out["part"] = a.part
        if opt["when"]["hold"] == "day_range" and a.days:
            out["days"] = a.days
    return out


def lines(a: dict | None) -> list[str]:
    """Hazir mesajin ve teklif baglantisinin satirlari."""
    a = a or {}
    out = [f"İstediğim: {', '.join(a['items'])}"] if a.get("items") else []
    if a.get("day") and (d := date.fromisoformat(a["day"])) >= today():      # gecmis gun mesaja girmez
        more = PARTS.get(a.get("part") or "") or (f"{a['days']} gün" if a.get("days") else None)
        out.append("Ne zaman: " + ", ".join(v for v in (_day(d), more) if v))
    return out


def saved(c: dict | None, node_id) -> dict:
    """Bu iste bu isletme icin secilenler; ozel nitelikli iste hep bos."""
    c = c or {}
    return {} if c.get("sensitive_flag") else (c.get("place_asks") or {}).get(str(node_id)) or {}


async def save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, node_id: UUID, ask: dict) -> None:
    cur = await conn.execute("SELECT constraints -> 'place_asks' AS a FROM core.intents WHERE id = %s AND owner_id = %s FOR UPDATE",
                             (intent_id, owner_id))
    if (r := await cur.fetchone()) is None:
        raise FlowError("iş bulunamadı", 404)
    asks = {k: v for k, v in (r["a"] or {}).items() if k != str(node_id)}
    if ask.get("items") or ask.get("day"):
        asks = {**dict(list(asks.items())[-(MAX_PLACES - 1):]), str(node_id): ask}
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb({"place_asks": asks}), intent_id, owner_id))
