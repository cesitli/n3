"""Isler (vekil gorunumu): kullanicinin talepleri, her birinin "is karti" ve plani.

Plan adimlari ve durumlari cekirdekte, niyetin asamasindan (phase) ve kayitlardan TURETILIR;
model plan kurmaz, adimi tamamlandi saymaz (Anayasa 1.1). Bu modul yalniz okur (L0).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import UUID

from psycopg import AsyncConnection

from app import actions
from app.agent.flow import FlowError, load_card
from app.agent.journeys import journey_for, routes
from app.agent.roles import display
from app.cards.schema import CardEnvelope
from app.config import get_settings
from app.llm.client import get_provider

CLOSED = ("closed", "failed", "expired", "cancelled")
LIVE_CARD_PHASES = ("collect", "confirm", "pick_providers")
# Taslak: ozeti henuz onaylanmamis is. draft_ttl_hours boyunca dokunulmazsa Arsiv'de sayilir (kayit degismez,
# yalniz listeden cikar). Ise donmek (acmak, cevaplamak, Geri al) updated_at'i yeniler ve is geri gelir.
DRAFT_PHASES = ("collect", "confirm")
_ARCHIVED = "(i.phase = ANY(%(drafts)s) AND i.updated_at < now() - make_interval(hours => %(draft_h)s))"


def card_is_stale(card: CardEnvelope, phase: str) -> bool:
    """Bekleyen kart yenilenmeli mi: suresi dolmus (cevap reddedilir) ya da model o an yokken
    gosterilmis yedek kart ("Ne yapmak istiyorsunuz?") ve model artik calisiyor."""
    if card.expires_at <= datetime.now(timezone.utc):
        return True
    return phase == "collect" and card.provenance.source == "fallback" and get_provider().name != "fake"

_COUNTS = """
  (SELECT count(*) FROM core.auth_tokens t
    WHERE t.owner_id = i.owner_id AND t.intent_id = i.id AND t.token_type = 'magic_link') AS links,
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'quote_submitted') AS quotes,
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'booking_requested') AS booking_requests,
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'interest_received') AS interests
"""

_ROLE = """
  (SELECT r.name FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
    WHERE e.id = i.role_edge_id AND e.owner_id = i.owner_id) AS role_name,
  (SELECT r.attributes ->> 'label' FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
    WHERE e.id = i.role_edge_id AND e.owner_id = i.owner_id) AS role_label
