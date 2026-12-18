"""Modul eylemlerinin cekirdek karsiliklari. Her eylem modul kaydinda (app/modules/registry.py) bildirilir;
burada calisir. Okuma eylemi blok listesi dondurur; yazma eylemi yalniz onaylanmis planda calisir."""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app import modules
from app.agent.flow import FlowError
from app.places.tr import fold

MAX_STEPS = 3
PLAN_TTL = timedelta(hours=2)


@dataclass
class Page:
    """Kullanicinin yayindaki (ya da kurulumdaki) isletme sayfasi."""
    intent_id: UUID
    listing_id: UUID | None
    name: str
    caps: list[str]
    items: list[str]          # sunulanlar (secenekli kalem "Ad · Secenek")
    cfg: dict = field(default_factory=dict)


@dataclass
class Outcome:
    reply: str
    blocks: list[dict] = field(default_factory=list)


async def owner_pages(conn: AsyncConnection, owner_id: UUID) -> list[Page]:
    cur = await conn.execute(
        """SELECT id, constraints FROM core.intents
            WHERE owner_id = %s AND kind = 'offer_booking' AND constraints ? 'booking'
              AND state NOT IN ('closed','failed','expired','cancelled') AND ttl_expires_at > now()
            ORDER BY updated_at DESC LIMIT 5""", (owner_id,))
    out = []
    for r in await cur.fetchall():
        c = r["constraints"] or {}
        b = c.get("booking") or {}
        items = []
        for s in b.get("services", []):
            vs = [v.get("name") for v in s.get("variants", []) if v.get("name")]
            items += [f"{s['name']} · {v}" for v in vs] if vs else [s["name"]]
        out.append(Page(intent_id=r["id"], listing_id=UUID(c["listing_id"]) if c.get("listing_id") else None,
                        name=b.get("business_name") or "Sayfan", caps=list(b.get("capabilities") or []),
                        items=items[:60], cfg=b))
    return out


def model_actions(pages: list[Page]) -> list[dict]:
    """Modele verilecek eylem listesi (yalniz bu kullanicinin acik modulleri)."""
    keys = {c for p in pages for c in p.caps}
    return [{"eylem": a.name, "ne": a.summary, **({"onay_gerekir": True} if a.write else {}),
             **({"arguman": dict(a.args)} if a.args else {})} for a in modules.actions_for(keys)]


def _page(pages: list[Page]) -> Page:
    return next((p for p in pages if p.listing_id), pages[0])


def _match_item(p: Page, name: str) -> str | None:
    want = fold(name or "")
    exact = [i for i in p.items if fold(i) == want]
    if exact:
        return exact[0]
    near = [i for i in p.items if want and (want in fold(i) or fold(i) in want)]
    return near[0] if len(near) == 1 else None


# ---------------------------------------------------------------------------
# Okuma eylemleri
# ---------------------------------------------------------------------------
async def _booking_requests(conn, owner_id, pages, args) -> Outcome:
    from app.agent.booking import business_bookings

    p = _page(pages)
    rows = await business_bookings(conn, owner_id, p.listing_id)
    pend = sum(1 for b in rows if b["status"] == "pending")
    slots = "booking" in p.caps
    return Outcome(f"{p.name}: {pend} istek onayını bekliyor." if pend else f"{p.name}: bekleyen istek yok.",
                   [{"type": "booking_requests", "id": "booking_requests", "slots": slots, "data": rows}])


async def _order_requests(conn, owner_id, pages, args) -> Outcome:
    from app.agent.orders import business_orders

    p = _page(pages)
    rows = await business_orders(conn, owner_id, p.listing_id)
    pend = sum(1 for o in rows if o["status"] == "pending")
    return Outcome(f"{p.name}: {pend} sipariş onayını bekliyor." if pend else f"{p.name}: bekleyen sipariş yok.",
                   [{"type": "order_requests", "id": "order_requests", "data": rows}])


