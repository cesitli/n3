"""Rehberdeki isletme penceresi ve ustlenme (Anayasa 13.18, db/migrations/103_guide_claims.sql).

Rehber satiri klasik bir "firma karti" degil, denklemin hazir halidir: isletme (kim), isi (tur), yeri ve o turun islemleri
bellidir; ziyaretci yalniz rolunu secer. Musteriyse islemi baslatir, is bir sonucla kapanir ve puan o sonuctan dogar.
Isletmenin sahibiyse isletmeyi uzerine alir ve sayfasini kurar.

Kimlik kaniti cekirdektedir (core.guide_claim): listedeki numaranin sahibi olmak. Model karismaz, karar vermez.
"""
from __future__ import annotations

from urllib.parse import quote
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app import catalog
from app import phone as otp
from app.agent.flow import FlowError
from app.db.pool import owner_tx
from app.identity import Principal
from app.places.tr import fold, is_mobile, phone_e164
from app.places.trades import by_key
from app.tools.dilim1 import phone_hmac
from app.tools.registry import PhoneRequired

DONE = ("closed", "failed", "expired", "cancelled")


async def info(conn: AsyncConnection, ids: list) -> dict[str, dict]:
    """Isletme kimligi -> {claimed, listing_id, hidden, rating}. 103 kurulmadiysa bos: rehber eskisi gibi calisir."""
    if not ids:
        return {}
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.guide_info(%s::uuid[])", ([str(i) for i in ids],))
            rows = await cur.fetchall()
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return {}
    return {str(r["id"]): {"claimed": r["claimed"], "listing_id": str(r["listing_id"]) if r["listing_id"] else None,
                           "hidden": r["hidden"], "rating": {"avg": float(r["avg"]), "count": r["n"]} if r["n"] else None}
            for r in rows}


async def _node(conn: AsyncConnection, node_id: UUID) -> dict:
    cur = await conn.execute(
        """SELECT id, name, city, district, attributes ->> 'phone' AS phone, attributes ->> 'address' AS address,
                  attributes ->> 'website' AS website, attributes ->> 'category' AS category, attributes -> 'categories' AS cats
             FROM core.nodes WHERE id = %s AND kind = 'provider' AND source = 'overture'
              AND visibility = 'public' AND status = 'active'""", (node_id,))
    if (n := await cur.fetchone()) is None:
        raise FlowError("Bu işletme artık listede değil.", 404)
    return n


def type_of(n: dict, asked: str | None = None) -> catalog.Type | None:
    """Isletmenin turu: gelinen sayfanin turu isletmeye uyuyorsa o, yoksa kategorisini en dar kapsayan tur."""
    from app import directory
    from app.places.search import _score

    cats = set(n["cats"] or []) | ({n["category"]} if n["category"] else set())
    row = {"cats": list(cats), "name": n["name"], "category": n["category"], "mobile": True, "phone": True, "conf": 0}
    pages = {t.key: t for t in directory.page_types()}
    if asked in pages and (tr := by_key(asked)) and _score(row, tr) is not None:
        return pages[asked]
    fit = [t for t in pages.values() if n["category"] in t.cats] or [t for t in pages.values() if cats & set(t.cats)]
    return min(fit, key=lambda t: (n["category"] != t.cats[0], len(t.cats), t.key), default=None)


def _masked(e164: str) -> str:
    return f"0{e164[3:6]} *** ** {e164[-2:]}"


async def _mine(conn: AsyncConnection, node_id: UUID) -> dict | None:
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.guide_mine(%s)", (node_id,))
            return await cur.fetchone()
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return None


async def _offers(conn: AsyncConnection, n: dict, t: catalog.Type | None, listing_id: str | None) -> dict:
    """Urun ve hizmetler (13.18 g). own: isletmenin kendi sayfasina yazdiklari ve sayfada yapilabilenler; yoksa items:
    turunde sik sunulanlar (isletmenin listesi degildir, musteri isaretleyip sorar)."""
    from app.agent.match import public_listing
    from app.places import ask as ask_place

    page = await public_listing(conn, UUID(listing_id)) if listing_id else None
    biz = (page or {}).get("business") or {}
    if biz.get("offerings"):
        return {"own": {"items": biz["offerings"][:30], "calls": [k for k in biz.get("capabilities") or [] if page.get(k)]}}
    return {"items": ask_place.usual(t, n)["items"], **({"own": {"items": [], "calls": [k for k in biz.get("capabilities") or [] if page.get(k)]}} if biz else {})}