"""

# Asama -> kullaniciya gorunen durum cumlesi (vekilin agzindan)
_STATUS = {
    "collect": "Birkaç bilgi eksik, seninle tamamlıyorum.",
    "confirm": "Hazır. Özete bir bakıp onaylaman yeterli.",
    "pick_providers": "Kimlere soracağımızı seçmen gerekiyor.",
    "awaiting_quotes": "Bağlantılar hazır. Teklifleri bekliyorum.",
    "setup": "İşletme sayfanı kurmamız gerekiyor.",
    "booking_live": "İşletme sayfan yayında.",
}


def _route(kind: str | None) -> str:
    """Isin yolu: etkin bir talep yoluysa kendisi; degilse (eski/kontrol turu) yol metninin anahtari."""
    return kind if kind and kind in routes() else journey_for(kind).key


def booking_plan(phase: str | None, pending: int) -> list[dict]:
    """Isletme sayfasi plani."""
    live = phase == "booking_live"
    steps = [
        ("İsteğini anladım: müşterilerin sana ulaşabilsin", True, False),
        ("İşletme sayfanı kur: sundukların, fiyatlar, çalışma saatleri, konum", live, not live),
        ("Yayınla ve bağlantını paylaş", live, False),
        (f"{pending} randevu isteği onayını bekliyor" if pending else "Gelen istekleri yanıtla", False, live),
    ]
    return [{"label": label, "status": "done" if done else ("now" if now else "next")} for label, done, now in steps]


def listing_plan(phase: str | None, listed: bool, interests: int, links: int, quotes: int) -> list[dict]:
    """Satan/sunan icin plan: ana yol ilan. Tanidiklara teklif baglantisi isteğe bağlı bir yan yol."""
    order = ["collect", "confirm", "pick_providers", "awaiting_quotes"]
    at = order.index(phase) if phase in order else 0
    out_ = listed or links > 0
    got = interests + quotes
    steps = [
        ("İsteğini anladım", True, False),
        ("Eksik bilgileri tamamlayalım", at > 0, at == 0),
        ("Özeti onayla", at > 1, at == 1),
        ("İlanını yayınla (istersen tanıdıklarına da gönder)", out_, at >= 2 and not out_),
        (f"{got} ilgi ve teklif geldi, değerlendir" if got else "İlgilenenleri ve teklifleri değerlendir",
         False, out_),
    ]
    return [{"label": label, "status": "done" if done else ("now" if now else "next")} for label, done, now in steps]


def plan_steps(phase: str | None, links: int, quotes: int, route: str, *, listed: bool = False,
               interests: int = 0) -> list[dict]:
    """Vekilin plani. status: done | now | next. Tamamen cekirdek kurali."""
    if actions.is_listing(route):
        return listing_plan(phase, listed, interests, links, quotes)
    who = actions.counterpart(route)   # islem sozlugunden: "ustalardan", "işletmelerden" ...
    order = ["collect", "confirm", "pick_providers", "awaiting_quotes"]
    at = order.index(phase) if phase in order else 0
    steps = [
        ("İsteğini anladım", True, False),
        ("Eksik bilgileri tamamlayalım", at > 0, at == 0),
        ("Özeti onayla", at > 1, at == 1),
        (f"Platformdaki veya rehberindeki {who} teklif iste", links > 0, at == 2),
        ("Gelen teklifleri karşılaştır", False, links > 0),
    ]
    out = [{"label": label, "status": "done" if done else ("now" if now else "next")}
           for label, done, now in steps]
    if quotes:
        out[-1]["label"] = f"{quotes} teklif geldi, karşılaştır"
    return out


def status_line(phase: str | None, links: int, quotes: int, *, route: str = "", listed: bool = False,
                interests: int = 0) -> str:
    if quotes:
        return f"{quotes} teklif geldi."
    if actions.is_listing(route) and phase in ("pick_providers", "awaiting_quotes"):
        if interests:
            return f"{interests} kişi ilanınla ilgilendi."
        if listed:
            return "İlanın yayında. İlgilenenleri bekliyorum."
        return "Hazır. İlanını yayınlaman yeterli."
    if phase == "awaiting_quotes" and links:
        return f"{links} bağlantı hazırlandı. Teklifleri bekliyorum."
    return _STATUS.get(phase or "", "Üzerinde çalışıyorum.")


def _progress(steps: list[dict]) -> int:
    done = sum(1 for s in steps if s["status"] == "done")
    return round(100 * done / len(steps))


def _norm(v: object) -> str:
    return " ".join(str(v).casefold().replace("ı", "i").split())


def nice_value(v: object) -> str:
    """Gorunen deger: uzun sayilar binlik noktali ("2100000 - 2400000 TL" -> "2.100.000 - 2.400.000 TL").
    4 haneli sayilar (yil gibi) olduklari gibi kalir."""
    return re.sub(r"(?<![\d.,])\d{5,}(?![\d,])", lambda m: f"{int(m.group(0)):,}".replace(",", "."), str(v))


def _known(constraints: dict) -> list[dict]:
    """Is kartinda gorunen bilgiler: kullanicinin cevaplari (+ modelin cumleden anladiklari, oneri olarak).
    Modelin anladigi bir bilgi cevaplarda ya da basliktaki cumlede zaten varsa tekrar gosterilmez."""
    out = []
    said = [_norm(constraints.get("first_message") or "")]
    for a in constraints.get("answers", []) or []:
        if a.get("value") in (None, ""):
            continue
        said.append(_norm(a.get("label", "")) + " " + _norm(a["value"]))
        out.append({"label": str(a.get("label", ""))[:80], "value": nice_value(a["value"])[:200],
                    "shared": bool(a.get("shared")), "source": "answer"})
    blob = " | ".join(said)

    def dup(v: object) -> bool:
        n = _norm(v)
        if not n:
            return True
        if n in blob or n[:5] in blob:  # "araba" ~ "arabami", "satmak" ~ "satmak istiyorum"
            return True
        digits = re.sub(r"\D", "", n)  # 220000 ~ "220000 km"
        return bool(digits) and digits in re.sub(r"\D", " ", blob).split()

    names = {"object": "Nesne", "action": "Eylem", "need": "İhtiyaç"}
    for k, v in (constraints.get("matrix") or {}).items():
        if k in names and v and not dup(v):
            out.append({"label": names[k], "value": str(v)[:200], "shared": False, "source": "understood"})
    for k, v in list((constraints.get("facts") or {}).items())[:8]:
        if isinstance(v, bool) or v in ("", None) or dup(v):
            continue
        out.append({"label": str(k).replace("_", " ").capitalize()[:80], "value": str(v)[:200],
                    "shared": False, "source": "understood"})
    return out


def job_title(constraints: dict, goal_summary: str) -> str:
    """Kullaniciya gorunen baslik: kullanicinin kendi cumlesi (maskelenmis), modelin ic ozeti degil."""
    t = " ".join(str(constraints.get("title") or constraints.get("first_message") or goal_summary or "").split())
    if len(t) > 60:
        t = t[:59].rsplit(" ", 1)[0] + "…"
    if not t:
        return "İsimsiz iş"
    first = "İ" if t[0] == "i" else ("I" if t[0] == "ı" else t[0].upper())
    return first + t[1:]


async def close_job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Isi kapatir (kullanici eylemi, geri alinamaz ama veri silinmez). Acik baglantilar iptal edilir.
    030 kuruluysa "Vazgectim" sonucuyla kapanir (sonuc kaydi + olay); degilse eski yol."""
    from app.agent import outcomes  # dongusel ice aktarmayi onler

    if await outcomes.available(conn):
        try:
            await outcomes.close_intent(conn, owner_id, intent_id, outcomes.GAVE_UP)
        except outcomes.OutcomeError as e:
            raise FlowError("iş bulunamadı", 404) if e.status in (404, 409) else FlowError(str(e), e.status) from e
        return
    cur = await conn.execute(
        """UPDATE core.intents SET state = 'cancelled'
            WHERE id = %s AND owner_id = %s AND state NOT IN ('closed','failed','expired','cancelled')
           RETURNING id""",
        (intent_id, owner_id),
    )
    if not await cur.fetchone():
        raise FlowError("iş bulunamadı", 404)
    await conn.execute(
        """UPDATE core.auth_tokens SET revoked_at = now()
            WHERE owner_id = %s AND intent_id = %s AND token_type = 'magic_link'
              AND used_at IS NULL AND revoked_at IS NULL""",
        (owner_id, intent_id),
    )
    from app.agent.match import archive_for_intent  # dongusel ice aktarmayi onler

    await archive_for_intent(conn, owner_id, intent_id)  # gorunurluk de kalkar (13.11)
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound','intent_cancelled','{}'::jsonb)""",
        (owner_id, intent_id),
    )