async def _reviews_list(conn, owner_id, pages, args) -> Outcome:
    from app.agent.reviews import for_business

    p = _page(pages)
    rows = await for_business(conn, owner_id, p.listing_id)
    return Outcome(f"{p.name}: {len(rows)} yorum." if rows else f"{p.name}: henüz yorum yok.",
                   [{"type": "owner_reviews", "id": "owner_reviews", "data": rows}] if rows else [])


async def _page_status(conn, owner_id, pages, args) -> Outcome:
    from app.agent.booking import business_bookings, share_url

    p = _page(pages)
    rows = await business_bookings(conn, owner_id, p.listing_id) if p.listing_id else []
    pend = sum(1 for b in rows if b["status"] == "pending")
    labels = [m.label for c in p.caps if (m := modules.get(c))]
    facts = [{"k": "Durum", "v": "Yayında" if p.listing_id else "Taslak"},
             {"k": "Açık olanlar", "v": ", ".join(labels) or "-"},
             {"k": "Sunulanlar", "v": str(len(p.items))},
             {"k": "Bekleyen istek", "v": str(pend)}]
    blocks = [{"type": "facts", "id": "page_status", "title": p.name, "rows": facts},
              {"type": "action", "id": "page_open", "label": "Sayfayı düzenle", "href": f"/is/{p.intent_id}"}]
    if p.listing_id:
        blocks.append({"type": "action", "id": "page_public", "label": "Müşterinin gördüğü sayfa",
                       "href": "/is/" + str(p.listing_id)})
        reply = f"{p.name} yayında. Bağlantın: {share_url(p.listing_id)}"
    else:
        reply = f"{p.name} henüz yayında değil."
    return Outcome(reply, blocks)


# ---------------------------------------------------------------------------
# Yazma eylemleri (yalniz onaylanmis planda)
# ---------------------------------------------------------------------------
def _check_set_stock(pages, args) -> tuple[str, dict]:
    p = _page(pages)
    if "order" not in p.caps:
        raise FlowError("sayfanda sipariş açık değil", 422)
    item = _match_item(p, str(args.get("item") or ""))
    if item is None:
        raise FlowError("hangi kalem olduğunu bulamadım", 422)
    st = args.get("stock")
    if st is not None:
        try:
            st = int(st)
        except (TypeError, ValueError) as e:
            raise FlowError("adet geçersiz", 422) from e
        if not 0 <= st <= 100_000:
            raise FlowError("adet geçersiz", 422)
    return (f"{item} stoğu: {'sınırsız' if st is None else st}", {"item": item, "stock": st})


def _check_unpublish(pages, args) -> tuple[str, dict]:
    p = _page(pages)
    if not p.listing_id:
        raise FlowError("sayfan zaten yayında değil", 422)
    return (f"{p.name} yayından kalksın", {})


async def _set_stock(conn, owner_id, pages, args) -> str:
    from app.agent.booking import Setup, save

    p = _page(pages)
    cfg = dict(p.cfg)
    base, _, var = args["item"].partition(" · ")
    for s in cfg.get("services", []):
        if s["name"] != base:
            continue
        if var:
            for v in s.get("variants", []):
                if v.get("name") == var:
                    v["stock"] = args["stock"]
        else:
            s["stock"] = args["stock"]
    setup = Setup.model_validate(cfg)
    try:
        await save(conn, owner_id, p.intent_id, setup, publish=False, accept_terms=False)
    except FlowError as e:
        if e.status == 412:   # sartlar degismis: onayi asistan veremez, kullanici sayfasinda verir
            raise FlowError("sayfa şartları güncellendi; önce sayfanda şartları onayla", 412) from e
        raise
    return f"{args['item']} stoğu {'sınırsız' if args['stock'] is None else args['stock']} oldu."


async def _unpublish(conn, owner_id, pages, args) -> str:
    from app.agent.booking import unpublish

    p = _page(pages)
    await unpublish(conn, owner_id, p.intent_id)
    return f"{p.name} yayından kaldırıldı. İstediğin an yeniden yayınlayabilirsin."


