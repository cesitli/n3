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
    role: str = "personal"    # sayfanin rolu


@dataclass
class Outcome:
    reply: str
    blocks: list[dict] = field(default_factory=list)


async def owner_pages(conn: AsyncConnection, owner_id: UUID) -> list[Page]:
    cur = await conn.execute(
        """SELECT i.id, i.constraints, n.name AS role_name FROM core.intents i
             LEFT JOIN core.edges e ON e.id = i.role_edge_id AND e.owner_id = i.owner_id
             LEFT JOIN core.nodes n ON n.id = e.target_id
            WHERE i.owner_id = %s AND i.kind = 'offer_booking' AND i.constraints ? 'booking'
              AND i.state NOT IN ('closed','failed','expired','cancelled') AND i.ttl_expires_at > now()
            ORDER BY i.updated_at DESC LIMIT 5""", (owner_id,))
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
                        items=items[:60], cfg=b, role=r["role_name"] or "personal"))
    return out


def model_actions(pages: list[Page]) -> list[dict]:
    """Modele verilecek eylem listesi (yalniz bu kullanicinin acik modulleri)."""
    keys = {c for p in pages for c in p.caps}
    return [{"eylem": a.name, "ne": a.summary, **({"onay_gerekir": True} if a.write else {}),
             **({"arguman": dict(a.args)} if a.args else {})} for a in modules.actions_for(keys)]


def model_calendar(pages: list[Page]) -> dict:
    """Modele tarih ve ekip: "yarin Ayse izinli" cumlesini tarihe ve kisiye cevirebilsin (karar cekirdekte)."""
    from app.hrm import _DAY, resources, today

    t = today()
    team = sorted({r["name"] for p in pages for r in resources(p.cfg)})
    return {"bugun": f"{t.isoformat()} {_DAY[t.isoweekday() - 1]}", **({"ekip": team[:30]} if team else {})}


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
def _again(rows: list[dict], args: dict, key: str) -> dict | None:
    """Onaydan sonra yeniden denetim: planda kesinlesen kayit kimligiyle bulunur (sozle arama yalniz ilk seferdedir)."""
    return next((x for x in rows if str(x["id"]) == str(args.get(key))), None) if args.get(key) else None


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
        faces = [f.title for f in modules.faces_for(set(p.caps))]
        facts.append({"k": "Ajanlara açık", "v": ", ".join(faces)[:200] or "-"})
        blocks.append({"type": "action", "id": "page_agent", "label": "Ajan kartı (A2A)",
                       "href": "/a2a/is/" + str(p.listing_id) + "/.well-known/agent-card.json"})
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
    if args["stock"] is not None and p.listing_id:   # sayi: sayim hareketi (020); sinirsiz: sayfa ayari
        from app import stock

        try:
            x = await stock.move(conn, owner_id, stock.MoveIn(listing_id=p.listing_id, item=args["item"], kind="count",
                                                             qty=args["stock"]))
            return f"{args['item']} stoğu {x['stock']} oldu."
        except FlowError as e:
            if e.status != 503:
                raise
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

    rows = await crm.customers(conn, owner_id, limit=500)
    c = _again(rows, args, "customer_id") or crm.match(rows, str(args.get("customer") or ""))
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


async def _hrm_week(conn, owner_id, pages, args) -> Outcome:
    from app import hrm

    v = await hrm.overview(conn, owner_id)
    if not v["pages"]:
        return Outcome("Çalışma planı randevu alan yayındaki sayfadan çıkar; önce sayfanı yayınla.")
    p = v["pages"][0]
    off = [r["name"] for r in p["week"]["rows"] if r["cells"] and r["cells"][0]["state"] in ("leave", "closed")]
    head = f"{p['name']}: bugün " + (", ".join(off) + " izinli." if off else "herkes planında.")
    if v["pending"]:
        head += f" {v['pending']} izin isteği onayını bekliyor."
    return Outcome(head, [{"type": "work_week", "id": "work_week", "title": f"{p['name']} · bu hafta", "data": p["week"]},
                          {"type": "action", "id": "hrm_open", "label": "İzinler ve plan", "href": "/izinler"}])