def _summary_row(r: dict) -> dict:
    cons = r["constraints"] or {}
    route = cons.get("route") or r["kind"]
    links, quotes = int(r["links"]), int(r["quotes"])
    if r["kind"] == "offer_booking":
        n = int(r.get("booking_requests") or 0)
        steps = booking_plan(r["phase"], 0)
        status = status_line(r["phase"], 0, 0) + (f" {n} randevu isteği geldi." if n else "")
    else:
        key, listed, ints = _route(route), bool(cons.get("listing_id")), int(r.get("interests") or 0)
        steps = plan_steps(r["phase"], links, quotes, key, listed=listed, interests=ints)
        status = status_line(r["phase"], links, quotes, route=key, listed=listed, interests=ints)
    return {"intent_id": str(r["id"]), "title": job_title(cons, r["goal_summary"]), "phase": r["phase"],
            "status": status, "progress": _progress(steps),
            "links": links, "quotes": quotes, "updated_at": r["updated_at"].isoformat(),
            "role": display(r.get("role_name"), r.get("role_label")), "when": cons.get("when"),
            "matrix": cons.get("matrix") or {},
            "supply": actions.is_listing(_route(route)) if r["kind"] != "offer_booking" else False,
            "listed": bool(cons.get("listing_id")),
            "has_card": bool(cons.get("current_card_id")), "archived": bool(r.get("archived")),
            # Isin urettikleri (teklif, baglanti, ilan, ilgilenen): rozet sayisi; ayrinti /v1/jobs/{id}/outputs
            "outputs": quotes + links + int(r.get("interests") or 0) + (1 if cons.get("listing_id") else 0)}


