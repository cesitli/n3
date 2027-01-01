"""Kullanici paneli: kim oldugu, rolleri, isleri, N3'un hatirladiklari ve bugunku kullanim.

Yalniz okur (L0); her sorgu owner_id ile ve RLS altinda calisir: kullanici yalniz kendi verisini gorur.
Hafiza silme kullanicinin hakkidir (KVKK md.11).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError
from app.agent import bidding
from app.agent.jobs import LISTING_ID, count_archived, list_jobs
from app.agent.journeys import kind_label
from app.agent.match import received
from app.agent.roles import occupation_allowed, user_roles
from app.config import get_settings
from app.rooms import work as work_talks
from app.sms import sms_enabled
from app.workspace import memberships

log = logging.getLogger(__name__)

MEMORY_LABELS = {
    "preference": "Tercih",
    "feedback": "Geri bildirim",
    "rule": "Kural",
    "fact": "Bilgi",
    "experience": "Deneyim",
}


def _role_item(r: dict, acts: dict, pages: dict, role_edge_id: UUID | None = None) -> dict:
    """Bir rolun gorunen bilgisi: Panelim'deki Rollerim ve sag paneldeki Rol sekmesi ayni kaydi cizer."""
    return {
        "name": r["name"],
        "label": r["label"],
        "key": r["name"],
        "proposed": r["status"] == "proposed",
        "active": r["edge_id"] == role_edge_id,
        "actions": sorted(acts.get(r["edge_id"], {}).values(), key=lambda x: -x["count"]),
        "page": pages.get(r["edge_id"]),
        "link_only": bool(r["sensitive"]),
        # Meslek kolu (037): kullanici secer; Kisisel ve hassas rolde yok
        "occupation": r["occupation"],
        "can_occupation": occupation_allowed(r),
        # Resmi belgeler (050): kullanicinin beyani; ayni kosulla
        "qualifications": r.get("qualifications") or [],
    }


async def _part(conn: AsyncConnection, name: str, fn: Callable[[], Awaitable[Any]], default: Any,
                failed: list[str]) -> Any:
    """Panelin bir bolumu: kendi savepoint'inde calisir. Bolum hata verirse (kurulmamis migration, bozuk satir,
    yeni bir hata) panelin geri kalani yine gelir; bolum bos doner, hata gunluge, adi `failed`e yazilir."""
    try:
        async with conn.transaction():
            return await fn()
    except Exception:
        log.warning("panel bolumu gosterilemedi: %s", name, exc_info=True)
        failed.append(name)
        return default