async def _hrm_leaves(conn, owner_id, pages, args) -> Outcome:
    from app import hrm

    v = await hrm.overview(conn, owner_id)
    rows = [x for p in v["pages"] for x in p["leaves"]]
    if not rows:
        return Outcome("Bekleyen ya da yaklaşan izin yok.", [{"type": "action", "id": "hrm_open", "label": "İzin ekle", "href": "/izinler"}])
    head = f"{v['pending']} izin isteği onayını bekliyor." if v["pending"] else f"Yaklaşan {len(rows)} izin var."
    return Outcome(head, [{"type": "leaves", "id": "leaves", "title": "İzinler", "data": rows[:20]}])


def _check_leave_add(pages, args) -> tuple[str, dict]:
    from datetime import date as _date

    from app import hrm

    p = next((x for x in pages if x.listing_id and "booking" in x.caps), None)
    if p is None:
        raise FlowError("izin için randevu alan yayındaki bir sayfan olmalı", 422)
    who = str(args.get("who") or "").strip()
    closed = fold(who) in ("isletme", "işletme", "hepsi", "herkes", "dukkan", "salon", "")
    r = None if closed else hrm.match_resource(p.cfg, who)
    if not closed and r is None:
        raise FlowError("ekibinde bu adla tek bir kişi bulamadım", 422)
    try:
        start = _date.fromisoformat(str(args.get("start") or ""))
        days = int(args.get("days") or 1)
    except (TypeError, ValueError) as e:
        raise FlowError("tarih ya da gün sayısı geçersiz", 422) from e
    if not 1 <= days <= hrm.MAX_DAYS or start < hrm.today() or start > hrm.today() + timedelta(days=366):
        raise FlowError("tarih ya da gün sayısı geçersiz", 422)
    kind = "closed" if closed else (str(args.get("kind") or "annual") if args.get("kind") in hrm.STAFF_KINDS else "annual")
    end = start + timedelta(days=days - 1)
    label = f"{'İşletme kapalı' if closed else r['name'] + ' · ' + hrm.KINDS[kind]}: {hrm.span(start, end)}"
    return (label, {"listing_id": str(p.listing_id), "resource_key": None if closed else r["key"],
                    "start": start.isoformat(), "days": days, "kind": kind})


async def _leave_add(conn, owner_id, pages, args) -> str:
    from app import hrm

    body = hrm.LeaveIn(listing_id=UUID(args["listing_id"]), resource_key=args["resource_key"],
                       start=args["start"], days=args["days"], kind=args["kind"])
    x = await hrm.add(conn, owner_id, body)
    tail = f" O günlerde {x['conflicts']} randevu var; müşterilerle sen konuş." if x["conflicts"] else ""
    return f"{x['label']} kapattım; müşteri o günlerde randevu alamaz.{tail}"


async def _stock_levels(conn, owner_id, pages, args) -> Outcome:
    from app import stock

    v = await stock.overview(conn, owner_id)
    if not v["pages"]:
        return Outcome("Stok, sipariş alan yayındaki sayfandan çıkar; önce sayfanı yayınla.")
    p = v["pages"][0]
    tracked = [i for i in p["items"] if i["stock"] is not None]
    lows = [i["name"] for i in p["items"] if i["low"]]
    head = (f"{p['name']}: {len(tracked)} kalemin stoğu tutuluyor." if tracked else f"{p['name']}: stok tutulan kalem yok (hepsi sınırsız).")
    if lows:
        head += " Az kalan: " + ", ".join(lows[:5]) + "."
    return Outcome(head, [{"type": "stock_levels", "id": "stock_levels", "title": f"{p['name']} · stok", "data": p["items"][:30]},
                          {"type": "action", "id": "stock_open", "label": "Stok ve depolar", "href": "/stok"}])


def _check_stock_move(pages, args) -> tuple[str, dict]:
    from app import stock

    p = next((x for x in pages if x.listing_id and "order" in x.caps), None)
    if p is None:
        raise FlowError("stok için sipariş alan yayındaki bir sayfan olmalı", 422)
    it = stock.match_item([{"name": i} for i in p.items], str(args.get("item") or ""))
    if it is None:
        raise FlowError("hangi kalem olduğunu bulamadım", 422)
    kind = str(args.get("kind") or "")
    if kind not in stock.MOVE_KINDS:
        raise FlowError("ne olduğunu anlamadım (geldi, fire ya da sayım)", 422)
    try:
        qty = int(args.get("qty"))
    except (TypeError, ValueError) as e:
        raise FlowError("adet geçersiz", 422) from e
    if not (0 if kind == "count" else 1) <= qty <= 100_000:
        raise FlowError("adet geçersiz", 422)
    label = {"restock": f"{it['name']}: {qty} adet geldi", "waste": f"{it['name']}: {qty} adet fire",
             "count": f"{it['name']}: sayımda {qty} adet"}[kind]
    return (label, {"listing_id": str(p.listing_id), "item": it["name"], "kind": kind, "qty": qty})