async def view(conn: AsyncConnection, node_id: UUID, type_key: str | None, owner_id: UUID | None) -> dict:
    """Pencerenin verisi (oturum gerekmez): isletmenin kendi yayimladigi bilgiler, turunun islemleri, puani, ustlenme durumu."""
    from app import directory, equation
    from app.agent import reviews
    from app.places import ask as ask_place
    from app.places.search import ATTRIBUTION

    n = await _node(conn, node_id)
    x = (await info(conn, [node_id])).get(str(node_id))
    mine = await _mine(conn, node_id) if owner_id and x else None
    own = bool(mine and mine["status"] == "active")
    if x and x["hidden"] and not own:
        raise FlowError("Bu işletme artık listede değil.", 404)
    t = type_of(n, type_key)
    res = {j["key"]: j["result"] for j in (await equation.rows(conn))["journeys"]}
    e164 = phone_e164(n["phone"])
    web = n["website"] if (n["website"] or "").startswith(("https://", "http://")) else None
    where = ", ".join(dict.fromkeys(v for v in (n["address"], n["district"], n["city"]) if v))
    label = catalog.current().cat_labels.get(n["category"]) or (t.label if t else None)
    return {
        "id": str(n["id"]), "name": n["name"], "label": label, "city": n["city"], "district": n["district"],
        "address": n["address"], "tel": f"tel:{e164}" if e164 else None, "phone": e164, "website": web,
        "map": "https://www.google.com/maps/search/?api=1&query=" + quote(f"{n['name']}, {where}"),
        "type": t.key if t else None,
        **await _offers(conn, n, t, x["listing_id"] if x else None),
        "when": ask_place.options(t, n)["when"],
        "starts": [{**s, "result": res.get(s["journey"]), "when": ask_place.options(t, n, s["journey"])["when"]} for s in directory.starts(t, n["city"], n["district"])]
        if t and n["city"] else [],
        "reviews": await reviews.public(conn, node_id),
        **({"closed": sorted(shut)} if (shut := catalog.closed_in(t.key if t else None)) else {}),      # meslek kisiti (107)
        "claimable": x is not None,      # 103 kurulu degilse sahip tarafi gosterilmez
        "claim": ("mine" if own else "asked" if mine else "other" if x and x["claimed"] else "none"),
        **({"ref": mine["ref"], "hidden": mine["hidden"], "job": str(mine["intent_id"]) if mine["intent_id"] else None} if mine else {}),
        **({"inbox": await reviews.for_business(conn, owner_id, node_id)} if own else {}),      # yanit bekleyen puanlar
        "page": x["listing_id"] if x else None,
        "source": ATTRIBUTION,
    }


def _db_error(e: errors.Error) -> FlowError:
    msg = str(e.diag.message_primary or "")
    if isinstance(e, errors.UndefinedFunction):
        return FlowError("İşletme üstlenme henüz açık değil.", 503)
    if isinstance(e, errors.UniqueViolation):
        return FlowError("Bu işletme başka bir hesapta. Senin olduğunu düşünüyorsan İletişim sayfasından bize yaz.", 409)
    if isinstance(e, errors.NoDataFound):
        return FlowError("Bu işletme artık listede ya da hesabında değil.", 404)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bugün için başvuru sınırına ulaştın. Yarın tekrar dene.", 429)
    if isinstance(e, errors.InvalidAuthorizationSpecification):
        return FlowError("Doğrulamanın süresi doldu. Yeniden kod iste.", 410)
    if isinstance(e, errors.InsufficientPrivilege):
        if "kurumu" in msg:
            return FlowError("Kurum adına işletme üstlenmek için kurumu yönetme yetkin olmalı.", 403)
        err = FlowError("İşletmeni üzerine almak için önce telefonunu doğrula.", 403)
        err.__cause__ = PhoneRequired(msg)
        return err
    raise e