async def panel(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, verified: bool,
                org: dict | None = None) -> dict:
    """org: kurum adina calisirken (039) kurumun bilgisi; o zaman panel kurumun panelidir ve kisinin kendi
    bolumleri (Bilgilerim, giris ve guvenlik, sohbet silme, misafir kaydi, ekip uyelikleri) gosterilmez.

    Her bolum ayri okunur (`_part`): biri hata verirse (ornegin sunucuda henuz kurulmamis bir migration) o bolum
    gorunmez, panelin geri kalani gelir. Gosterilemeyen bolumler `unavailable` listesindedir."""
    failed: list[str] = []

    async def part(name: str, fn: Callable[[], Awaitable[Any]], default: Any = None) -> Any:
        return await _part(conn, name, fn, default, failed)

    role_rows = await part("roles", lambda: user_roles(conn, owner_id), [])  # dinamik roller (roles.py)
    acts = await part("role_actions", lambda: _role_actions(conn, owner_id, role_rows), {})
    pages = await part("role_pages", lambda: _role_pages(conn, owner_id), {})
    roles = [_role_item(r, acts, pages, role_edge_id) for r in role_rows]

    jobs = await part("jobs", lambda: list_jobs(conn, owner_id, limit=50), [])
    counts = {
        "open": len(jobs),
        # Seni bekleyen: cevaplanacak bir sorusu olan isler. Sirada: henuz baslanmamis (coklu mesajdan doganlar).
        "need_you": sum(1 for j in jobs if (j["phase"] in ("collect", "confirm", "pick_providers") and j["has_card"])
                        or j["phase"] in ("setup", "supply_ready")),
        "queued": sum(1 for j in jobs if j["phase"] == "collect" and not j["has_card"]),
        "waiting": sum(1 for j in jobs if j["phase"] == "awaiting_quotes" and not j["quotes"]),
        "quotes": sum(j["quotes"] for j in jobs),
        # 48 saat dokunulmayan taslaklar (ozet onaylanmamis): silinmez, Arsiv'den geri alinir
        "archived": await part("archived", lambda: count_archived(conn, owner_id), 0),
    }

    memories = []
    if role_edge_id is not None:  # rol izolasyonu: yalniz etkin rolun hafizasi
        memories = await part("memories", lambda: _memories(conn, owner_id, role_edge_id), [])

    from app.llm.client import daily_limit, user_calls_today

    used = await part("usage", lambda: user_calls_today(conn, owner_id), 0)
    work = {**await part("bookings", lambda: _bookings(conn, owner_id), {"bookings": [], "booking_requests": 0}),
            **await part("orders", lambda: _orders(conn, owner_id), {"orders": [], "order_requests": 0}),
            "bids": await part("bids", lambda: bidding.mine(conn), []),       # sureli ilanlara verdigim teklifler (140)
            "talks": await part("talks", lambda: work_talks.inbox(conn), []),       # okunmamis konusmalar (115)
            # "Gerceklesti mi?" (056): sunucuda 056 yoksa bolum bos, panel yine gelir
            **await part("results", lambda: _results(conn), {"results_pending": []})}
    await part("reviewable", lambda: _reviewable(conn, owner_id, work))

    out = {
        "level": "Doğrulanmış" if verified else "Misafir",
        "verified": verified,
        "roles": roles,
        "jobs": counts,
        "page_renew": [{"intent_id": j["intent_id"], "title": j["title"], **j["page_renew"]} for j in jobs if j.get("page_renew")][:3],
        # yayinda ama arama motorlarina kapali sayfalar (onaydan once yayinlananlar; 13.13)
        "search_off": await part("search_off", lambda: search_off(conn, owner_id), []),
        "recent": [{"intent_id": j["intent_id"], "title": j["title"], "status": j["status"]} for j in jobs[:5]],
        "memories": memories,
        # Misafir: isler yalniz bu tarayicida ve oturum suresi kadar durur; telefonla kayit kalici yapar
        "guest_save": None if verified or org else {
            "days": get_settings().guest_ttl_days,
            "available": sms_enabled(),  # N3_SMS_PROVIDER=none iken "yakinda" gorunur
        },
        # kayitlarina gelen "ilgileniyorum"lar
        "interests": await part("interests", lambda: received(conn, owner_id, limit=10), []),
        **work,
        # uyesi oldugum isletmeler (016)
        "workspaces": [] if org else await part("workspaces", lambda: memberships(conn, owner_id), []),
        # 0 = sinirsiz
        "usage": {"used": used, "limit": await part("usage_limit", lambda: daily_limit(conn, owner_id), 0)},
    }
    # Sohbetlerim ve veri (034): silme, veri seti tercihi, saklama sureleri. 034 kurulmamissa gorunmez.
    from app import privacy

    pv = {"available": False} if org else await part("privacy", lambda: privacy.summary(conn, owner_id),
                                                     {"available": False})
    if pv["available"]:
        out["privacy"] = pv
    from app import push

    if (ps := {} if org else await part("push", lambda: push.state(conn), {})).get("key"):      # site kapaliyken bildirim (142)
        out["push"] = ps
    out.update(await _tool_parts(part, conn, owner_id))
    if verified and not org:
        # Giris ve guvenlik (028): sifre, iki asamali giris, cikis. 028 kurulmamissa bolum gorunmez.
        from app import auth

        if (ac := await part("account", lambda: auth.account(conn, owner_id))) is not None:
            out["account"] = ac
        # Bilgilerim (029): ad soyad, e-posta, il/ilce, adres ve fatura ozeti; kayitta istenen eksikler
        from app import profile

        if (vals := await part("profile", lambda: profile.values(conn, owner_id))) is not None:
            out["profile"] = {"name": vals.get("name"), "email": vals.get("email"), "city": vals.get("city"),
                              "district": vals.get("district"), "addresses": len(vals.get("addresses") or []),
                              "billing": (vals.get("billing") or {}).get("type")}
    # Hizmet kredisi (055): dogrulanmis kisi ve kurum hesabinda; kredisi yoksa yalniz "Kredi yukle" baglantisi.
    # 055 kurulmamissa bolum gorunmez.
    if verified or org:
        from app import credit

        async def _credit() -> dict:
            return await credit.summary(conn) or {"available": None}

        if cr := await part("credit", _credit):
            out["credit"] = cr
    # Platform yoneticisi: yonetim kisayolu ve bekleyenler (017; yonetici degilse hic gorunmez)
    if ad := await part("admin", lambda: _admin(conn)):
        out["admin"] = ad
    # Kurumlarim (039): kurum adina calisirken baslik ve uyeler; kendi adina iken uyesi oldugum kurumlar
    from app import orgs

    if org:
        members = await part("org_members", lambda: orgs.members(conn), []) if org.get("manage") else []
        out["acting"] = {**org, "members": members}
    else:
        # Kuruma tasinabilecek isletmeler (040): sayfasi olan, hassas olmayan roller (onerilmis rol de; tasimak kabul etmektir) (Kisisel dahil:
        # o zaman yalniz sayfa ve ona bagli kayitlar tasinir)
        movable = [{"key": r["name"], "label": r["label"] + " · sayfam" if r["name"] == "personal" else r["label"]}
                   for r in role_rows if not r["sensitive"] and pages.get(r["edge_id"])]
        out["orgs"] = {"list": await part("orgs", lambda: orgs.mine(conn), []), "verified": verified,
                       "movable": movable}
    # Paneli ve ana ekran onerilerini sunucu kurar (yalniz icerigi olan bolumler, role gore sira)
    from app.screens.compose import panel_screen, starters, tools_of

    by_role = await part("starters", lambda: _caps(conn, owner_id), {})
    caps = {c for x in by_role.values() for c in x}
    out["more_tools"] = await part("more_tools", lambda: _more(conn, owner_id, {t["id"] for t in tools_of(out)}, caps), []) if by_role else []
    out["unavailable"] = failed
    out["screen"] = panel_screen(out)
    # isletmenin hizli isleri; isletmesi olmayana ornekler ana ekranda zaten (her acilista karisik, /v1/jobs)
    out["starters"] = starters(caps) if caps else []
    out["role_starters"] = {k: starters(x) for k, x in by_role.items() if x}   # secili rolun kendi sayfalarindan
    return out


