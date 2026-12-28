"""Dilim 1 araclari (Sozlesmeler 8). Seviyeler registry.register cagrisindadir.

Randevu araclari (create_hold, confirm_booking, ...) app/tools/booking.py'de.
Kapsam disi (sonraki PR'lar): publish_listing, charge_credit (defter Dilim 2), verify_phone (SMS saglayicisi).
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app import actions
from app.agent.journeys import journey_for, routes
from app.cards import core_cards
from app.cards.schema import CardEnvelope
from app.config import get_settings
from app.places.search import asked_places, nearby
from app.places.tr import is_mobile, phone_e164
from app.places.trades import by_key
from app.tools.registry import Level, ToolContext, ToolDenied, register


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Yardimcilar
# ---------------------------------------------------------------------------
def normalize_tr_mobile(raw: str) -> str:
    """E.164'e normalize eder. Baslangicta yalniz +90 cep numaralari (Anayasa 15.6)."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("0090"):
        d = d[4:]
    elif d.startswith("90") and len(d) == 12:
        d = d[2:]
    elif d.startswith("0") and len(d) == 11:
        d = d[1:]
    if not re.fullmatch(r"5\d{9}", d):
        raise ValueError("geçerli bir Türkiye cep numarası değil")
    return "+90" + d


def phone_hmac(e164: str) -> bytes:
    key = get_settings().hmac_key
    if len(key) < 32:
        raise RuntimeError("N3_HMAC_KEY en az 32 karakter olmali")
    return hmac.new(key.encode(), e164.encode(), hashlib.sha256).digest()


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


async def _event(ctx: ToolContext, kind: str, payload: dict, *, actor: str | None = None,
                 channel: str = "app", direction: str = "internal") -> UUID:
    cur = await ctx.conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (ctx.owner_id, ctx.intent_id, actor or ctx.actor, channel, direction, kind, Jsonb(payload)),
    )
    return (await cur.fetchone())["id"]


# ---------------------------------------------------------------------------
# L0
# ---------------------------------------------------------------------------
class MemoryQueryIn(_In):
    limit: int = Field(default=10, ge=1, le=50)


@register("memory_query", Level.L0, MemoryQueryIn, "rol kapsamli aktif hafiza")
async def memory_query(ctx: ToolContext, a: MemoryQueryIn) -> list[dict]:
    if ctx.role_edge_id is None:
        return []
    cur = await ctx.conn.execute(
        """SELECT id, memory_type, content, importance FROM core.memories
            WHERE owner_id = %s AND role_edge_id = %s AND status = 'active'
              AND (expires_at IS NULL OR expires_at > now())
            ORDER BY importance DESC, created_at DESC LIMIT %s""",
        (ctx.owner_id, ctx.role_edge_id, a.limit),
    )
    return await cur.fetchall()


class ReferenceLookupIn(_In):
    field: str = Field(pattern=r"^[a-z][a-z0-9_]{1,30}$")
    q: Annotated[str, Field(max_length=60)] = ""
    limit: int = Field(default=8, ge=1, le=20)


@register("reference_lookup", Level.L0, ReferenceLookupIn, "dogrulanabilir secenekler (platform referans dugumleri)")
async def reference_lookup(ctx: ToolContext, a: ReferenceLookupIn) -> dict:
    cur = await ctx.conn.execute(
        """SELECT id, name FROM core.nodes
            WHERE owner_id IS NULL AND visibility = 'public' AND status = 'active' AND kind = %s
              AND (%s = '' OR name ILIKE %s)
            ORDER BY name LIMIT %s""",
        (f"ref_{a.field}", a.q, f"%{a.q}%", a.limit),
    )
    rows = await cur.fetchall()
    return {"options": [{"id": str(r["id"]), "label": r["name"]} for r in rows], "source": "platform_reference"}


class PriceSignalIn(_In):
    object_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    region: str | None = None


@register("price_signal", Level.L0, PriceSignalIn, "kaynakli fiyat sinyali; model tahmini yok")
async def price_signal(ctx: ToolContext, a: PriceSignalIn) -> dict:
    # Anayasa 17: yalniz platform teklifleri/islemleri, izinli dis kaynak, kullanici beyani.
    # Dilim 1'de anonim toplu teklif verisi henuz yok: durust cevap "yeterli veri yok".
    return {"status": "insufficient_data", "suggest": "collect_quotes"}


class ReadQuotesIn(_In):
    pass