async def claim(me: Principal, node_id: UUID, way: str | None, ip: str, type_key: str | None = None) -> dict:
    """Isletmeyi ustlen. way: None (kendi numaram listedekiyle ayniysa hemen) | sms (listedeki cebe kod gonder) |
    code (kod girildi) | review (ekip listedeki numarayi arar). status: active | choose | code | asked."""
    async with owner_tx(me.owner_id) as conn:
        n = await _node(conn, node_id)
        e164 = phone_e164(n["phone"])
        # kod gondermeden once ayni denetimler: numarasi dogrulanmis mi, isletme bosta mi
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT core.guide_claim(%s, %s, %s) AS st",
                                         (node_id, phone_hmac(e164) if e164 else None, way if way in ("code", "review") else None))
                st = (await cur.fetchone())["st"]
        except errors.Error as e:
            err = _db_error(e)
            raise err from err.__cause__
        if st == "active":
            return {"status": "active", "job": str(await _page(conn, me, n, type_key))}
        mine = await _mine(conn, node_id)
        can_sms = bool(e164 and is_mobile(e164))
    if way == "sms" and can_sms:
        try:
            return {"status": "code", **await otp.start(me.person_id, e164, ip, place=node_id)}
        except otp.PhoneError as e:
            raise FlowError(str(e), e.status) from e
    return {"status": "asked" if mine else "choose", "ref": mine["ref"] if mine else None,
            "sms": _masked(e164) if can_sms else None, "phone": bool(e164)}


async def _page(conn: AsyncConnection, me: Principal, n: dict, type_key: str | None) -> UUID:
    """Ustlenilen isletmenin sayfa isi: varsa o, ayni adla kurulmus sayfa varsa o, yoksa bilgileri dolu yeni kurulum."""
    from app.agent import booking

    mine = await _mine(conn, n["id"])
    if mine and mine["intent_id"]:
        return mine["intent_id"]
    cur = await conn.execute(
        """SELECT id, coalesce(constraints #>> '{booking,business_name}', constraints #>> '{booking_draft,business_name}') AS name
             FROM core.intents WHERE owner_id = %s AND kind = %s AND state <> ALL(%s) AND ttl_expires_at > now()
            ORDER BY updated_at DESC LIMIT 50""", (me.owner_id, booking.KIND, list(DONE)))
    job = next((r["id"] for r in await cur.fetchall() if r["name"] and fold(r["name"]) == fold(n["name"])), None)
    if job is None:
        t = type_of(n, type_key)
        known = {"type": t.key if t else catalog.OTHER_TYPE, "name": n["name"][:80], "phone": n["phone"], "address": n["address"]}
        row = await booking.start(conn, me.owner_id, me.role_edge_id, f"{n['name']} için sayfa kurmak istiyorum"[:300],
                                  {"city": n["city"], "district": n["district"]}, known=known)
        job = row["id"]
    await conn.execute("SELECT core.guide_set(%s, %s)", (n["id"], job))
    return job