async def _team_members(conn, owner_id, pages, args) -> Outcome:
    from app.workspace import team

    p = _page(pages)
    t = await team(conn, owner_id, p.intent_id)
    ms = t["members"]
    if not t["published"]:
        return Outcome(f"{p.name}: ekip için önce sayfanı yayınla.")
    blocks = [{"type": "facts", "id": "team", "title": f"{p.name} · ekip", "rows": [
        {"k": m["label"], "v": f"{m['role_label']} · {m['status_label']}" + (f" · {m['resource']}" if m.get("resource") else "")}
        for m in ms[:20]]}] if ms else []
    blocks.append({"type": "action", "id": "team_open", "label": "Ekibi yönet", "href": f"/is/{p.intent_id}?bolum=ekip"})
    return Outcome(f"{p.name}: {len(ms)} üye." if ms else f"{p.name}: henüz ekip üyesi yok. Sayfandan davet edebilirsin.",
                   blocks)


async def _crm_list(conn, owner_id, pages, args, *, due: bool) -> Outcome:
    from app import crm

    cs = await crm.customers(conn, owner_id, due_only=due, limit=20)
    if not cs:
        return Outcome("Bugün araman gereken müşteri yok." if due else "Defterinde henüz müşteri yok. Randevu ve siparişlerle kendiliğinden dolar.")
    head = f"Bugün {len(cs)} müşteriyi araman gerekiyor." if due else f"Defterinde {len(cs)} müşteri var (son gelenler önce)."
    return Outcome(head, [{"type": "customers", "id": "customers", "title": "Aranacaklar" if due else "Müşterilerin", "data": cs}])


async def _crm_customers(conn, owner_id, pages, args) -> Outcome:
    return await _crm_list(conn, owner_id, pages, args, due=False)


async def _crm_follow_ups(conn, owner_id, pages, args) -> Outcome:
    return await _crm_list(conn, owner_id, pages, args, due=True)


async def _check_crm_note(conn, owner_id, pages, args) -> tuple[str, dict]:
    from app import crm

    c = crm.match(await crm.customers(conn, owner_id, limit=500), str(args.get("customer") or ""))
    if c is None:
        raise FlowError("defterinde bu adla tek bir müşteri bulamadım", 422)
    note = " ".join(str(args.get("note") or "").split())[:500] or None
    days = args.get("days")
    try:
        days = None if days in (None, "") else max(0, min(365, int(days)))
    except (TypeError, ValueError) as e:
        raise FlowError("gün sayısı geçersiz", 422) from e
    if note is None and days is None:
        raise FlowError("not ya da takip günü gerekli", 422)
    parts = [f"{c['name']}: " + (f"not “{note}”" if note else "not aynı")]
    if days is not None:
        parts.append("bugün ara" if days == 0 else f"{days} gün sonra ara")
    return (", ".join(parts), {"customer_id": c["id"], "note": note, "days": days})


async def _crm_note(conn, owner_id, pages, args) -> str:
    from app import crm

    cur = await crm.customer(conn, owner_id, UUID(args["customer_id"]))
    body = crm.NoteIn(note=args["note"] if args["note"] is not None else cur["note"], tags=cur["tags"],
                      follow_up_days=args["days"])
    if args["days"] is None and cur["follow_up"]:   # takip istenmediyse eskisi kalir
        from datetime import date

        body.follow_up_days = max(0, (date.fromisoformat(cur["follow_up"]) - datetime.now(crm.TZ).date()).days)
    await crm.save(conn, owner_id, UUID(args["customer_id"]), body)
    return f"{cur['name']} için kaydettim."


READ = {"crm.customers": _crm_customers, "crm.follow_ups": _crm_follow_ups, "team.members": _team_members, "booking.requests": _booking_requests, "order.requests": _order_requests,
        "reviews.list": _reviews_list, "page.status": _page_status}
WRITE = {"crm.note": (_check_crm_note, _crm_note), "order.set_stock": (_check_set_stock, _set_stock), "page.unpublish": (_check_unpublish, _unpublish)}