async def _stock_move(conn, owner_id, pages, args) -> str:
    from app import stock

    x = await stock.move(conn, owner_id, stock.MoveIn(listing_id=UUID(args["listing_id"]), item=args["item"],
                                                     kind=args["kind"], qty=args["qty"]))
    return f"{x['item']} stoğu şimdi {x['stock']}."


async def _cashbook_month(conn, owner_id, pages, args) -> Outcome:
    from app import cashbook

    v = await cashbook.overview(conn, owner_id)
    b = v.get("book")
    if not b:
        return Outcome("Gelir-gider defteri işletme sayfana bağlıdır; önce sayfanı kur.")
    t = b["totals"]
    head = (f"{v['name']} · {b['month_label']}: gelir {t['income']}, gider {t['expense']}, net {t['net']}."
            if b["entries"] else f"{v['name']}: {b['month_label']} için defterde henüz kayıt yok.")
    if b["pending"]:
        head += f" {len(b['pending'])} iş deftere yazılmayı bekliyor."
    rows = [{"k": f"{x['kind_label']} · {x['category']}", "v": x["total"]}
            for k in ("income", "expense") for x in t["by_category"][k]][:12]
    blocks = [{"type": "facts", "id": "cashbook", "title": f"{b['month_label']} · gelir-gider", "rows": rows}] if rows else []
    blocks.append({"type": "action", "id": "cashbook_open", "label": "Gelir-gider defteri", "href": "/gelir-gider"})
    return Outcome(head, blocks)


async def _check_cashbook_add(conn, owner_id, pages, args) -> tuple[str, dict]:
    from datetime import date as _date

    from app import cashbook
    from app.cards.schema import _check_text

    p = next((x for x in pages if x.listing_id), None)
    if p is None:
        raise FlowError("defter için işletme sayfan yayında olmalı", 422)
    kind = str(args.get("kind") or "")
    if kind not in cashbook.KINDS:
        raise FlowError("gelir mi gider mi anlamadım", 422)
    try:
        kurus = cashbook.to_kurus(args.get("amount") if args.get("amount") is not None else "")
    except ValueError as e:
        raise FlowError("tutarı anlamadım; rakamla söyle (ör. 1250,50)", 422) from e
    try:
        on = _date.fromisoformat(str(args["date"])) if args.get("date") else cashbook.today()
    except ValueError as e:
        raise FlowError("tarih geçersiz", 422) from e
    if not cashbook.today() - timedelta(days=cashbook.BACK_DAYS) <= on <= cashbook.today():
        raise FlowError("tarih geçersiz: bugün ya da geçmiş, en çok iki yıl", 422)
    try:
        used = [r["category"] for r in await cashbook._call(conn, "SELECT category FROM core.cash_categories(%s, %s)",
                                                            (p.listing_id, kind))]
    except FlowError:   # 022 kurulmamis ya da izin yok: yazarken soylenir
        used = []
    cat = cashbook.match_category(cashbook.categories({kind: used})[kind], str(args.get("category") or ""))
    note = " ".join(str(args.get("note") or "").split())[:200] or None
    try:
        _check_text(cat)
        _check_text(note)
    except ValueError as e:
        raise FlowError("metinde bağlantı olamaz", 422) from e
    if cat is None:
        cat = "Diğer gelir" if kind == "income" else "Diğer gider"
    when = "" if on == cashbook.today() else f" · {on.strftime('%d.%m.%Y')}"
    label = f"{cashbook.KINDS[kind]}: {cat} · {cashbook.tl(kurus)}{when}" + (f" · “{note}”" if note else "")
    return (label, {"listing_id": str(p.listing_id), "kind": kind, "amount": f"{kurus // 100},{kurus % 100:02d}", "amount_kurus": kurus, "category": cat[:40],
                    "date": on.isoformat(), "note": note})