async def of_job(conn: AsyncConnection, intent_id: UUID) -> dict | None:
    """Sayfa isinin rehberdeki isletmesi: {id, name, hidden}; rehberden ustlenilmediyse None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.guide_job(%s)", (intent_id,))
            r = await cur.fetchone()
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return None
    return {**r, "id": str(r["id"])} if r else None


async def show(conn: AsyncConnection, node_id: UUID, hidden: bool) -> dict:
    """Ustlenen, isletmesini rehberden gizler ya da geri acar (rehber yenilense de gecerli kalir)."""
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.guide_set(%s, NULL, %s)", (node_id, hidden))
    except errors.Error as e:
        raise _db_error(e) from e
    return {"ok": True, "hidden": hidden}


async def want(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, node_id: UUID, ask=None,
               type_key: str | None = None, more: list[UUID] = ()) -> dict:
    """Is bu isletmenin penceresinden basladi: oneri listesinde ilk o gelir ve yalniz o secili olur. more: giris sayfasinda
    onunla birlikte isaretlenenler; hepsi basta ve secili gelir."""
    n = await _node(conn, node_id)
    rest = [str((await _node(conn, x))["id"]) for x in dict.fromkeys(more) if x != node_id]
    cur = await conn.execute(
        """UPDATE core.intents SET constraints = constraints || jsonb_build_object('wanted_place', %s::text, 'wanted_more', %s::jsonb)
            WHERE id = %s AND owner_id = %s AND state <> ALL(%s) RETURNING coalesce(constraints ->> 'route', kind) AS kind, constraints""", (str(node_id), Jsonb(rest), intent_id, owner_id, list(DONE)))
    if (r := await cur.fetchone()) is None:
        raise FlowError("iş bulunamadı", 404)
    if ask is not None and not (r["constraints"] or {}).get("sensitive_flag"):      # pencerede isaretledikleri de ise yazilir
        from app.places import ask as ask_place

        # Is baska bir isleme donduyse ve o islemde yer ayirtilmiyorsa gun sorusu duser
        opt = ask_place.options(type_of(n, type_key), n, r["kind"])
        keep = ask if opt["when"] else ask.model_copy(update={"day": None})
        await ask_place.save(conn, owner_id, intent_id, node_id, ask_place.clean(keep, opt))
    return {"ok": True, "name": n["name"], "count": 1 + len(rest)}


async def with_wanted(conn: AsyncConnection, owner_id: UUID, r: dict, local: dict | None) -> dict | None:
    """Isin acildigi isletme listenin basinda ('wanted'); listede yoksa eklenir."""
    from app.places.search import ATTRIBUTION, asked_places

    c = r.get("constraints") or {}
    if not c.get("wanted_place") or c.get("sensitive_flag"):
        return local
    items, rows, n = (local or {}).get("items") or [], [], None
    for wid in [c["wanted_place"], *(c.get("wanted_more") or [])]:
        try:
            x = await _node(conn, UUID(wid))
        except (FlowError, ValueError):
            continue     # rehberden kalkti: is digerleriyle surer
        n = n or x
        row = next((r_ for r_ in items if r_["node_id"] == wid), None)
        if row is None:
            e164 = phone_e164(x["phone"])
            t = type_of(x, c.get("type"))
            row = {"node_id": wid, "name": x["name"], "city": x["city"], "district": x["district"],
                   "label": catalog.current().cat_labels.get(x["category"]) or (t.local_label if t else ""),
                   "reach": None if not e164 else "whatsapp" if is_mobile(e164) else "phone",
                   "asked": wid in await asked_places(conn, owner_id, r["id"])}
        rows.append({**row, "wanted": True})
    if n is None:
        return local
    first = {x["node_id"] for x in rows}
    items = [*rows, *(x for x in items if x["node_id"] not in first)]
    if local and not local.get("needs_place"):
        return {**local, "items": items, "count_here": max(local.get("count_here") or 0, len(rows))}
    return {"trade": rows[0]["label"], "trade_key": None, "source": ATTRIBUTION, "needs_place": False, "href": None,
            "place": {"city": n["city"], "district": n["district"], "by": "wanted"}, "items": items,
            "count_here": len(rows), "count_city": len(rows), "widened": False}


def known_draft(draft: dict, known: dict) -> dict:
    """Sayfa kurulumunun bilinen alanlari: ad ve iletisim acik veriden gelir. Telefon yazili gelir ama
    sahibi kurulumda gorup yayinlamadan acilmaz (13.11, booking._contact_gap)."""
    from app.agent.booking import Contact

    out = {**draft, "business_name": known["name"]}
    contact: dict = {}
    for k in ("phone", "address"):
        try:
            if v := getattr(Contact(**{k: known.get(k)}), k):
                contact |= {k: v, **({"show_phone": False} if k == "phone" else {})}
        except ValidationError:      # acik verideki deger formun kuralina uymuyor: sahibi kendisi yazar
            continue
    return {**out, **({"contact": contact} if contact else {})}