def _draft_params() -> dict:
    return {"drafts": list(DRAFT_PHASES), "draft_h": get_settings().draft_ttl_hours}


async def list_jobs(conn: AsyncConnection, owner_id: UUID, limit: int = 10, *, archived: bool = False) -> list[dict]:
    """Suren isler; archived=True ise Arsiv (uzun suredir dokunulmayan taslaklar)."""
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.phase, i.goal_summary, i.constraints, i.updated_at, {_ARCHIVED} AS archived,
                   {_ROLE}, {_COUNTS}
              FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now()
               AND {_ARCHIVED} = %(archived)s
             ORDER BY coalesce((i.constraints ->> 'priority')::int, 9), i.updated_at DESC
             LIMIT %(lim)s""",
        {"me": owner_id, "closed": list(CLOSED), "archived": archived, "lim": limit, **_draft_params()},
    )
    return [_summary_row(r) for r in await cur.fetchall()]


async def count_archived(conn: AsyncConnection, owner_id: UUID) -> int:
    cur = await conn.execute(
        f"""SELECT count(*) AS n FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now() AND {_ARCHIVED}""",
        {"me": owner_id, "closed": list(CLOSED), **_draft_params()},
    )
    return int((await cur.fetchone())["n"])


async def restore_job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Arsivdeki taslagi geri alir: dokunmak (updated_at) yeterli."""
    cur = await conn.execute(
        """UPDATE core.intents SET constraints = constraints || jsonb_build_object('restored_at', now())
            WHERE id = %s AND owner_id = %s AND state NOT IN ('closed','failed','expired','cancelled')
           RETURNING id""",
        (intent_id, owner_id),
    )
    if not await cur.fetchone():
        raise FlowError("iş bulunamadı", 404)


async def job_detail(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.phase, i.state, i.goal_summary, i.constraints, i.updated_at,
                   {_ARCHIVED} AS archived, {_ROLE}, {_COUNTS}
              FROM core.intents i
             WHERE i.id = %(id)s AND i.owner_id = %(me)s""",
        {"id": intent_id, "me": owner_id, **_draft_params()},
    )
    r = await cur.fetchone()  # RLS: baskasinin niyeti hic gorunmez
    if not r or r["state"] in CLOSED:
        raise FlowError("iş bulunamadı", 404)
    cons = r["constraints"] or {}
    route = _route(cons.get("route") or r["kind"])
    links, quotes = int(r["links"]), int(r["quotes"])
    steps = plan_steps(r["phase"], links, quotes, route, listed=bool(cons.get("listing_id")),
                       interests=int(r.get("interests") or 0))
    if r["kind"] == "offer_booking":
        from app.agent.booking import KIND, business_bookings

        route = KIND
        lid = cons.get("listing_id")
        pending = [b for b in await business_bookings(conn, owner_id, UUID(lid)) if b["status"] == "pending"] if lid else []
        steps = booking_plan(r["phase"], len(pending))

    card, stale = None, False
    cid = cons.get("current_card_id")
    if r["phase"] in LIVE_CARD_PHASES and cid:
        try:
            env = await load_card(conn, owner_id, UUID(cid))
        except (FlowError, ValueError):
            env = None
        if env is not None and card_is_stale(env, r["phase"]):
            stale = True  # sayfa POST /v1/jobs/{id}/next ile yenisini ister
        elif env is not None:
            card = env.model_dump(mode="json", by_alias=True)

    from app.agent.booking import suggests_offer

    known = _known(cons) if r["kind"] != "offer_booking" else []
    return {**_summary_row(r), "route": route, "known": known, "plan": steps, "progress": _progress(steps),
            "card": card, "card_stale": stale, "suggest_offer_booking": suggests_offer(r)}