async def _cashbook_add(conn, owner_id, pages, args) -> str:
    from app import cashbook

    lira, k = divmod(int(args["amount_kurus"]), 100)
    body = cashbook.EntryIn(kind=args["kind"], amount=f"{lira}.{k:02d}", category=args["category"],
                            occurred_on=args["date"], note=args["note"])
    x = await cashbook.add(conn, UUID(args["listing_id"]), body)
    return f"Deftere yazdım: {x['label']}."


async def _wo_board(conn, owner_id, pages) -> tuple[Page, dict]:
    from app import workorders

    p = next((x for x in pages if x.listing_id), None)
    if p is None:
        raise FlowError("iş emirleri için işletme sayfan yayında olmalı", 422)
    return p, await workorders.board(conn, p.listing_id)


async def _workorder_list(conn, owner_id, pages, args) -> Outcome:
    p, b = await _wo_board(conn, owner_id, pages)
    items = b["items"]
    open_btn = {"type": "action", "id": "wo_open", "label": "İş emirleri", "href": "/is-emirleri"}
    if not items:
        return Outcome(f"{p.name}: açık iş emri yok.", [open_btn])
    t = b["today"]
    head = f"{p.name}: {len(items)} açık iş."
    if b["overdue"]:
        head += f" {b['overdue']} iş gecikti."
    if n := sum(1 for i in items if i["due_on"] == t):
        head += f" {n} iş bugün teslim."
    rows = [{"k": f"#{i['no']} {i['title']}"[:80], "v": " · ".join(x for x in (
        i["status_label"], i.get("resource"), ("gecikti" if i["overdue"] else (f"teslim {i['due_on'][8:]}.{i['due_on'][5:7]}" if i["due_on"] else "")),
        i["total"] if i["total_kurus"] else "") if x)} for i in items[:15]]
    return Outcome(head, [{"type": "facts", "id": "workorders", "title": f"{p.name} · açık işler", "rows": rows}, open_btn])


async def _check_workorder_status(conn, owner_id, pages, args) -> tuple[str, dict]:
    from app import workorders

    _, b = await _wo_board(conn, owner_id, pages)
    w = _again(b["items"], args, "order_id") or workorders.match(b["items"], str(args.get("order") or ""))
    if w is None:
        raise FlowError("hangi iş olduğunu bulamadım (numarasını söyle)", 422)
    st = str(args.get("status") or "")
    if st not in workorders.NEXT.get(w["status"], ()):
        raise FlowError(f"#{w['no']} şu an “{w['status_label']}”; oradan “{workorders.STATUS.get(st, st)}” olmaz", 422)
    tail = " (tutar deftere aday olur)" if st == "delivered" and w["total_kurus"] else ""
    return (f"#{w['no']} {w['title']}: {workorders.STATUS[st]}{tail}", {"order_id": w["id"], "status": st})


async def _workorder_status(conn, owner_id, pages, args) -> str:
    from app import workorders

    x = await workorders.set_status(conn, UUID(args["order_id"]), args["status"])
    return f"İş emri: {x['status_label']}."


async def _pkg_board(conn, owner_id, pages) -> tuple[Page, dict]:
    from app import packages

    p = next((x for x in pages if x.listing_id), None)
    if p is None:
        raise FlowError("paketler için işletme sayfan yayında olmalı", 422)
    return p, await packages.board(conn, p.listing_id)


async def _package_list(conn, owner_id, pages, args) -> Outcome:
    from app import packages

    p, b = await _pkg_board(conn, owner_id, pages)
    items = [i for i in b["items"] if i["state"] in ("active", "upcoming")]
    open_btn = {"type": "action", "id": "pkg_open", "label": "Abonelik ve paketler", "href": "/paketler"}
    if not items:
        return Outcome(f"{p.name}: geçerli paket yok.", [open_btn])
    head = f"{p.name}: {b['active']} geçerli paket."
    if low := sum(1 for i in items if i["low"]):
        head += f" {low} paketin hakkı bitmek üzere."
    if b["renew_soon"]:
        head += f" {b['renew_soon']} aboneliğin yenilemesi yaklaştı."
    items.sort(key=lambda i: (not (i["low"] or i["renew_soon"]), i["ends_on"] or "9999"))
    rows = [{"k": f"{i['customer_name'] or 'Müşteri'} · {i['name']}"[:80], "v": " · ".join(x for x in (
        (f"{i['remaining']} hak kaldı" if i["remaining"] is not None else "sınırsız"),
        packages.ends_text(i["ends_on"]), i["state_label"] if i["state"] != "active" else "") if x)} for i in items[:15]]
    return Outcome(head, [{"type": "facts", "id": "packages", "title": f"{p.name} · paketler", "rows": rows}, open_btn])


