"""Kisinin kendi islerini sohbetten bulmasi ve yonetmesi (Sozlesmeler 1.12).

"XML yüklemem ne durumda", "ürün satışını durdur", "ilanımı yayından kaldır": isin su anki durumu ve o an yapilabilecekler
sohbetin icine gelir, kisi baska bir yere gonderilmez. Neyin hangi durumda yapilabilecegi kodda degil sozluktedir
(db/seed/job_controls.json). Model yalniz kisinin kendi isini ve listedeki islemi secer; isin onun oldugunu, islemin o an gecerli
oldugunu ve gereken onayi cekirdek denetler.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection

from app import supply
from app.agent.flow import FlowError
from app.places.tr import fold
from app.supply import state, texts

SEED_PATH = Path(__file__).resolve().parent.parent.parent / "db" / "seed" / "job_controls.json"
STATUS = "durum"            # islem degil: isin su anki durumu istendi
MODEL_JOBS = 20             # modele giden en cok is (TurnOut.devam siniri)


@lru_cache(maxsize=1)
def _book() -> dict:
    return json.loads(SEED_PATH.read_text(encoding="utf-8"))


def controls() -> list[dict]:
    return _book()["controls"]


def flags(j: dict) -> set[str]:
    """Isin durum isaretleri (jobs.list_jobs satirindan). Sozlukteki if / not bunlara bakar."""
    from app.agent.chitchat import waiting
    from app.agent.jobs import CLOSED_STATUS
    from app.agent.match import OPEN_PHASES

    if j.get("catalog"):
        return {"catalog", *(j.get("feed") or ())}
    if j.get("page"):
        return {"page", "live" if j["phase"] == "booking_live" and not (j.get("page_renew") or {}).get("ended") else "setup"}
    return {k for k, on in (("archived", j.get("archived")), ("listed", j.get("listed")), ("quotes", j.get("quotes")), ("matched", j["phase"] == "fulfil"), ("asks", waiting(j)),
                            ("can_list", j["phase"] in OPEN_PHASES and j.get("status") != CLOSED_STATUS)) if on}


def allowed(j: dict) -> list[dict]:
    """Bu iste su an yapilabilecekler, sozluk sirasiyla."""
    have = flags(j)
    return [c for c in controls() if have.issuperset(c.get("if") or ()) and not have.intersection(c.get("not") or ())]


def _fill(text: str, j: dict, facts: dict) -> str:
    return text.format(baslik=j["title"], kaynak=facts.get("host") or "Tedarikçi", satista=state.number(facts.get("live") or 0),
                       metin=state.number(facts.get("texts") or 0), acik=state.number(facts.get("open") or 0))


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
def for_model(rows: list[tuple[int, dict]], here: str | None = None, last: str | None = None) -> dict:
    """Modele giden isler: ne oldugu, su anki durumu ve o an yapilabilecekler; islemlerin ne yaptigi bir kez yazilir."""
    out, used = [], {}
    for n, j in rows:
        can, have = allowed(j), flags(j)
        used |= {c["key"]: c["does"] for c in can}
        kind = next((k["ne"] for k in _book()["kinds"] if have.issuperset(k["if"])), None)
        out.append({"no": n, "baslik": j["title"], **({"ne": kind} if kind else {}), "durum": j["status"], **({"rol": j["role"]} if j["role"] else {}),
                    **({"arsivde": True} if j.get("archived") else {}), "yapilabilir": [c["key"] for c in can], **({"bu_sayfa": True} if j["intent_id"] == here else {}),
                    **({"son_bakilan": True} if j["intent_id"] == last != here else {})})
    return {"acik_isler": out, "is_eylemleri": used} if out else {}


async def jobs_for(conn: AsyncConnection, owner_id: UUID, text: str, here: str | None = None, last: str | None = None) -> list[dict]:
    """Modelin gorecegi isler, en cok MODEL_JOBS: baktigi is, cumlede adi gecenler (Arsivdekiler dahil), kataloglar, yayinda olan ya da teklif
    gelenler, sonra en yeniler. Eskiyen bir is bu yuzden sohbetten bulunamaz olmaz."""
    from app.agent.jobs import list_jobs
    from app.agent.navigate import named, plain_words

    words = [w for w in plain_words(text) if len(w) > 3]
    said = lambda j: any(named(w, f"{j['title']} {j.get('role') or ''}") for w in words)  # noqa: E731
    jobs = await list_jobs(conn, owner_id, limit=100)
    if words:
        jobs += [j for j in await list_jobs(conn, owner_id, limit=50, archived=True) if said(j)]
    first = sorted(jobs, key=lambda j: (j["intent_id"] != here, j["intent_id"] != last, not said(j), not j["catalog"], not (j["listed"] or j["quotes"])))[:MODEL_JOBS]
    keep = {j["intent_id"] for j in first}
    return [j for j in jobs if j["intent_id"] in keep]


# ---------------------------------------------------------------------------
# Sohbetteki kart
# ---------------------------------------------------------------------------
async def _job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent.jobs import job_detail

    return await job_detail(conn, owner_id, intent_id)      # baskasinin ya da kapanmis isi: 404


async def _facts(conn: AsyncConnection, owner_id: UUID, j: dict) -> tuple[dict, list[dict]]:
    """Kartin satirlari: gercek kayitlardan. Donus: (cumlelerde kullanilan bilgiler, satirlar)."""
    iid = UUID(j["intent_id"])
    if j["catalog"]:
        f = (await state.of(conn, owner_id, [j["intent_id"]])).get(j["intent_id"])
        if f is None:
            return {}, []
        st, live = f["stats"], await state.on_sale(conn, owner_id, f["id"]) if f["state"] == "live" else None
        j["status"] = state.say(f, live)
        held = sorted((st.get("held") or {}).items(), key=lambda x: -x[1]) if f["state"] == "live" else []
        own = await texts.summary(conn, owner_id, {**f, "config": {}}) if f["stats"].get("texts") else None
        more = {"texts": own["open"] + own["alike"], "open": own["open"]} if own else {}
        rows = [("Dosyadaki ürün", state.number(st["count"]) if st.get("count") else None), ("Satışta", state.number(live) if live is not None else None),
                *((f"Satışta değil: {supply.rule.WAIT.get(k, k)}", state.number(n)) for k, n in held[:4] if n),
                ("Onayını bekleyen özgün metin", state.number(more["texts"]) if own else None),
                ("Son okuma", {"at": f["read_at"].isoformat()} if f["read_at"] else None),
                ("Sıradaki okuma", {"at": f["due_at"].isoformat()} if f["due_at"] and not state.busy(f) and f["state"] in ("live", "reading") else None)]
        return {"host": f["host"], "live": live, **more}, [{"k": k, **(v if isinstance(v, dict) else {"v": v})} for k, v in rows if v is not None]
    if not j["quotes"]:
        return {}, []
    from app.agent.outputs import job_outputs

    quotes = [o for o in await job_outputs(conn, owner_id, iid) if o["kind"] == "quote"][:5]
    return {}, [{"k": o["title"][:200], "v": o.get("amount") or "Tutar yazmıyor"} for o in quotes]


async def card(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, ask: str | None = None, done: str | None = None) -> list[dict]:
    """Isin sohbetteki karti ve onay bekleyen istekleri. ask: onayi sorulan islem; done: az once yapilanin cumlesi."""
    j = await _job(conn, owner_id, intent_id)
    facts, rows = await _facts(conn, owner_id, j)
    can = allowed(j)
    away = await _roles(conn, owner_id, j) if any(c.get("role") for c in can) else []
    can = [c for c in can if away or not c.get("role")]
    ops = [{"id": c["key"], "label": c["label"], **({"ask": _fill(c["ask"], j, facts)} if c.get("ask") else {}), **({"open": True} if c.get("open") else {}),
            **({"final": True} if c.get("final") else {}), **({"goods": True} if c.get("goods") else {}), **({"role": True} if c.get("role") else {})} for c in can if c.get("goods") in (None, "look")]
    if any(c["key"] == ask and c.get("show") == "texts" for c in can):      # neyi onayladigini gorsun
        rows += [{"k": x["name"][:200], "v": x["text"] if len(x["text"]) <= 200 else x["text"][:197].rsplit(" ", 1)[0] + "…"} for x in (await texts.samples(conn, owner_id, intent_id))["items"][:3]]
    asks = {c["key"] for c in can if c.get("ask") or c.get("role")}
    blocks: list[dict] = [{"type": "job", "id": "job", "intent_id": j["intent_id"], "name": j["title"], "role": j.get("role"), "status": j["status"], "running": bool(j.get("running")),
                           "progress": j["progress"], "next": next((s["label"] for s in j.get("plan") or [] if s.get("status") != "done"), None), "rows": rows, "ops": ops,
                           "ask": ask if ask in asks else None, "done": done, "roles": [{"key": r["name"], "label": r["label"]} for r in away[:12]]}]
    if j.get("page") and "live" in flags(j):
        blocks += await _requests(conn, owner_id, intent_id)
    return blocks


async def _requests(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> list[dict]:
    """Sayfaya gelen ve onay bekleyen randevu, siparis: onay dugmeleri kendi kartinda."""
    from app.agent.booking import business_bookings
    from app.agent.orders import business_orders
    from app.assistant.actions import owner_pages

    p = next((x for x in await owner_pages(conn, owner_id) if x.intent_id == intent_id and x.listing_id), None)
    if p is None:
        return []
    wait = lambda rows: [r for r in rows if r["status"] == "pending"]  # noqa: E731
    books, orders = wait(await business_bookings(conn, owner_id, p.listing_id)), wait(await business_orders(conn, owner_id, p.listing_id))
    return [*([{"type": "booking_requests", "id": "booking_requests", "slots": "booking" in p.caps, "data": books}] if books else []),
            *([{"type": "order_requests", "id": "order_requests", "data": orders}] if orders else [])]


# ---------------------------------------------------------------------------
# Islemler
# ---------------------------------------------------------------------------
def _supply(action: str) -> Callable[..., Awaitable[None]]:
    async def run(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
        await supply.act(conn, owner_id, intent_id, action)
    return run


async def _texts(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    f = await supply.row(conn, owner_id, intent_id)
    await texts.approve(conn, owner_id, intent_id, texts.TextsIn(ok=True, later=bool((f["config"].get("texts") or {}).get("later"))))


async def _off(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    from app.agent.match import set_visibility

    await set_visibility(conn, owner_id, intent_id, on=False)


async def _page_off(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    from app.agent.booking import unpublish

    await unpublish(conn, owner_id, intent_id)


async def _restore(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    from app.agent.jobs import restore_job

    await restore_job(conn, owner_id, intent_id)


async def _close(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    from app.agent.jobs import close_job

    await close_job(conn, owner_id, intent_id)


RUN: dict[str, Callable[..., Awaitable[None]]] = {
    **{f"supply.{a}": _supply(a) for a in ("read", "pause", "resume", "prices", "drop", "loss")},
    "supply.texts": _texts, "listing.off": _off, "page.unpublish": _page_off, "job.restore": _restore, "job.close": _close}


async def _roles(conn: AsyncConnection, owner_id: UUID, j: dict) -> list[dict]:
    from app.agent.roles import targets

    if j["sensitive"]["job"] or j["sensitive"]["role"]:
        return []
    cur = await conn.execute("SELECT role_edge_id AS e FROM core.intents WHERE id = %s AND owner_id = %s", (j["intent_id"], owner_id))
    return await targets(conn, owner_id, (await cur.fetchone())["e"])


async def role_said(conn: AsyncConnection, owner_id: UUID, j: dict, said: str) -> str | None:
    """Kisinin soyledigi rol, tasinabilecek rollerinden hangisi (anahtar). Bulunamazsa None: kartta secer."""
    want = fold(said)
    rows = await _roles(conn, owner_id, j) if want else []
    return next((r["name"] for r in rows if fold(r["label"]) == want or r["name"] == want), None)


async def role_tip(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, chosen: UUID | None) -> str | None:
    """Is, kisinin sectigi rolde degilse ya da kisi rol secmediyse hangi rolde oldugu ve nasil tasinacagi soylenir."""
    j = await _job(conn, owner_id, intent_id)
    away = await _roles(conn, owner_id, j)
    to = next((r for r in away if r["edge_id"] == chosen), None) if chosen else next(iter(away), None)
    return f"Bu iş “{j['role'] or 'Kişisel'}” rolünde duruyor. “{to['label']} rolüme taşı” yazarsan taşırım." if to else None


async def move(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, key: str) -> tuple[str, list[dict]]:
    """Isi baska role tasir. Yayindaki ilani da o rolun olur; katalogun urunleri arkada, siradaki islemede degisir."""
    from psycopg.types.json import Jsonb

    from app.agent.booking import role_ref

    j = await _job(conn, owner_id, intent_id)
    c = next((c for c in allowed(j) if c.get("role")), None)
    r = next((r for r in await _roles(conn, owner_id, j) if r["name"] == key), None)
    if c is None or r is None:
        raise FlowError("Bu iş o role taşınamıyor.", 409)
    cur = await conn.execute("""UPDATE core.intents SET role_edge_id = %s, constraints = constraints || '{"role_fixed": true}' WHERE id = %s AND owner_id = %s
                                RETURNING constraints ->> 'listing_id' AS lid""", (r["edge_id"], intent_id, owner_id))
    if lid := (await cur.fetchone())["lid"]:
        await conn.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s AND owner_id = %s AND kind = 'listing'",
                           (Jsonb({"role_ref": role_ref(r["edge_id"]), "role_label": r["label"]}), lid, owner_id))
    if j["catalog"]:
        await conn.execute("UPDATE core.supply_feeds SET due_at = now() WHERE intent_id = %s AND owner_id = %s AND state = 'live'", (intent_id, owner_id))
    said = c["done"].format(rol=r["label"])
    return said, await card(conn, owner_id, intent_id, done=said)


async def goods(conn: AsyncConnection, owner_id: UUID, do: str, q: str, job: UUID | None = None) -> tuple[str, list[dict], list[dict]]:
    """Katalogdaki tek tek urunler. do: look | off | on. Donus: (yanit, blok, "evet" denince degisecek urunler)."""
    from app.supply import goods as shelf

    v, q = await shelf.look(conn, owner_id, q, job), " ".join(q.split())[:80]
    if not v["total"]:
        return (f"Kataloğunda “{q}” diye bir ürün bulamadım. Adını dosyadaki gibi ya da daha kısa yazar mısın?" if q else "Kataloğunda okunmuş ürün yok."), [], []
    n, live = v["total"], len(v["on"])
    change, ask = v[{"off": "on", "on": "off"}[do]] if do != "look" else [], None
    count = state.number
    if v["near"]:
        said, change = f"“{q}” adıyla birebir uyan ürün bulamadım, en yakınları bunlar.", []
    elif not q:
        said, change = (f"Satışta {count(live)} ürünün var, dosyada {count(n)} ürün." if do == "look" else "Hangi ürünü kastettiğini seç ya da adını yaz.") + (
            " Aradığını adıyla yazarsan onu getiririm." if n > len(v["rows"]) and do == "look" else ""), []
    elif do == "look":
        said = f"“{q}” için {count(n)} ürün buldum, {count(live)} tanesi satışta." if n > 1 else f"“{v['rows'][0]['name']}”: {v['rows'][0]['note']}."
    elif not change:
        said = f"“{q}” zaten satışta değil." if do == "off" else f"“{q}” için senin satıştan çektiğin bir ürün yok."
    elif len(change) > shelf.ALL:
        said, change = f"“{q}” için {count(len(change))} ürün uyuyor. Adını biraz daha belirgin yaz ya da aşağıdan seç.", []
    else:
        one = next(r["name"] for r in v["rows"] if r["sku"] == change[0]["sku"]) if len(change) == 1 else None
        said = ask = (f"“{one}” " if one else f"“{q}” için uyan {count(len(change))} ürünün hepsi ") + (
            "satıştan çekilsin mi? Kataloğun kalanı satışta kalır, istediğin an geri koyabilirsin." if do == "off" else "yeniden satışa konsun mu?")
    return said, [{"type": "goods", "id": "goods", "q": q or None, "total": n, "rows": v["rows"], "ask": ask, "change": change, "on": do == "on"}], change


async def goods_switch(conn: AsyncConnection, owner_id: UUID, items: list[dict], on: bool) -> tuple[str, list[dict]]:
    from app.supply import goods as shelf

    n = await shelf.switch(conn, owner_id, items, on)
    v = await shelf.look(conn, owner_id, only=items)
    one = f"“{v['rows'][0]['name']}”" if len(items) == 1 and v["rows"] else f"{state.number(n)} ürün"
    said = "Bu ürünün durumu zaten değişmiş." if not n else f"{one} yeniden satışa konuyor, birkaç dakika sürebilir." if on else f"{one} satıştan çekildi. Katalog yenilense de geri gelmez, istersen geri koyarsın."
    return said, [{"type": "goods", "id": "goods", "total": v["total"], "rows": v["rows"], "on": on}] if v["rows"] else []


async def find(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, key: str) -> tuple[dict, dict, str | None]:
    """(is, islem, onay cumlesi). Islem o an gecerli degilse 409: ekrandaki kart eskimis olabilir."""
    j = await _job(conn, owner_id, intent_id)
    c = next((x for x in allowed(j) if x["key"] == key), None)
    if c is None:
        raise FlowError("Bu işlem işin şu anki durumunda yapılamıyor.", 409)
    facts, _ = await _facts(conn, owner_id, j)
    return j, c, _fill(c["ask"], j, facts) if c.get("ask") else None


async def run(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, key: str) -> tuple[str, list[dict]]:
    """Islemi yapar. Donus: (yapilanin cumlesi, isin yeni karti; is kapandiysa bos). Onay daha once alinmistir."""
    j, c, _ = await find(conn, owner_id, intent_id, key)
    if c.get("open") or c.get("goods") or c.get("role"):
        raise FlowError("Bu adım işin kendi ekranında yapılır.", 409)
    facts, _ = await _facts(conn, owner_id, j)
    said = _fill(c["done"], j, facts)
    await RUN[c["run"]](conn, owner_id, intent_id)
    try:
        return said, await card(conn, owner_id, intent_id, done=said)
    except FlowError as e:
        if e.status != 404:
            raise
        return said, []