# ---------------------------------------------------------------------------
# Plan: dogrula, okumalari calistir, yazmalari onaya bagla
# ---------------------------------------------------------------------------
async def _check(name: str, conn, owner_id, pages, args) -> tuple[str, dict]:
    """Yazma eyleminin denetimi: veritabanina bakmasi gerekenler (musteri defteri) async calisir."""
    f = WRITE[name][0]
    if inspect.iscoroutinefunction(f):
        return await f(conn, owner_id, pages, args)
    return f(pages, args)


async def handle(conn: AsyncConnection, owner_id: UUID, pages: list[Page], steps: list[dict]) -> Outcome:
    allowed = {a.name for a in modules.actions_for({c for p in pages for c in p.caps})}
    replies, blocks, writes = [], [], []
    for st in steps[:MAX_STEPS]:
        name = st.get("action")
        if name not in allowed:
            continue
        args = st.get("args") or {}
        try:
            if name in READ:
                o = await READ[name](conn, owner_id, pages, args)
                replies.append(o.reply)
                blocks += [{**b, "id": f"{b['id']}_{len(blocks)}"} for b in o.blocks]
            elif name in WRITE:
                text, clean = await _check(name, conn, owner_id, pages, args)
                writes.append({"action": name, "args": clean, "text": text})
        except FlowError as e:
            replies.append(f"Yapamadım: {e}")
    if writes:
        cur = await conn.execute(
            """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,'system','app','internal','assistant_plan',%s) RETURNING id""",
            (owner_id, Jsonb({"steps": writes, "until": (datetime.now(timezone.utc) + PLAN_TTL).isoformat()})))
        pid = (await cur.fetchone())["id"]
        replies.append("Şunları yapmamı onaylar mısın?")
        blocks.append({"type": "plan", "id": "plan", "plan_id": str(pid), "steps": [w["text"] for w in writes]})
    return Outcome(" ".join(replies) or "Bunu yapamıyorum.", blocks)


async def confirm(conn: AsyncConnection, owner_id: UUID, plan_id: UUID, accept: bool) -> Outcome:
    """Kullanicinin onay dokunusu: plani bir kez calistirir (ya da iptal eder)."""
    # ayni plana iki dokunus: ikincisi bekler, sonra "zaten yanitlandi" gorur (olaylar degismez, kilit danisma kilidi)
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"plan:{plan_id}",))
    cur = await conn.execute(
        """SELECT id, payload FROM core.events WHERE id = %s AND owner_id = %s AND kind = 'assistant_plan'""",
        (plan_id, owner_id))
    ev = await cur.fetchone()
    if ev is None:
        raise FlowError("plan bulunamadı", 404)
    done = await conn.execute(
        """SELECT 1 FROM core.events WHERE owner_id = %s AND kind IN ('assistant_plan_done','assistant_plan_cancelled')
              AND payload ->> 'plan_id' = %s""", (owner_id, str(plan_id)))
    if await done.fetchone():
        raise FlowError("bu plan zaten yanıtlandı", 409)
    pl = ev["payload"] or {}
    if datetime.fromisoformat(pl["until"]) < datetime.now(timezone.utc):
        raise FlowError("planın süresi doldu, yeniden iste", 410)
    kind = "assistant_plan_done" if accept else "assistant_plan_cancelled"
    out: list[str] = []
    if accept:
        pages = await owner_pages(conn, owner_id)
        if not pages:
            raise FlowError("işletme sayfan bulunamadı", 404)
        for w in pl.get("steps", []):
            _, clean = await _check(w["action"], conn, owner_id, pages, w["args"])   # durum degismis olabilir: yeniden denetle
            out.append(await WRITE[w["action"]][1](conn, owner_id, pages, clean))
            pages = await owner_pages(conn, owner_id)
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound',%s,%s)""", (owner_id, kind, Jsonb({"plan_id": str(plan_id)})))
    return Outcome(" ".join(out) if accept else "Tamam, hiçbir şey yapmadım.")