async def _check_package_use(conn, owner_id, pages, args) -> tuple[str, dict]:
    from app import packages

    _, b = await _pkg_board(conn, owner_id, pages)
    i = _again(b["items"], args, "package_id") or packages.match(b["items"], str(args.get("customer") or ""))
    if i is None:
        raise FlowError("hangi müşterinin paketi olduğunu bulamadım (adını söyle)", 422)
    note = (str(args.get("note") or "").strip() or None)
    if note:
        note = note[:120]
    left = "" if i["remaining"] is None else f" (kalan {i['remaining'] - 1} hak)"
    return (f"{i['customer_name']} · {i['name']}: 1 kullanım düş{left}", {"package_id": i["id"], "note": note})


async def _package_use(conn, owner_id, pages, args) -> str:
    from app import packages

    x = await packages.use(conn, UUID(args["package_id"]), packages.UseIn(note=args.get("note")))
    return "Kullanım yazıldı." + ("" if x["remaining"] is None else f" Kalan hak: {x['remaining']}.")


async def _promo_list(conn, owner_id, pages, args) -> Outcome:
    from app import promos

    v = await promos.overview(conn, owner_id)
    rows = [x for x in v["promos"] if x["state"] != "ended"]
    if not rows:
        can = await promos.pages(conn, owner_id, [p.listing_id for p in pages if p.listing_id])
        return Outcome("Şu an kampanyan yok. Başlatmak için indirimi ve süresini yaz, ör. “hepsinde yüzde 10 indirim, 7 gün”." if can
                       else "Kampanya için fiyatlı kalemi olan bir sayfan yayında olmalı.")
    return Outcome(f"{v['live']} kampanyan yayında." if v["live"] else "Yayında kampanyan yok, bekleyenler aşağıda.",
                   [{"type": "promos", "id": "promos", "title": "Kampanyaların", "data": rows[:12]}])


async def _check_promo_add(conn, owner_id, pages, args) -> tuple[str, dict]:
    from app import promos
    from app.cards.schema import _check_text

    ps = await promos.pages(conn, owner_id, [p.listing_id for p in pages if p.listing_id])
    if not ps:
        raise FlowError("kampanya için fiyatlı kalemi olan bir sayfan yayında olmalı", 422)
    if args.get("listing_id"):             # onaydan sonra yeniden denetim: sayfa degismez
        ps = [p for p in ps if p["listing_id"] == args["listing_id"]]
    kind = str(args.get("unit") or "percent")
    try:
        value, days = int(args.get("value")), int(args.get("days") or promos.DAYS)
    except (TypeError, ValueError) as e:
        raise FlowError("ne kadar indirim yapacağını söyle (ör. yüzde 10)", 422) from e
    if kind not in ("percent", "amount") or value < 1 or kind == "percent" and value > 90:
        raise FlowError("indirim yüzde 1 ile 90 arası ya da bir tutar olmalı", 422)
    if not 1 <= days <= promos.MAX_DAYS:
        raise FlowError(f"süre 1 ile {promos.MAX_DAYS} gün arası olmalı", 422)
    said = args.get("items") or []
    said = [str(x) for x in (said if isinstance(said, list) else [said]) if str(x).strip()][:50]
    page, items = None, []
    for p in ps:                           # adi gecen kalemlerin hepsi hangi sayfadaysa o
        priced = {fold(i["name"]): i["name"] for i in p["items"] if i["price_try"]}
        found = [priced.get(fold(x)) or next((n for k, n in priced.items() if fold(x) in k), None) for x in said]
        if priced and None not in found:
            page, items = p, list(dict.fromkeys(found))
            break
    if page is None:
        raise FlowError("sayfanda bu adla fiyatlı bir kalem bulamadım", 422)
    try:
        title = _check_text(" ".join(str(args.get("title") or "").split())[:60])
    except ValueError as e:
        raise FlowError("kampanya adında bağlantı olamaz", 422) from e
    if len(title or "") < 2:
        title = f"%{value} indirim" if kind == "percent" else f"{value} TL indirim"
    p = {"kind": kind, "value": value, "items": items or None}
    head = "" if title in promos.describe(p) else f"“{title}”: "
    return (f"{page['name']} · {head}{promos.describe(p)} · {days} gün",
            {"listing_id": page["listing_id"], "title": title, "unit": kind, "value": value, "items": items or None, "days": days})


