"""Haberler: karsi tarafin yaptigi, suresi dolan ya da kisiyi bekleyen her sey, iki tarafa da bir kez soylenir.

Hangi olayin haber oldugu ve cumlesi sozluktedir (db/seed/news.json); kod is turu bilmez. Haber her zaman kaydin su anki
halinden kurulur: istek onaylandiysa "onayini bekliyor" denmez, iptal edildiyse eski saat hatirlatilmaz. Uc kaynak vardir:
  * olaylar: karsi tarafin yaptiklari (core.events), kaydi ve durumuyla birlikte,
  * sureler: yaklasan randevu, cevap bekleyen istek, biten ilan (kayitlardan okunur, ayrica yazilmaz),
  * teklif toplayan isler (app/agent/bidding.py) ve okunmamis konusmalar.
Gorulen haber 'news_seen' olayiyla isaretlenir: (anahtar, damga). Ayni kayitta yeni bir sey olunca damga degisir, yeniden soylenir.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import lexicon
from app.agent import bidding
from app.agent.flow import FlowError
from app.cards.core_cards import tl

log = logging.getLogger("n3.news")

TZ = bidding.TZ
MAX = 30                       # bir kerede en cok haber; ekranda ilk ucu acik durur
SOON, HURRY = timedelta(hours=24), timedelta(hours=3)
LISTING_SOON = timedelta(days=3)
_MONTHS = bidding._MONTHS
_DAYS = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
_MISSING = (errors.UndefinedTable, errors.UndefinedFunction, errors.UndefinedColumn, errors.InsufficientPrivilege)


@lru_cache(maxsize=1)
def book() -> dict:
    return lexicon.seed_json("news.json")


# ---------------------------------------------------------------------------
# Yazi
# ---------------------------------------------------------------------------
def _day(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]}"


def _near(t: datetime) -> str:
    """Bugun, yarin ya da gunun kendisi (Turkiye saatiyle)."""
    d, today = t.astimezone(TZ).date(), datetime.now(TZ).date()
    return {0: "Bugün", 1: "Yarın"}.get((d - today).days, _day(d))


def _when(b: dict) -> str:
    a = b["starts_at"].astimezone(TZ)
    if b.get("kind") == "rental":
        last = b["ends_at"].astimezone(TZ)
        last = last - timedelta(days=1) if last.hour == 0 and last.date() > a.date() else last
        return _day(a.date()) if last.date() == a.date() else f"{_day(a.date())} - {_day(last.date())}"
    return f"{_day(a.date())} {_DAYS[a.weekday()]} {a:%H:%M}"


def _short(v: Any, n: int = 80) -> str:
    t = " ".join(str(v or "").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _fits(cond: dict | None, x: dict) -> bool:
    """Kosul: true/false alanin dolu olup olmadigina, digerleri degerine bakar."""
    return all(bool(x.get(k)) is v if isinstance(v, bool) else x.get(k) in v if isinstance(v, list) else x.get(k) == v for k, v in (cond or {}).items())


def sentence(spec: dict, x: dict, n: int = 1) -> str | None:
    """Uyan ilk satirin cumlesi; hicbiri uymuyorsa haber yoktur."""
    row = next((r for r in spec["say"] if _fits(r.get("if"), x)), None)
    if row is None:
        return None
    text = spec["many"] if n > 1 and spec.get("many") else row["say"]
    return text.format_map({**x, "n": n})


def _say(key: str, **x: Any) -> str:
    return book()["remind"][key].format_map(x)


# ---------------------------------------------------------------------------
# Kayitlar: haberin anlattigi randevu, siparis ve is
# ---------------------------------------------------------------------------
def _booking(b: dict, me: UUID) -> dict:
    biz = b["owner_id"] == me
    st = b["status"]
    return {"id": str(b["id"]), "biz": biz, "status": "expired" if st == "pending" and b["hold_until"] <= datetime.now(timezone.utc) else st,
            "kind": b.get("kind") or "slot", "who": _short((b["contact"] or {}).get("name") if biz else b["page"], 60) or ("Müşterin" if biz else "İşletme"),
            "what": _short(" + ".join(str(s.get("name") or "") for s in b["services"]), 90), "when": _when(b),
            "title": _short(b["page"] if biz else " + ".join(str(s.get("name") or "") for s in b["services"]), 60) or "Randevu", "auto": bool(b.get("auto")), "moves": bool(b.get("moves")), "starts_at": b["starts_at"], "hold_until": b["hold_until"],
            "href": f"/takvim?sayfa={b['listing_id']}&gun={b['starts_at'].astimezone(TZ).date()}" if biz else "/panelim?bolum=my_bookings"}


async def _bookings(conn: AsyncConnection, me: UUID, ids: list[UUID]) -> dict[str, dict]:
    """Haberi olan randevular; ayrica suresi yaklasan ya da yeni dolanlar."""
    cur = await conn.execute(
        """SELECT b.*, n.name AS page FROM core.bookings b LEFT JOIN core.nodes n ON n.id = b.listing_id
            WHERE (b.owner_id = %(me)s OR b.customer_id = %(me)s)
              AND (b.id = ANY(%(ids)s) OR (b.status = 'confirmed' AND b.starts_at BETWEEN now() AND now() + %(soon)s)
                   OR (b.status = 'pending' AND b.hold_until > now() - make_interval(days => 2)))
            ORDER BY b.starts_at LIMIT 200""", {"me": me, "ids": ids, "soon": SOON})
    return {str(b["id"]): _booking(b, me) for b in await cur.fetchall()}


def _order(o: dict, me: UUID) -> dict:
    biz, items = o["owner_id"] == me, o["items"]
    first = items[0] if items else {}
    deal, st = "ship_days" in (o.get("terms") or {}), o["status"]
    what = _short(first.get("name"), 70) + (f" ve {len(items) - 1} ürün daha" if len(items) > 1 else f", {first['qty']} adet" if (first.get("qty") or 1) > 1 else "")
    ret = o.get("return_req")
    return {"id": str(o["id"]), "biz": biz, "status": "expired" if st == "pending" and o["hold_until"] <= datetime.now(timezone.utc) else st, "deal": deal,
            "who": _short((o["contact"] or {}).get("name") if biz else None if deal else o["page"], 60) or ("Müşterin" if biz else "Satıcı"), "what": what or "ürün",
            "title": _short(o["page"], 60) or "Sipariş", "shipped": bool(o.get("shipment")), "mail": bool((o.get("delivery") or {}).get("city")),
            "returning": bool(ret) and "rejected_at" not in (ret or {}) and st in ("accepted", "fulfilled"), "hold_until": o["hold_until"],
            "listing_id": str(o["listing_id"]), "job": str(o["owner_intent_id"]) if o.get("owner_intent_id") else None,
            "href": "" if biz else "/panelim?bolum=my_orders"}


async def _orders(conn: AsyncConnection, me: UUID, ids: list[UUID]) -> dict[str, dict]:
    cur = await conn.execute(
        """SELECT o.*, n.name AS page FROM core.shop_orders o LEFT JOIN core.nodes n ON n.id = o.listing_id
            WHERE (o.owner_id = %(me)s OR o.customer_id = %(me)s)
              AND (o.id = ANY(%(ids)s) OR (o.status = 'pending' AND o.hold_until > now() - make_interval(days => 2)))
            ORDER BY o.created_at DESC LIMIT 200""", {"me": me, "ids": ids})
    return {str(o["id"]): _order(o, me) for o in await cur.fetchall()}


async def _jobs(conn: AsyncConnection, me: UUID, ids: list[UUID]) -> dict[str, dict]:
    from app.agent.jobs import job_title
    from app.agent.match import _CLOSED

    cur = await conn.execute("""SELECT id, state, constraints, goal_summary, ttl_expires_at > now() AS live FROM core.intents
                                 WHERE owner_id = %s AND id = ANY(%s)""", (me, ids))
    return {str(r["id"]): {"title": job_title(r["constraints"] or {}, r["goal_summary"]), "href": f"/is/{r['id']}", "constraints": r["constraints"] or {},
                           "open": r["live"] and r["state"] not in _CLOSED} for r in await cur.fetchall()}


async def _pages(conn: AsyncConnection, me: UUID, listings: set[str]) -> dict[str, str]:
    """Kaydin (sayfa, ilan) yonetildigi is."""
    if not listings:
        return {}
    cur = await conn.execute("""SELECT id, constraints ->> 'listing_id' AS l FROM core.intents
                                 WHERE owner_id = %s AND constraints ->> 'listing_id' = ANY(%s) ORDER BY updated_at""", (me, list(listings)))
    return {r["l"]: f"/is/{r['id']}" for r in await cur.fetchall()}


# ---------------------------------------------------------------------------
# Olaylardan gelen haberler
# ---------------------------------------------------------------------------
def _uuids(rows: list[dict], field: str) -> list[UUID]:
    out = set()
    for r in rows:
        try:
            out.add(UUID(str(r["payload"].get(field))))
        except ValueError:
            continue
    return list(out)


async def _told(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Karsi tarafin ya da sistemin yazdigi olaylar, yenisi once. Kisinin kendi yaptigi haber degildir."""
    b = book()
    cur = await conn.execute(
        """SELECT e.id, e.kind, e.intent_id, e.payload, e.created_at, n.name AS provider FROM core.events e
             LEFT JOIN core.auth_tokens t ON e.kind = 'quote_submitted' AND t.owner_id = e.owner_id AND t.id::text = e.external_ref_id
             LEFT JOIN core.nodes n ON n.owner_id = e.owner_id AND n.id::text = coalesce(t.meta ->> 'provider_node_id', e.payload ->> 'room')
            WHERE e.owner_id = %(me)s AND e.kind = ANY(%(kinds)s) AND e.created_at > now() - make_interval(days => %(days)s)
              AND NOT (e.actor_kind = 'user' AND e.actor_node_id IS NOT DISTINCT FROM %(me)s)
            ORDER BY e.created_at DESC LIMIT 300""", {"me": me, "kinds": list(b["events"]), "days": b["days"]})
    return list(await cur.fetchall())