@register("read_quotes", Level.L0, ReadQuotesIn, "niyete gelen teklifler (dogrulanmamis etiketli)")
async def read_quotes(ctx: ToolContext, a: ReadQuotesIn) -> list[dict]:
    # submit_quote, external_ref_id olarak magic link token satirinin id'sini yazar.
    cur = await ctx.conn.execute(
        """SELECT e.id, e.payload, e.verified, e.created_at,
                  n.name AS provider_name, n.id AS provider_node_id
             FROM core.events e
             LEFT JOIN core.auth_tokens t
                    ON t.owner_id = e.owner_id AND t.id::text = e.external_ref_id
             LEFT JOIN LATERAL (SELECT (t.meta ->> 'provider_node_id')::uuid AS id OFFSET 0) p ON true      -- OFFSET 0: jobs.LISTING_ID
             LEFT JOIN core.nodes n
                    ON n.owner_id = e.owner_id AND n.id = p.id
            WHERE e.owner_id = %s AND e.intent_id = %s AND e.kind = 'quote_submitted'
            ORDER BY e.created_at""",
        (ctx.owner_id, ctx.intent_id),
    )
    return await cur.fetchall()


# ---------------------------------------------------------------------------
# L1
# ---------------------------------------------------------------------------
class RenderCardIn(_In):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    card: CardEnvelope


@register("render_card", Level.L1, RenderCardIn, "dogrulanmis karti kaydeder")
async def render_card(ctx: ToolContext, a: RenderCardIn) -> CardEnvelope:
    # CardEnvelope pydantic dogrulamasindan gecmis olmak zorunda (tip garantisi).
    await _event(ctx, "card_rendered", a.card.model_dump(mode="json", by_alias=True), actor="system")
    return a.card


class ProposeMemoryIn(_In):
    memory_type: Literal["preference", "feedback", "rule", "fact", "experience"]
    content: Annotated[str, Field(min_length=1, max_length=2000)]


@register("propose_memory", Level.L1, ProposeMemoryIn, "proposed durumda hafiza; etkinlesmez")
async def propose_memory(ctx: ToolContext, a: ProposeMemoryIn) -> UUID:
    if ctx.role_edge_id is None:
        raise ToolDenied("rol kapsamı yok")
    cur = await ctx.conn.execute(
        """INSERT INTO core.memories (owner_id, role_edge_id, source_intent_id, memory_type, status, content)
           VALUES (%s,%s,%s,%s,'proposed',%s) RETURNING id""",
        (ctx.owner_id, ctx.role_edge_id, ctx.intent_id, a.memory_type, a.content),
    )
    return (await cur.fetchone())["id"]


class Contact(_In):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]


class ContactPickIn(_In):
    contacts: Annotated[list[Contact], Field(min_length=1, max_length=5)]
    purpose: Annotated[str, Field(min_length=1, max_length=80)]


@register("contact_pick", Level.L1, ContactPickIn, "kullanicinin tek tek sectigi kisiler -> saglayici dugumu")
async def contact_pick(ctx: ToolContext, a: ContactPickIn) -> list[dict]:
    """Rehber toplu okunmaz; yalniz kullanicinin sectigi kisiler gelir (Anayasa 14.2).
    Ham telefon SAKLANMAZ: yalniz HMAC (tekillestirme) tutulur; numara wa.me icin bellekte kalir."""
    out = []
    for c in a.contacts:
        e164 = normalize_tr_mobile(c.phone)
        h = phone_hmac(e164).hex()
        cur = await ctx.conn.execute(
            """SELECT id FROM core.nodes WHERE owner_id = %s AND kind = 'provider_contact'
                 AND attributes ->> 'phone_hmac' = %s LIMIT 1""",
            (ctx.owner_id, h),
        )
        row = await cur.fetchone()
        if row:
            node_id = row["id"]
            await ctx.conn.execute("UPDATE core.nodes SET name = %s WHERE id = %s", (c.name, node_id))
        else:
            cur = await ctx.conn.execute(
                """INSERT INTO core.nodes (owner_id, kind, name, attributes, source)
                   VALUES (%s, 'provider_contact', %s, %s, 'contact_pick') RETURNING id""",
                (ctx.owner_id, c.name, Jsonb({"phone_hmac": h, "consent": {"purpose": a.purpose,
                                                                            "by": "user_selected"}})),
            )
            node_id = (await cur.fetchone())["id"]
        out.append({"node_id": node_id, "name": c.name, "phone_e164": e164})
    return out


class PlaceLookupIn(_In):
    trade: Annotated[str, Field(min_length=1, max_length=40)]
    city: Annotated[str, Field(min_length=1, max_length=80)]
    district: Annotated[str | None, Field(max_length=80)] = None