async def _promo_add(conn, owner_id, pages, args) -> str:
    from app import promos

    await promos.create(conn, owner_id, promos.PromoIn(listing_id=UUID(args["listing_id"]), title=args["title"], kind=args["unit"],
                                                       value=args["value"], items=args["items"], days=args["days"]))
    return f"“{args['title']}” kampanyası başladı, {args['days']} gün sürecek. Müşteri sayfanda eski ve yeni fiyatı birlikte görür."


PROMO_DO = {"pause": ("duraklat", "duraklattım"), "resume": ("sürdür", "sürdürdüm"), "end": ("bitir", "bitirdim")}


async def _check_promo_set(conn, owner_id, pages, args) -> tuple[str, dict]:
    from app import promos

    act = str(args.get("action") or "")
    if act not in PROMO_DO:
        raise FlowError("ne yapacağımı anlamadım (duraklat, sürdür ya da bitir)", 422)
    states = {"pause": ("live", "soon"), "resume": ("paused",), "end": ("live", "soon", "paused")}[act]
    rows = [x for x in (await promos.overview(conn, owner_id))["promos"] if x["state"] in states]
    if args.get("promo_id"):
        rows = [x for x in rows if x["id"] == args["promo_id"]]
    elif want := fold(str(args.get("promo") or "")):
        from app.agent.navigate import named

        hits = {x["id"]: sum(named(w, fold(f"{x['title']} {x['text']}")) for w in want.split()) for x in rows}     # adi, indirimi ya da kalemi: en cok sozu tutan
        rows = [x for x in rows if fold(x["title"]) == want] or [x for x in rows if hits[x["id"]] and hits[x["id"]] == max(hits.values())]
    if not rows:
        raise FlowError("buna uyan bir kampanyan yok", 422)
    if len(rows) > 1:
        raise FlowError("hangi kampanya olduğunu yaz: " + ", ".join(f"“{x['title']}”" for x in rows[:5]), 422)
    x = rows[0]
    return (f"“{x['title']}” ({x['text']}) kampanyasını {PROMO_DO[act][0]}", {"promo_id": x["id"], "title": x["title"], "action": act})


async def _promo_set(conn, owner_id, pages, args) -> str:
    from app import promos

    await promos.set_state(conn, owner_id, UUID(args["promo_id"]), promos.PromoSetIn(action=args["action"]))
    return f"“{args['title']}” kampanyasını {PROMO_DO[args['action']][1]}."


READ = {"promo.list": _promo_list, "package.list": _package_list, "workorder.list": _workorder_list, "cashbook.month": _cashbook_month, "stock.levels": _stock_levels, "hrm.week": _hrm_week, "hrm.leaves": _hrm_leaves, "crm.customers": _crm_customers, "crm.follow_ups": _crm_follow_ups, "team.members": _team_members, "booking.requests": _booking_requests, "order.requests": _order_requests,
        "reviews.list": _reviews_list, "page.status": _page_status}
WRITE = {"promo.add": (_check_promo_add, _promo_add), "promo.set": (_check_promo_set, _promo_set), "package.use": (_check_package_use, _package_use), "workorder.status": (_check_workorder_status, _workorder_status), "cashbook.add": (_check_cashbook_add, _cashbook_add), "stock.move": (_check_stock_move, _stock_move), "hrm.leave_add": (_check_leave_add, _leave_add), "crm.note": (_check_crm_note, _crm_note), "order.set_stock": (_check_set_stock, _set_stock), "page.unpublish": (_check_unpublish, _unpublish)}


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