async def _quiet(aw: Awaitable[Any]) -> Any:
    """Modulun "bu isletmede yok" cevabi (FlowError) hata degil, bos bolumdur."""
    try:
        return await aw
    except FlowError:
        return None


async def _role_actions(conn: AsyncConnection, owner_id: UUID, role_rows: list[dict]) -> dict:
    """Her rolde yapilanlar: SABIT is turune gore toplam ve acik sayisi (rol izolasyonu: rol kenarina gore).
    Etiket modelin serbest eylem metninden degil, sabit listeden gelir: "Satış"/"Satmak" gibi ikilik olmaz."""
    cur = await conn.execute(
        """SELECT role_edge_id, kind, count(*) AS n,
                  count(*) FILTER (WHERE state NOT IN ('closed','failed','expired','cancelled')
                                     AND ttl_expires_at > now()) AS open
             FROM core.intents WHERE owner_id = %s
            GROUP BY 1, 2 ORDER BY n DESC""",
        (owner_id,),
    )
    sensitive_edges = {r["edge_id"] for r in role_rows if r["sensitive"]}
    acts: dict = {}
    for a in await cur.fetchall():
        # Hassas rolde tur adi yerine "Görev"
        label = "Görev" if a["role_edge_id"] in sensitive_edges else kind_label(a["kind"])
        bucket = acts.setdefault(a["role_edge_id"], {})
        cur_ = bucket.setdefault(label, {"label": label, "count": 0, "open": 0})  # ayni etiket birlesir
        cur_["count"] += int(a["n"])
        cur_["open"] += int(a["open"])
    return acts