@register("place_lookup", Level.L0, PlaceLookupIn, "il/ilcede is turune uygun yerel isletmeler (acik veri, yalniz gosterim)")
async def place_lookup(ctx: ToolContext, a: PlaceLookupIn) -> dict:
    trade = by_key(a.trade)
    if not trade:
        raise ValueError("bilinmeyen iş türü")
    asked = await asked_places(ctx.conn, ctx.owner_id, ctx.intent_id) if ctx.intent_id else set()
    return await nearby(ctx.conn, trade, a.city, a.district, asked)


class PlacePickIn(_In):
    place_node_ids: Annotated[list[UUID], Field(min_length=1, max_length=5)]
    purpose: Annotated[str, Field(min_length=1, max_length=80)]


@register("place_pick", Level.L1, PlacePickIn, "kullanicinin listeden tek tek sectigi yerel isletmeler -> saglayici dugumu")
async def place_pick(ctx: ToolContext, a: PlacePickIn) -> list[dict]:
    """Isletme rehberden degil, acik veriden gelir (Anayasa 13.2: sorgu aninda gosterilen yerel isletme).
    Kullanicinin kendi saglayici dugumu acilir; isletme telefonu burada da saklanmaz (yalniz HMAC),
    acik veri dugumune `place_node_id` ile baglanir. Ilk temas yine kullanici eliyle (wa.me)."""
    out = []
    for pid in dict.fromkeys(a.place_node_ids):
        cur = await ctx.conn.execute(
            """SELECT id, name, attributes ->> 'phone' AS phone FROM core.nodes
                WHERE id = %s AND kind = 'provider' AND source = 'overture'
                  AND visibility = 'public' AND status = 'active'""", (pid,))
        place = await cur.fetchone()
        if not place:
            raise ValueError("Seçtiğin işletmelerden biri artık listede değil.")
        e164 = phone_e164(place["phone"])
        if not e164:
            raise ValueError(f"{place['name']} için telefon numarası yok.")
        h = phone_hmac(e164).hex()
        name = place["name"][:80]
        link = {"place_node_id": str(pid), "source": "overture"}
        cur = await ctx.conn.execute(
            """SELECT id FROM core.nodes WHERE owner_id = %s AND kind = 'provider_contact'
                 AND attributes ->> 'phone_hmac' = %s LIMIT 1""", (ctx.owner_id, h))
        row = await cur.fetchone()
        if row:
            node_id = row["id"]
            await ctx.conn.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s",
                                   (Jsonb(link), node_id))
        else:
            cur = await ctx.conn.execute(
                """INSERT INTO core.nodes (owner_id, kind, name, attributes, source)
                   VALUES (%s, 'provider_contact', %s, %s, 'place_pick') RETURNING id""",
                (ctx.owner_id, name, Jsonb({"phone_hmac": h, **link,
                                            "consent": {"purpose": a.purpose, "by": "user_selected_place"}})))
            node_id = (await cur.fetchone())["id"]
        out.append({"node_id": node_id, "name": name, "phone_e164": e164, "mobile": is_mobile(e164), "place_id": str(pid)})
    return out


class CompareQuotesIn(_In):
    quotes: list[dict]
    role_scope: str = "personal"


@register("compare_quotes", Level.L1, CompareQuotesIn,
          "karsilastirma karti; vekilin onerisi acik cekirdek kuralindan (model yok), son soz kullanicida")
async def compare_quotes(ctx: ToolContext, a: CompareQuotesIn) -> CardEnvelope:
    items = []
    for q in a.quotes:
        ans = (q["payload"] or {}).get("answers", {})
        price = (ans.get("price") or {}).get("value")
        when = (ans.get("when") or {}).get("value")
        items.append({
            "id": str(q["id"]),
            "provider": q.get("provider_name") or "Bilinmeyen",
            "price": price, "currency": "TRY",
            "when": actions.when_label(when) or "-", "when_key": when if actions.when_label(when) else None,
            "verified": bool(q["verified"]),
            "label": "doğrulanmış" if q["verified"] else "doğrulanmamış",
            "received_at": q["created_at"].isoformat(),
        })
    return core_cards.comparison_card(ctx.intent_id, a.role_scope, items,
                                      timedelta(hours=get_settings().card_ttl_hours),
                                      urgent=await _urgent(ctx), steps=await _has_steps(ctx))


async def _has_steps(ctx: ToolContext) -> bool:
    """Secimden sonra iki tarafin onaylayacagi adim var mi (islem sozlugu); yoksa secim isi hemen kapatir."""
    cur = await ctx.conn.execute(
        "SELECT coalesce(constraints ->> 'route', kind) AS k FROM core.intents WHERE owner_id = %s AND id = %s",
        (ctx.owner_id, ctx.intent_id))
    r = await cur.fetchone()
    return bool(r and actions.after_steps(r["k"]))


