"""Kullanici paneli: kim oldugu, rolleri, isleri, N3'un hatirladiklari ve bugunku kullanim.

Yalniz okur (L0); her sorgu owner_id ile ve RLS altinda calisir: kullanici yalniz kendi verisini gorur.
Hafiza silme kullanicinin hakkidir (Anayasa 6.5, 8.4).
"""

from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection

from app.agent.flow import FlowError
from app.agent.jobs import count_archived, list_jobs
from app.agent.journeys import kind_label
from app.agent.match import received
from app.agent.roles import occupation_allowed, user_roles
from app.config import get_settings
from app.sms import sms_enabled
from app.workspace import memberships

MEMORY_LABELS = {
    "preference": "Tercih",
    "feedback": "Geri bildirim",
    "rule": "Kural",
    "fact": "Bilgi",
    "experience": "Deneyim",
}


async def panel(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, verified: bool,
                org: dict | None = None) -> dict:
    """org: kurum adina calisirken (039) kurumun bilgisi; o zaman panel kurumun panelidir ve kisinin kendi
    bolumleri (Bilgilerim, giris ve guvenlik, sohbet silme, misafir kaydi, ekip uyelikleri) gosterilmez."""
    role_rows = await user_roles(conn, owner_id)  # dinamik roller (roles.py)

    # Her rolde yapilanlar: SABIT is turune gore toplam ve acik sayisi (rol izolasyonu: rol kenarina gore).
    # Etiket modelin serbest eylem metninden degil, sabit listeden gelir: "Satış"/"Satmak" gibi ikilik olmaz.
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
    # Her rolun sayfasi ("Sayfam"): varsa acik sayfa isi ve yayinda olup olmadigi
    cur = await conn.execute(
        """SELECT DISTINCT ON (role_edge_id) role_edge_id, id, phase FROM core.intents
            WHERE owner_id = %s AND kind = 'offer_booking' AND role_edge_id IS NOT NULL
              AND state NOT IN ('closed','failed','expired','cancelled') AND ttl_expires_at > now()
            ORDER BY role_edge_id, (phase = 'booking_live') DESC, updated_at DESC""", (owner_id,))
    pages = {x["role_edge_id"]: {"intent_id": str(x["id"]), "live": x["phase"] == "booking_live"}
             for x in await cur.fetchall()}
    roles = [
        {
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
        for r in role_rows
    ]

    jobs = await list_jobs(conn, owner_id, limit=50)
    counts = {
        "open": len(jobs),
        # Seni bekleyen: cevaplanacak bir sorusu olan isler. Sirada: henuz baslanmamis (coklu mesajdan doganlar).
        "need_you": sum(1 for j in jobs if (j["phase"] in ("collect", "confirm", "pick_providers") and j["has_card"])
                        or j["phase"] == "setup"),
        "queued": sum(1 for j in jobs if j["phase"] == "collect" and not j["has_card"]),
        "waiting": sum(1 for j in jobs if j["phase"] == "awaiting_quotes" and not j["quotes"]),
        "quotes": sum(j["quotes"] for j in jobs),
        # 48 saat dokunulmayan taslaklar (ozet onaylanmamis): silinmez, Arsiv'den geri alinir
        "archived": await count_archived(conn, owner_id),
    }

    memories = []
    if role_edge_id is not None:  # rol izolasyonu: yalniz etkin rolun hafizasi (Anayasa 2.3)
        cur = await conn.execute(
            """SELECT id, memory_type, status, content FROM core.memories
                WHERE owner_id = %s AND role_edge_id = %s AND status <> 'archived'
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY importance DESC, created_at DESC LIMIT 20""",
            (owner_id, role_edge_id),
        )
        memories = [
            {
                "id": str(m["id"]),
                "type": MEMORY_LABELS.get(m["memory_type"], m["memory_type"]),
                "proposed": m["status"] == "proposed",
                "content": m["content"][:300],
            }
            for m in await cur.fetchall()
        ]

    from app.llm.client import daily_limit, user_calls_today

    used = await user_calls_today(conn, owner_id)
    work = {**await _bookings(conn, owner_id), **await _orders(conn, owner_id), **await _results(conn)}
    await _reviewable(conn, owner_id, work)

    out = {
        "level": "Doğrulanmış" if verified else "Misafir",
        "verified": verified,
        "roles": roles,
        "jobs": counts,
        "recent": [{"intent_id": j["intent_id"], "title": j["title"], "status": j["status"]} for j in jobs[:5]],
        "memories": memories,
        # Misafir: isler yalniz bu tarayicida ve oturum suresi kadar durur; telefonla kayit kalici yapar
        "guest_save": None if verified or org else {
            "days": get_settings().guest_ttl_days,
            "available": sms_enabled(),  # N3_SMS_PROVIDER=none iken "yakinda" gorunur
        },
        "interests": await received(conn, owner_id, limit=10),  # kayitlarina gelen "ilgileniyorum"lar
        **work,
        "workspaces": [] if org else await memberships(conn, owner_id),   # uyesi oldugum isletmeler (016)
        "usage": {"used": used, "limit": await daily_limit(conn, owner_id)},   # 0 = sinirsiz
    }
    # Sohbetlerim ve veri (034): silme, veri seti tercihi, saklama sureleri. 034 kurulmamissa gorunmez.
    from app import privacy

    pv = {"available": False} if org else await privacy.summary(conn, owner_id)
    if pv["available"]:
        out["privacy"] = pv
    # Musteri defteri (018): yalniz musterisi olan isletmede; takip tarihi gelenler uyari olur
    from app import crm

    if (cs := await crm.summary(conn, owner_id))["count"]:
        out["crm"] = cs
    # Izin ve calisma plani (019): yalniz ekipli ya da izni olan isletmede; bekleyen izin istegi uyari olur
    from app import hrm

    hs = await hrm.summary(conn, owner_id)
    if hs["team"] or hs["pending"]:
        out["hrm"] = hs
    # Stok ve tedarik (020): yalniz stok tutan isletmede; az kalanlar uyari olur
    from app import stock

    try:
        ss = await stock.summary(conn, owner_id)
    except FlowError:
        ss = {"tracked": 0}
    if ss["tracked"]:
        out["stock"] = ss
    # Gelir-gider defteri (022): yalniz defterinde kayit ya da yazilmayi bekleyen isi olan isletmede
    from app import cashbook

    try:
        cb = await cashbook.summary(conn, owner_id)
    except FlowError:
        cb = None
    if cb:
        out["cashbook"] = cb
    # Is emirleri (024): yalniz acik isi olan isletmede; geciken ve bugun teslim edilecekler uyari olur
    from app import workorders

    try:
        wo = await workorders.summary(conn, owner_id)
    except FlowError:
        wo = None
    if wo:
        out["workorders"] = wo
    # Abonelik ve paket (025): yalniz tanimi ya da satisi olan isletmede; yenilemesi yaklasanlar uyari olur
    from app import packages

    try:
        pk = await packages.summary(conn, owner_id)
    except FlowError:
        pk = None
    if pk:
        out["packages"] = pk
    # Giris ve guvenlik (028): sifre, iki asamali giris, cikis. 028 kurulmamissa bolum gorunmez.
    if verified and not org:
        from psycopg import errors as pg_errors

        from app import auth
        try:
            async with conn.transaction():
                out["account"] = await auth.account(conn, owner_id)
        except pg_errors.UndefinedTable:
            pass
        # Bilgilerim (029): ad soyad, e-posta, il/ilce, adres ve fatura ozeti; kayitta istenen eksikler
        from app import profile
        vals = await profile.values(conn, owner_id)
        out["profile"] = {"name": vals.get("name"), "email": vals.get("email"), "city": vals.get("city"),
                          "district": vals.get("district"), "addresses": len(vals.get("addresses") or []),
                          "billing": (vals.get("billing") or {}).get("type")}
    # Hizmet kredisi (055): dogrulanmis kisi ve kurum hesabinda; kredisi yoksa yalniz "Kredi yukle" baglantisi
    if verified or org:
        from app import credit

        try:
            out["credit"] = await credit.summary(conn) or {"available": None}
        except FlowError:
            pass
    # Platform yoneticisi: yonetim kisayolu ve bekleyenler (017; yonetici degilse hic gorunmez)
    from app import admin

    if rs := await admin.roles(conn):
        try:
            st = (await admin._q(conn, "SELECT core.admin_stats() AS s"))[0]["s"]
        except FlowError:
            st = {}
        out["admin"] = {"roles": rs, "reports_open": st.get("reports_open", 0),
                        "requests_pending": st.get("requests_pending", 0)}
    # Paneli ve ana ekran onerilerini sunucu kurar (yalniz icerigi olan bolumler, role gore sira)
    from app.assistant.actions import owner_pages
    from app.screens.compose import panel_screen, starters

    # Kurumlarim (039): kurum adina calisirken baslik ve uyeler; kendi adina iken uyesi oldugum kurumlar
    from app import orgs

    if org:
        out["acting"] = {**org, "members": await orgs.members(conn) if org.get("manage") else []}
    else:
        # Kuruma tasinabilecek isletmeler (040): sayfasi olan, hassas olmayan roller (onerilmis rol de; tasimak kabul etmektir) (Kisisel dahil:
        # o zaman yalniz sayfa ve ona bagli kayitlar tasinir)
        movable = [{"key": r["name"], "label": r["label"] + " · sayfam" if r["name"] == "personal" else r["label"]}
                   for r in role_rows if not r["sensitive"] and pages.get(r["edge_id"])]
        out["orgs"] = {"list": await orgs.mine(conn), "verified": verified, "movable": movable}
    out["screen"] = panel_screen(out)
    out["starters"] = starters({c for pg in await owner_pages(conn, owner_id) for c in pg.caps})
    return out


async def _reviewable(conn: AsyncConnection, owner_id: UUID, work: dict) -> None:
    """Yorum birakilabilecek isleri isaretler (013 kurulu degilse hicbiri)."""
    from app.agent.reviews import mark_reviewable, reviewed

    mark_reviewable(work.get("bookings", []), work.get("orders", []), await reviewed(conn, owner_id))


async def _orders(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Siparislerim (musteri) ve onay bekleyen siparis istekleri (isletme). 012 yuklu degilse bos."""
    from app.agent.orders import business_orders, my_orders

    biz = await business_orders(conn, owner_id, None)
    return {"orders": await my_orders(conn, owner_id),
            "order_requests": sum(1 for o in biz if o["status"] == "pending")}


async def _bookings(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Randevularim (musteri olarak) ve randevu sayfalarima gelen, onay bekleyen istekler.
    005_bookings.sql yuklu degilse bos (panel bozulmaz)."""
    from psycopg import errors

    from app.agent.booking import business_bookings, my_bookings

    try:
        async with conn.transaction():
            mine = await my_bookings(conn, owner_id)
            biz = await business_bookings(conn, owner_id, None)
    except (errors.UndefinedTable, errors.UndefinedFunction):
        return {"bookings": [], "booking_requests": 0}
    return {"bookings": mine, "booking_requests": sum(1 for b in biz if b["status"] == "pending")}


async def _results(conn: AsyncConnection) -> dict:
    """Sonucunu bekleyenler (056): gerceklesti mi sorusu iki tarafa ayri sorulur. 056 yuklu degilse bos."""
    from psycopg import errors

    from app import results

    try:
        async with conn.transaction():
            return {"results_pending": await results.pending(conn, 20)}
    except (errors.UndefinedTable, errors.UndefinedFunction):
        return {"results_pending": []}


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