def _stamp(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")      # sabit boy: yazi sirasi zaman sirasidir


def _event_news(rows: list[dict], about: dict[str, dict[str, dict]], pages: dict[str, str], seen: dict[str, str]) -> list[dict]:
    """Ayni kaydin haberleri tek satirdir: yalniz sonuncusu soylenir."""
    groups: dict[str, list[dict]] = {}
    for e in rows:
        spec, p = book()["events"][e["kind"]], e["payload"]
        ref = {"booking": p.get("booking_id"), "order": p.get("order_id"), "job": f"{e['intent_id']}:{p.get(spec.get('ref')) or ''}"}.get(
            spec["about"], p.get(spec.get("ref")) or ("" if spec.get("group") else e["id"]))
        name = spec["about"] if spec["about"] in ("booking", "order") else spec.get("group") or e["kind"]
        groups.setdefault(f"{name}:{ref}"[:120], []).append(e)
    out = []
    for key, es in groups.items():
        e, spec = es[0], book()["events"][es[0]["kind"]]
        p, stamp = e["payload"], _stamp(e["created_at"])
        if seen.get(key, "") >= stamp:
            continue
        rec = about.get(spec["about"], {}).get(str(p.get("booking_id") or p.get("order_id") if spec["about"] in ("booking", "order") else e["intent_id"]))
        if spec["about"] in ("booking", "order", "job") and (rec is None or rec.get("open") is False):
            continue
        x: dict[str, Any] = {k: v for k, v in p.items() if isinstance(v, (str, int, float, bool))}
        if spec["about"] == "job":
            x["who"] = _short(e["provider"] or p.get("name"), 60) or "Karşı taraf"
            price = ((p.get("answers") or {}).get("price") or {}).get("value")
            x["text"], x["price"] = _short(p.get("text"), 90), tl(price) if isinstance(price, (int, float)) else ""
            read = ((rec["constraints"].get("rooms") or {}).get(str(p.get("room"))) or {}).get("seen")
            if e["kind"] == "room_msg" and read and datetime.fromisoformat(read) >= e["created_at"]:      # konusma baska yerden okundu
                continue
            steps = (rec["constraints"].get("match") or {}).get("steps") or []
            x["step_label"] = next((s.get("label") for s in steps if isinstance(s, dict) and s.get("id") == p.get("step")), "")
        x |= {k: v for k, v in (rec or {}).items() if k != "constraints"}
        x["reason"] = (_short(p.get("reason"), 200).rstrip(".") + ".") if p.get("reason") else ""
        if p.get("amount_kurus"):
            x["amount"] = tl(int(p["amount_kurus"]) / 100)
        fresh = [y for y in es if _stamp(y["created_at"]) > seen.get(key, "") and _fits_any(spec, y["payload"])]
        if (say := sentence(spec, x, len(fresh))) is None:
            continue
        out.append({"key": key, "stamp": stamp, "say": say, "title": (rec or {}).get("title") or "", "at": e["created_at"],
                    "href": _href(rec, pages, p, spec)})
    return out


def _fits_any(spec: dict, p: dict) -> bool:
    """Bu olay kendi basina haber miydi (kisinin kendi mesaji sayiya katilmaz)."""
    return "side" not in p or any((r.get("if") or {}).get("side", p["side"]) == p["side"] for r in spec["say"])


def _href(rec: dict | None, pages: dict[str, str], p: dict, spec: dict) -> str:
    if rec and rec.get("href"):
        return rec["href"]
    if rec and rec.get("job"):
        return f"/is/{rec['job']}"
    return pages.get(str((rec or p).get("listing_id") or "")) or spec.get("href") or "/panelim"


# ---------------------------------------------------------------------------
# Surelerden gelen haberler: yaklasan, cevap bekleyen, suresi dolan
# ---------------------------------------------------------------------------
def _clock(t: datetime) -> str:
    return f"{_near(t).lower()} saat {t.astimezone(TZ):%H:%M}"


def _booking_news(bookings: dict[str, dict]) -> list[dict]:
    now, out = datetime.now(timezone.utc), []
    days: dict[date, list[dict]] = {}
    for b in bookings.values():
        t = b["starts_at"]
        if b["status"] == "confirmed" and now < t <= now + SOON:
            if b["biz"]:
                days.setdefault(t.astimezone(TZ).date(), []).append(b)
            else:      # bir gun kala ve iki saat kala
                out.append({"key": f"soon:{b['id']}", "stamp": f"{_stamp(t)}{':2' if t - now <= timedelta(hours=2) else ''}", "title": b["what"], "at": now, "href": b["href"],
                            "say": _say(f"{'rental' if b['kind'] == 'rental' else 'booking'}_soon", **b, day=_near(t), time=f"{t.astimezone(TZ):%H:%M}")})
        elif b["status"] == "pending" and b["biz"] and b["hold_until"] - now <= HURRY:
            out.append({"key": f"booking:{b['id']}", "stamp": "hurry", "title": b["title"], "at": now, "href": b["href"], "say": _say("booking_hurry", **b, until=_clock(b["hold_until"]))})
        elif b["status"] == "expired":
            out.append({"key": f"booking:{b['id']}", "stamp": "over", "title": b["title"], "at": b["hold_until"], "href": b["href"],
                        "say": _say("booking_over_business" if b["biz"] else "booking_over_mine", **b)})
    for d, bs in days.items():      # isletmeye gunun ozeti: her randevu ayri haber olmaz
        t = bs[0]["starts_at"]
        out.append({"key": "day", "stamp": d.isoformat(), "title": "Takvimin", "at": now, "href": bs[0]["href"],
                    "say": _say("booking_day" if len(bs) > 1 else "booking_day_one", day=_near(t), n=len(bs), time=f"{t.astimezone(TZ):%H:%M}", who=bs[0]["who"], what=bs[0]["what"])})
    return out


def _order_news(orders: dict[str, dict], pages: dict[str, str]) -> list[dict]:
    now, out = datetime.now(timezone.utc), []
    for o in orders.values():
        if o["deal"]:      # odemesi tamamlanmamis alisveris iki tarafa da haber degildir
            continue
        row = {"key": f"order:{o['id']}", "title": o["title"], "href": _href(o, pages, {}, {})}
        if o["status"] == "pending" and o["biz"] and o["hold_until"] - now <= HURRY:
            out.append({**row, "stamp": "hurry", "at": now, "say": _say("order_hurry", **o, until=_clock(o["hold_until"]))})
        elif o["status"] == "expired":
            out.append({**row, "stamp": "over", "at": o["hold_until"], "say": _say("order_over_business" if o["biz"] else "order_over_mine", **o)})
    return out


async def _talks(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Siparis ve randevu konusmalarinda okunmamis mesaj (115)."""
    from app.rooms import work

    return [{"key": f"talk:{r['kind']}:{r['ref']}", "stamp": f"{r['unread']}:{hashlib.sha256(str(r['last_text']).encode()).hexdigest()[:12]}", "title": "Konuşma",
             "at": datetime.now(timezone.utc), "href": f"/panelim?konusma={r['kind']}-{r['ref']}", "say": _say("talk", who=_short(r["name"], 60), text=_short(r["last_text"], 90))}
            for r in await work.inbox(conn)]


async def _results(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Gerceklesti mi sorusu: cevap verilmezse is sonucsuz kalir; son gun bir kez daha sorulur."""
    from app import results

    now = datetime.now(timezone.utc)
    return [{"key": f"ask:{r['result_id']}", "stamp": "last" if r["due_at"] and datetime.fromisoformat(r["due_at"]) - now <= SOON else "ask", "title": _short(r["business"], 60) or r["source_label"], "at": now,
             "href": "/panelim?bolum=results_pending", "say": _say("result", noun=r["source_label"])} for r in await results.pending(conn, 20)]


async def _waits(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Beklenen gun icin yer acildi (105)."""
    from app.agent.booking import waits

    return [{"key": f"wait:{w['id']}", "stamp": w["day"], "title": " + ".join(w["services"]), "at": datetime.now(timezone.utc), "href": f"/is/{w['listing_id']}",
             "say": _say("wait_open", who=_short(w["business"], 60) or "İşletme", when=w["label"])} for w in await waits(conn, me) if w["open"]]


async def _listings(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Yayini bitmek uzere olan ya da yeni biten ilan ve sayfalarim. Teklif toplayan ilanin bitisi kendi haberindedir."""
    from app.agent.match import _CLOSED

    cur = await conn.execute(
        """SELECT i.id, n.id AS listing, n.name, (n.attributes ->> 'expires_at')::timestamptz AS ends FROM core.intents i
             JOIN LATERAL (SELECT x.* FROM core.nodes x WHERE x.id = (i.constraints ->> 'listing_id')::uuid AND x.owner_id = i.owner_id OFFSET 0) n ON true
            WHERE i.owner_id = %(me)s AND i.constraints ? 'listing_id' AND NOT i.constraints ? 'bid' AND i.state <> ALL(%(closed)s)
              AND n.status = 'active' AND n.visibility = 'public' AND (n.attributes ->> 'expires_at')::timestamptz BETWEEN now() - interval '7 days' AND now() + %(soon)s
            ORDER BY ends LIMIT 10""", {"me": me, "closed": list(_CLOSED), "soon": LISTING_SOON})
    now, out = datetime.now(timezone.utc), []
    for r in await cur.fetchall():
        over = r["ends"] <= now
        out.append({"key": f"ends:{r['listing']}", "stamp": f"{_stamp(r['ends'])}{':over' if over else ''}", "title": "Yayın süresi", "at": r["ends"] if over else now, "href": f"/is/{r['id']}",
                    "say": _say("listing_ended" if over else "listing_ending", title=_short(r["name"], 60), day=_near(r["ends"]).lower())})
    return out


async def _team(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Cevap bekleyen izin istekleri (019)."""
    r = await (await conn.execute("SELECT count(*) AS n, max(created_at) AS at FROM core.staff_leaves WHERE owner_id = %s AND status = 'requested' AND ends_on >= current_date", (me,))).fetchone()
    return [{"key": "leave", "stamp": _stamp(r["at"]), "title": "Ekip", "at": r["at"], "href": "/izinler", "say": _say("leave", n=r["n"])}] if r["n"] else []


async def _workorders(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Musterinin baglantidan onayladigi is emirleri (024)."""
    cur = await conn.execute("""SELECT w.id, w.no, w.title, w.customer_name, e.created_at FROM core.work_order_events e JOIN core.work_orders w ON w.id = e.order_id
                                 WHERE w.owner_id = %s AND e.owner_id = w.owner_id AND e.kind = 'approved' AND e.actor_id IS NULL AND w.status NOT IN ('delivered', 'cancelled')
                                   AND w.approved_at IS NOT NULL AND e.created_at > now() - interval '14 days' ORDER BY e.created_at DESC LIMIT 10""", (me,))
    return [{"key": f"workorder:{r['id']}", "stamp": _stamp(r["created_at"]), "title": "İş emirleri", "at": r["created_at"], "href": "/is-emirleri",
             "say": _say("workorder", who=_short(r["customer_name"], 60) or "Müşterin", no=r["no"], what=_short(r["title"]))} for r in await cur.fetchall()]


async def _transfers(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Havalesine bakilan odeme (074): yatiran sonucunu bekliyor."""
    cur = await conn.execute("""SELECT id, status, amount_kurus, settled_at FROM core.payments WHERE owner_id = %s AND psp = 'havale' AND status IN ('succeeded', 'failed')
                                   AND settled_at > now() - interval '14 days' ORDER BY settled_at DESC LIMIT 5""", (me,))
    return [{"key": f"transfer:{r['id']}", "stamp": r["status"], "title": "Kredim", "at": r["settled_at"], "href": "/kredim",
             "say": _say("transfer_ok" if r["status"] == "succeeded" else "transfer_no", amount=tl(r["amount_kurus"] / 100))} for r in await cur.fetchall()]


async def _follow(conn: AsyncConnection, me: UUID) -> list[dict]:
    """Bugun aranacak musteriler (018)."""
    today = datetime.now(TZ).date()
    r = await (await conn.execute("SELECT count(*) AS n FROM core.customer_notes WHERE owner_id = %s AND follow_up <= %s AND forgotten_at IS NULL", (me, today))).fetchone()
    return [{"key": "follow", "stamp": today.isoformat(), "title": "Müşteri defterin", "at": datetime.now(timezone.utc), "href": "/musteriler", "say": _say("follow", n=r["n"])}] if r["n"] else []


# ---------------------------------------------------------------------------
# Hepsi
# ---------------------------------------------------------------------------
async def _part(conn: AsyncConnection, fn: Callable[[], Awaitable[Any]], empty: Any) -> Any:
    """Kurulmamis ya da hata veren bolum oburlerini durdurmaz; hata gunluge yazilir."""
    try:
        async with conn.transaction():
            return await fn()
    except (*_MISSING, FlowError):
        return empty
    except Exception:  # noqa: BLE001  tek bolumun hatasi butun haberleri gizlemez
        log.exception("haber bolumu okunamadi")
        return empty


async def _seen(conn: AsyncConnection, me: UUID) -> dict[str, str]:
    cur = await conn.execute("""SELECT DISTINCT ON (payload ->> 'key') payload ->> 'key' AS k, payload ->> 'stamp' AS s FROM core.events
                                 WHERE owner_id = %s AND kind = 'news_seen' AND created_at > now() - make_interval(days => 60)
                                 ORDER BY payload ->> 'key', created_at DESC, id DESC""", (me,))
    return {r["k"]: r["s"] for r in await cur.fetchall()}


async def _gather(conn: AsyncConnection, me: UUID) -> tuple[list[dict], bool]:
    """Gorulmemis haberler ve suren bir seyin olup olmadigi. calm: bekleyebilir, gece cihaza dusmez (app/push.py)."""
    seen = await _seen(conn, me)
    told = await _part(conn, lambda: _told(conn, me), [])
    bookings = await _part(conn, lambda: _bookings(conn, me, _uuids(told, "booking_id")), {})
    orders = await _part(conn, lambda: _orders(conn, me, _uuids(told, "order_id")), {})
    jobs = await _part(conn, lambda: _jobs(conn, me, list({e["intent_id"] for e in told if e["intent_id"]})), {})
    pages = await _pages(conn, me, {o["listing_id"] for o in orders.values() if o["biz"]} | {str(e["payload"]["listing_id"]) for e in told if e["payload"].get("listing_id")})
    timed = [{**x, "calm": not x["stamp"].endswith(":2")} for x in (*_booking_news(bookings), *_order_news(orders, pages))]
    later = {x["key"] for x in timed if x["key"].startswith(("booking:", "order:"))}      # ayni kaydin suresi doluyorsa ilk haberin yerine gecer
    found = [x for x in _event_news(told, {"booking": bookings, "order": orders, "job": jobs}, pages, seen) if x["key"] not in later] + timed
    for fn in (_talks, _workorders, _transfers):
        found += await _part(conn, lambda fn=fn: fn(conn, me), [])
    for fn in (_results, _waits, _listings, _team, _follow):
        found += [{**x, "calm": True} for x in await _part(conn, lambda fn=fn: fn(conn, me), [])]
    bids = await _part(conn, lambda: bidding.news(conn, me), {"news": [], "open": False})
    now = datetime.now(timezone.utc)
    out = [{**b, "key": f"bid:{b['listing_id']}", "stamp": b["key"], "at": now} for b in bids["news"]]
    rest = sorted((x for x in found if seen.get(x["key"]) != x["stamp"]), key=lambda x: x["at"], reverse=True)
    return [*out, *rest][:MAX], bids["open"] or bool(out or rest or bookings or orders)


def face(rows: list[dict]) -> list[dict]:
    return [{k: x[k] for k in ("key", "stamp", "say", "title", "href")} for x in rows]


async def collect(conn: AsyncConnection, me: UUID) -> list[dict]:
    return (await _gather(conn, me))[0]


async def news(conn: AsyncConnection, me: UUID) -> dict:
    """{"news": [{key, stamp, say, title, href}], "open": yeni haber gelebilir mi (sayfa acikken sorulsun mu)}."""
    rows, more = await _gather(conn, me)
    return {"news": face(rows), "open": more or await _waiting(conn, me)}


async def _waiting(conn: AsyncConnection, me: UUID) -> bool:
    """Karsi taraftan bir sey gelebilir mi: suren isi ya da ileri tarihli randevusu var."""
    cur = await conn.execute("""SELECT EXISTS (SELECT 1 FROM core.intents WHERE owner_id = %(me)s AND ttl_expires_at > now()
                                                  AND (state = 'awaiting_external' OR constraints ? 'listing_id') AND state NOT IN ('closed', 'failed', 'expired', 'cancelled'))
                                    OR EXISTS (SELECT 1 FROM core.bookings WHERE customer_id = %(me)s AND starts_at > now()) AS ok""", {"me": me})
    return bool((await cur.fetchone())["ok"])


async def mark(conn: AsyncConnection, me: UUID, key: str, stamp: str) -> None:
    """Kisi haberi gordu: ayni durum bir daha cikmaz. Kayitta yeni bir sey olunca damga degisir ve yeniden soylenir."""
    if key.startswith("bid:"):
        return await bidding.mark(conn, me, UUID(key[4:]))
    if (await _seen(conn, me)).get(key) != stamp:
        await conn.execute("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
                              VALUES (%s, 'user', 'app', 'internal', 'news_seen', %s)""", (me, Jsonb({"key": key, "stamp": stamp})))