async def _urgent(ctx: ToolContext) -> bool:
    return await intent_urgent(ctx.conn, ctx.owner_id, ctx.intent_id) if ctx.intent_id else False


async def intent_urgent(conn, owner_id, intent_id) -> bool:
    """Is acil mi: kullanicinin kendi soyledigi zaman (metinde bugun/yarin ya da kartta "Bugun"/"Acil" secenegi),
    ya da on suzgecin onayli aciliyet sinyali (anahtar degil, sinyalin kendi degeri; 026)."""
    cur = await conn.execute(
        """SELECT coalesce((i.constraints ->> 'priority')::int, 9) <= 2
                  OR EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(i.constraints -> 'answers', '[]')) a
                              WHERE a ->> 'raw' IN ('today', 'urgent', 'emergency'))
                  OR EXISTS (SELECT 1 FROM core.nodes s
                              WHERE s.owner_id IS NULL AND s.kind = 'signal' AND s.status = 'active'
                                AND s.name = i.constraints #>> '{signals,urgency}'
                                AND s.attributes ->> 'value' IN ('high', 'emergency')) AS u
             FROM core.intents i WHERE i.owner_id = %s AND i.id = %s""", (owner_id, intent_id))
    r = await cur.fetchone()
    return bool(r and r["u"])


# ---------------------------------------------------------------------------
# L2 (dogrulanmis kullanici; gelistirmede N3_DEV_ALLOW_UNVERIFIED_L2)
# ---------------------------------------------------------------------------
class ShareField(_In):
    label: Annotated[str, Field(max_length=80)]
    value: Annotated[str, Field(max_length=200)]


class CreateQuoteRequestIn(_In):
    share_fields: Annotated[list[ShareField], Field(max_length=12)]


@register("create_quote_request", Level.L2, CreateQuoteRequestIn, "teklif istegi (gonderilmez)")
async def create_quote_request(ctx: ToolContext, a: CreateQuoteRequestIn) -> UUID:
    return await _event(ctx, "quote_request_created",
                        {"share_fields": [f.model_dump() for f in a.share_fields]})


def _route(v: str) -> str:
    """Yol, etkin islem sozlugunden (031); sabit liste yok."""
    if v not in routes():
        raise ValueError("bilinmeyen yol")
    return v


Route = Annotated[str, AfterValidator(_route)]


class MagicLinkIn(_In):
    provider_node_id: UUID
    quote_request_id: UUID
    shared_text: Annotated[str, Field(max_length=280)]
    route: Route = "get_service"
    want: Annotated[str, Field(max_length=700)] = ""      # yalniz bu kisiden istenen urun, hizmet ve gun (places/ask.py)


@register("generate_magic_link", Level.L2, MagicLinkIn, "tek kullanimlik, sureli, niyete kapsamli baglanti")
async def generate_magic_link(ctx: ToolContext, a: MagicLinkIn) -> str:
    s = get_settings()
    ttl = timedelta(hours=s.magic_link_ttl_hours)
    token = secrets.token_urlsafe(32)  # 256 bit (Anayasa 14.3a: >= 128)
    card = core_cards.provider_quote_card(ctx.intent_id, f"{a.want}; {a.shared_text}" if a.want else a.shared_text, ttl, journey_for(a.route), a.route)
    await ctx.conn.execute(
        """INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
           VALUES (%s,%s,%s,'magic_link',ARRAY['submit_quote'],%s,%s)""",
        (ctx.owner_id, ctx.intent_id, token_hash(token),
         Jsonb({"card": card.model_dump(mode="json", by_alias=True),
                "provider_node_id": str(a.provider_node_id), **({"want": a.want} if a.want else {}),
                "quote_request_id": str(a.quote_request_id)}),
         datetime.now(timezone.utc) + ttl),
    )
    return f"{s.public_base_url.rstrip('/')}/q/{token}"


class WaLinkIn(_In):
    phone_e164: str = Field(pattern=r"^\+905\d{9}$")
    name: Annotated[str, Field(max_length=80)]
    link: str
    route: Route = "get_service"


@register("build_wa_link", Level.L2, WaLinkIn, "wa.me baglantisi; gonderen kullanicinin kendisidir (L3 kullanici eylemi)")
async def build_wa_link(ctx: ToolContext, a: WaLinkIn) -> str:
    msg = (f"Merhaba {a.name}, cesitliilanlar.com üzerinden {journey_for(a.route).wa_text}. "
           f"Teklifinizi buradan iletebilirsiniz: {a.link}")
    return f"https://wa.me/{a.phone_e164.lstrip('+')}?text={quote(msg)}"