async def _role_pages(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Her rolun sayfasi ("Sayfam"): varsa acik sayfa isi ve yayinda olup olmadigi."""
    cur = await conn.execute(
        f"""SELECT DISTINCT ON (i.role_edge_id) i.role_edge_id, i.id, i.phase = 'booking_live' AND NOT EXISTS (SELECT 1
                     FROM {LISTING_ID} l JOIN core.nodes n ON n.id = l.id WHERE n.owner_id = i.owner_id
                      AND (n.attributes ->> 'expires_at')::timestamptz <= now()) AS live
             FROM core.intents i
            WHERE i.owner_id = %s AND i.kind = 'offer_booking' AND i.role_edge_id IS NOT NULL
              AND i.state NOT IN ('closed','failed','expired','cancelled') AND i.ttl_expires_at > now()
            ORDER BY i.role_edge_id, live DESC, (i.phase = 'booking_live') DESC, i.updated_at DESC""", (owner_id,))
    return {x["role_edge_id"]: {"intent_id": str(x["id"]), "live": x["live"]}
            for x in await cur.fetchall()}


async def _memories(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID) -> list[dict]:
    cur = await conn.execute(
        """SELECT id, memory_type, status, content FROM core.memories
            WHERE owner_id = %s AND role_edge_id = %s AND status <> 'archived'
              AND (expires_at IS NULL OR expires_at > now())
            ORDER BY importance DESC, created_at DESC LIMIT 20""",
        (owner_id, role_edge_id),
    )
    return [
        {
            "id": str(m["id"]),
            "type": MEMORY_LABELS.get(m["memory_type"], m["memory_type"]),
            "proposed": m["status"] == "proposed",
            "content": m["content"][:300],
        }
        for m in await cur.fetchall()
    ]


async def _admin(conn: AsyncConnection) -> dict | None:
    from app import admin

    if not (rs := await admin.roles(conn)):
        return None
    try:
        st = (await admin._q(conn, "SELECT core.admin_stats() AS s"))[0]["s"]
    except FlowError:
        st = {}
    from app.admin import settings

    return {"roles": rs, "reports_open": st.get("reports_open", 0), "requests_pending": st.get("requests_pending", 0),
            "settings_waiting": await settings.waiting(conn)}


async def _caps(conn: AsyncConnection, owner_id: UUID) -> dict[str, set[str]]:
    """Rol anahtari -> o roldeki sayfalarin acik yetenekleri."""
    from app.assistant.actions import owner_pages

    out: dict[str, set[str]] = {}
    for pg in await owner_pages(conn, owner_id):
        out.setdefault(pg.role, set()).update(pg.caps)
    return out


async def _reviewable(conn: AsyncConnection, owner_id: UUID, work: dict) -> None:
    """Yorum birakilabilecek isleri isaretler (013 kurulu degilse hicbiri)."""
    from app import limits
    from app.agent.reviews import mark_reviewable, reviewed

    mark_reviewable(work.get("bookings", []), work.get("orders", []), await reviewed(conn, owner_id))
    for b in work.get("bookings", []):      # puan alinmayan meslek (107)
        if b["can_review"] and b.get("listing_id"):
            b["can_review"] = "review" not in await limits.of_node(conn, b["listing_id"])


async def _orders(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Siparislerim (musteri) ve onay bekleyen siparis istekleri (isletme). 012 yuklu degilse bos."""
    from app.agent.orders import business_orders, my_orders
    from app.supply import send

    biz = await business_orders(conn, owner_id, None)
    await send.attach(conn, biz)
    jobs: dict[str, dict] = {}        # urun ilaninin siparisi: yeri isletme sayfasi degil, ilanin kendi isi (7.21)
    for o in biz:
        new, back = o["status"] == "accepted" and "shipment" not in o and "return" not in o, o.get("can_reject")
        way = (o.get("supply") or {}).get("send")      # siteden iletilen katalog siparisi yalniz onay ya da engel varken saticiyi bekler (13.19 m)
        new = new and not (way and way["state"] in ("check", "label", "order", "sent") and not way["error"])
        if "job_id" in o and (new or back):
            j = jobs.setdefault(o["job_id"], {"intent_id": o["job_id"], "item": o["items"][0]["name"], "new": 0, "back": 0})
            j["back" if back else "new"] += 1
    return {"orders": await my_orders(conn, owner_id), "order_jobs": list(jobs.values())[:6],
            "order_requests": sum(1 for o in biz if o["status"] == "pending" and "job_id" not in o)}


async def _bookings(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Randevularim (musteri olarak) ve randevu sayfalarima gelen, onay bekleyen istekler.
    005_bookings.sql yuklu degilse bos (panel bozulmaz)."""
    from psycopg import errors

    from app.agent.booking import business_bookings, my_bookings, waits

    try:
        async with conn.transaction():
            mine = await my_bookings(conn, owner_id)
            biz = await business_bookings(conn, owner_id, None)
            wait = await waits(conn, owner_id)
    except (errors.UndefinedTable, errors.UndefinedFunction):
        return {"bookings": [], "booking_requests": 0}
    return {"bookings": mine, "waits": wait, "booking_requests": sum(1 for b in biz if b["status"] == "pending")}


async def _results(conn: AsyncConnection) -> dict:
    """Sonucunu bekleyenler (056): gerceklesti mi sorusu iki tarafa ayri sorulur. 056 kurulmamissa results
    FlowError(503) verir; panel bolumu gostermez ve eksik oldugunu soyler (`_part`)."""
    from app import results

    return {"results_pending": await results.pending(conn, 20)}


async def forget(conn: AsyncConnection, owner_id: UUID, memory_id: UUID) -> None:
    cur = await conn.execute(
        "DELETE FROM core.memories WHERE id = %s AND owner_id = %s RETURNING id", (memory_id, owner_id)
    )
    if not await cur.fetchone():
        raise FlowError("kayıt bulunamadı", 404)
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,'user','app','inbound','memory_deleted','{}'::jsonb)""",
        (owner_id,),
    )


async def _tool_parts(part: Callable[..., Awaitable[Any]], conn: AsyncConnection, owner_id: UUID) -> dict:
    """Isletme araclarinin ozetleri: yalniz verisi olan arac gorunur (musterisi, stogu, defteri ...)."""
    out: dict = {}
    # Musteri defteri (018): yalniz musterisi olan isletmede; takip tarihi gelenler uyari olur
    from app import crm

    if (cs := await part("crm", lambda: crm.summary(conn, owner_id))) and cs["count"]:
        out["crm"] = cs
    # Randevu takvimi (104): randevu alan sayfasi olan isletmede; onay bekleyenler sayi olur
    from app import agenda

    if a := await part("calendar", lambda: agenda.summary_today(conn, owner_id)):
        out["calendar"] = a
    # Izin ve calisma plani (019): yalniz ekipli ya da izni olan isletmede; bekleyen izin istegi uyari olur
    from app import hrm

    if (hs := await part("hrm", lambda: hrm.summary(conn, owner_id))) and (hs["team"] or hs["pending"]):
        out["hrm"] = hs
    # Stok ve tedarik (020): yalniz stok tutan isletmede; az kalanlar uyari olur
    from app import stock

    if (ss := await part("stock", lambda: _quiet(stock.summary(conn, owner_id)))) and ss["tracked"]:
        out["stock"] = ss
    # Kampanyalar (063): yalniz fiyatli sayfasi olan isletmede; bitmesine 3 gunden az kalan uyari olur
    from app import promos

    if pr := await part("promos", lambda: _quiet(promos.summary(conn, owner_id))):
        out["promos"] = pr
    # Sponsorlu yer (066): yalniz yayinda kaydi olan hesapta
    from app import sponsor

    if sp := await part("sponsor", lambda: _quiet(sponsor.summary(conn, owner_id))):
        out["sponsor"] = sp
    # Gelir-gider defteri (022): yalniz defterinde kayit ya da yazilmayi bekleyen isi olan isletmede
    from app import cashbook

    if cb := await part("cashbook", lambda: _quiet(cashbook.summary(conn, owner_id))):
        out["cashbook"] = cb
    # Is emirleri (024): yalniz acik isi olan isletmede; geciken ve bugun teslim edilecekler uyari olur
    from app import workorders

    if wo := await part("workorders", lambda: _quiet(workorders.summary(conn, owner_id))):
        out["workorders"] = wo
    # Belgeler (062): belge akisinda kesilmis belgesi olan herkes (kisi ya da isletme)
    from app import documents

    if dc := await part("documents", lambda: _quiet(documents.summary(conn, owner_id))):
        out["documents"] = dc
    # Abonelik ve paket (025): yalniz tanimi ya da satisi olan isletmede; yenilemesi yaklasanlar uyari olur
    from app import packages

    if pk := await part("packages", lambda: _quiet(packages.summary(conn, owner_id))):
        out["packages"] = pk
    return out


async def tools(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Sol kenardaki "Araclar": panelle ayni kural (yalniz verisi olan arac), ama panelin geri kalani okunmaz.
    Her arac adresi, adi, tek satir durumu ve (varsa) bekleyen sayisiyla gelir."""
    from app.screens.compose import tools_of

    failed: list[str] = []

    async def part(name: str, fn: Callable[[], Awaitable[Any]], default: Any = None) -> Any:
        return await _part(conn, name, fn, default, failed)

    # Rolun sayfasi ("Sayfam"): isletme sayfasi da bir aractir; sayfa bir istir, adresi o isin adresi
    pages = await part("role_pages", lambda: _role_pages(conn, owner_id), {})
    names = {r["edge_id"]: r["label"] for r in await part("roles", lambda: user_roles(conn, owner_id), [])} if pages else {}
    mine = [{"id": "page", "title": "Sayfam" + (f" · {names[e]}" if len(pages) > 1 and names.get(e) else ""),
             "href": "/is/" + pg["intent_id"], "label": "yayında" if pg["live"] else "taslak", "sub": "", "badge": 0}
            for e, pg in pages.items()]
    return mine + tools_of(await _tool_parts(part, conn, owner_id))


async def _more(conn: AsyncConnection, owner_id: UUID, ready: set[str], caps: set[str]) -> list[dict]:
    """Isletmenin henuz kullanmadigi araclar (compose.more_tools). Bir sayfasinda acik olan yuzey kapali sayilmaz."""
    from app import catalog
    from app.screens.compose import more_tools

    cur = await conn.execute("""SELECT DISTINCT attributes ->> 'type' AS t FROM core.nodes
                                 WHERE owner_id = %s AND kind = 'listing' AND status = 'active' AND attributes ? 'capabilities'""", (owner_id,))
    shut = [catalog.closed_in(r["t"]) for r in await cur.fetchall()]
    return more_tools(ready, caps, set(frozenset.intersection(*shut)) if shut else set())


async def more(conn: AsyncConnection, owner_id: UUID, ready: list[dict]) -> list[dict]:
    """Sol kenardaki "Diger araclar": isletme sayfasi olan, icinde henuz kayit olmayan araclari da bulur."""
    by_role = await _part(conn, "more_tools", lambda: _caps(conn, owner_id), {}, [])
    return await _part(conn, "more_tools", lambda: _more(conn, owner_id, {t["id"] for t in ready}, {c for x in by_role.values() for c in x}),
                       [], []) if by_role else []


async def role(conn: AsyncConnection, owner_id: UUID, key: str) -> dict | None:
    """Sag paneldeki Rol sekmesi: secili rolun sayfasi, isleri, araclari, meslegi, belgeleri, hizli isleri ve o rolde hatirlananlar.
    Rol izolasyonu: yalniz bu rolun kaydi okunur. Kisinin boyle bir rolu yoksa None."""
    from app.screens.compose import starters

    row = next((r for r in await user_roles(conn, owner_id) if r["name"] == key), None)
    if row is None:
        return None
    failed: list[str] = []
    acts = await _part(conn, "role_actions", lambda: _role_actions(conn, owner_id, [row]), {}, failed)
    pages = await _part(conn, "role_pages", lambda: _role_pages(conn, owner_id), {}, failed)
    out = _role_item(row, acts, pages)
    out["memories"] = await _part(conn, "memories", lambda: _memories(conn, owner_id, row["edge_id"]), [], failed)
    caps = (await _part(conn, "starters", lambda: _caps(conn, owner_id), {}, failed)).get(key)
    out["starters"] = starters(caps) if caps else []
    if out["page"]:       # isletme araclari sayfasi olan rolun icindedir (Panelim ile ayni kural)
        mine = await tools(conn, owner_id)
        out["tools"] = [t for t in mine if t["id"] != "page"]
        out["more"] = await more(conn, owner_id, mine)
    return out


async def search_off(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Sahibin yayindaki, ozel nitelikli olmayan ve arama onayi verilmemis isletme sayfalari (en cok 3)."""
    cur = await conn.execute(
        f"""SELECT i.id AS intent_id, n.name FROM core.intents i CROSS JOIN LATERAL {LISTING_ID} l
             JOIN core.nodes n ON n.owner_id = i.owner_id AND n.id = l.id
            WHERE i.owner_id = %s AND i.kind = 'offer_booking' AND n.kind = 'listing' AND n.status = 'active'
              AND n.attributes ->> 'kind' = 'offer_booking' AND NOT n.attributes ? 'unlisted'
              AND coalesce(n.attributes ->> 'search', 'false') <> 'true'
              AND (n.attributes ->> 'expires_at')::timestamptz > now()
            ORDER BY n.updated_at DESC LIMIT 3""", (owner_id,))
    return [{"intent_id": str(r["intent_id"]), "name": r["name"]} for r in await cur.fetchall()]
