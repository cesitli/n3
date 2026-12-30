"""N3 denklemi ekranda (proje ilkesi): Kim x Rol x Ne x Islem = Sonuc.

Ana ekran, giris sayfalari, arama motoru metni ve /llms.txt ayni kaynaktan kurulur; elle yazilmis tanitim yoktur.
Satirlar sozluktendir: aktor turleri (actor_type), katalog turleri (type), islemler (actions) ve islemlerin
olumlu sonuclari (outcome). Yeni bir tur, islem ya da aktor turu eklenince ekran kendiliginden genisler.

Canli tahmin (guess): kullanici yazarken model cagrilmaz; kural tabanli ipucu (islem kokleri, tur kokleri, il/ilce)
yalniz oneridir ve kaydedilmez. Isin turunu ve islemini model onerir, cekirdek karar verir (chat_turn).
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg import AsyncConnection

from app import actions, catalog
from app.places import areas as tr_areas
from app.places.tr import IL, capital

SEED = Path(__file__).resolve().parents[1] / "db/seed"

log = logging.getLogger("n3.equation")

_TTL = 300
TR = ZoneInfo("Europe/Istanbul")
MONTHS = ("ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "eylül", "ekim", "kasım", "aralık")
_cache: dict[str, tuple[float, dict]] = {}
_NEGATIVE = ("cancelled",)


async def _actors(conn: AsyncConnection) -> list[dict]:
    """Ust aktor turleri (Kisi, Isletme, Yari kurum, Kurum, Yapay zeka vekili)."""
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, coalesce((attributes ->> 'org')::boolean, false) AS org FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'actor_type' AND status = 'active'
              AND coalesce(jsonb_array_length(attributes -> 'parents'), 0) = 0
            ORDER BY coalesce((attributes ->> 'order')::int, 99), name""")
    return [dict(r) for r in await cur.fetchall()]


SHARED_MIN = 5   # ortak role gecis: en az bu kadar farkli kiside kabul edilmis rol (turlerdeki "shared" gibi)


async def _life_roles(conn: AsyncConnection) -> list[dict]:
    """Meslek olmayan roller (096): baslangic sozlugu (role_template) gruplariyla ve kullanimdan dogan ortak roller
    (core.shared_roles). Ozel nitelikli bilgi aciga cikaran ad (saglik, inanc, siyaset, dernek) ortak listeye girmez."""
    from app.agent.split import sensitive_category

    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'group' AS grp,
                  attributes ->> 'group_label' AS grp_label
             FROM core.nodes WHERE owner_id IS NULL AND kind = 'role_template' AND status = 'active'
            ORDER BY coalesce((attributes ->> 'order')::int, 9999), name""")
    groups: dict[str, dict] = {}
    seen: set[str] = set()
    for r in await cur.fetchall():
        g = groups.setdefault(r["grp"] or "diger", {"key": "g_" + (r["grp"] or "diger"), "label": r["grp_label"] or "Diğer", "kids": []})
        g["kids"].append({"key": r["key"], "label": r["label"]})
        seen.add((r["label"] or "").casefold())
    out = list(groups.values())
    try:   # 096 calistirilmadiysa ortak roller yok; denklemin geri kalani bozulmaz (savepoint)
        async with conn.transaction():
            cur = await conn.execute("SELECT label, people FROM core.shared_roles(%s, 40)", (SHARED_MIN,))
            found = await cur.fetchall()
    except psycopg.Error:
        found = []
    shared = [{"key": "shared:" + r["label"], "label": r["label"]} for r in found
              if r["label"] and r["label"].casefold() not in seen and sensitive_category(r["label"]) is None]
    if shared:
        out.append({"key": "g_shared", "label": "Kullanıcıların rolleri", "kids": shared})
    return out


async def _roles(conn: AsyncConnection) -> list[dict]:
    """Rol satirinin secenekleri: meslek olmayan roller (_life_roles) ve resmi meslek sozlugu (027), sektor ve
    altinda meslek kollari. Kodda rol listesi yoktur; yeni bir sozluk ayni kind'larla eklenince satir genisler."""
    cur = await conn.execute(
        """SELECT kind, name AS key, attributes ->> 'label' AS label, attributes -> 'parents' AS parents
             FROM core.nodes WHERE owner_id IS NULL AND kind IN ('sector', 'occupation') AND status = 'active'
                              AND visibility = 'public'
            ORDER BY attributes ->> 'code', name""")
    rows_ = await cur.fetchall()
    tops = [{"key": r["key"], "label": r["label"], "kids": []} for r in rows_ if r["kind"] == "sector"]
    by = {t["key"]: t for t in tops}
    for r in rows_:
        if r["kind"] == "occupation":
            for p in r["parents"] or []:
                if p in by:
                    by[p]["kids"].append({"key": r["key"], "label": r["label"]})
    return await _life_roles(conn) + [t for t in tops if t["kids"]]


async def _outcomes(conn: AsyncConnection) -> dict[str, dict]:
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'state' AS state,
                  coalesce((attributes ->> 'on_platform')::boolean, false) AS on_platform
             FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND status = 'active'""")
    return {r["key"]: dict(r) for r in await cur.fetchall()}


def _result(a: actions.Action, outs: dict[str, dict]) -> str | None:
    """Islemin sonucu: kendi adi ("Satıldı", "Kiralandı"; islemin kaydindaki result). Adi yoksa ilk olumlu, platformda
    gerceklesen sonuc turunun adi. Sayfa kurulumu sonuc turuyle degil yayinla biter: adi dogrudan kayittan."""
    if a.flow in ("page_setup", "catalog"):
        return a.result
    for k in a.outcomes or ():
        o = outs.get(k)
        if o and o["state"] not in _NEGATIVE and o["on_platform"]:
            return a.result or o["label"]
    return None


def _results(a: actions.Action, outs: dict[str, dict]) -> list[str]:
    """Islemin platformda gerceklesen butun olumlu sonuclari (bos ekranda Sonuc satiri)."""
    if a.result:      # platformdaki her basarili kapanis islemin kendi adini tasir (109)
        return [a.result] if _result(a, outs) else []
    return [o["label"] for k in a.outcomes or () if (o := outs.get(k)) and o["state"] not in _NEGATIVE and o["on_platform"]]


def journeys(outs: dict[str, dict] | None = None) -> list[dict]:
    """Sohbetten baslayan islemler ve sonuclari (sozluk sirasiyla). Dugme adi yolun tanimindan (journey.start_label)."""
    js = catalog.current().journeys
    out = []
    for a in actions.current().ordered():
        if "chat" not in a.entry or not a.flow:
            continue
        j = js.get(a.key)
        out.append({"key": a.key, "label": a.label, "start": j.start_label if j and j.start else None,
                    "tpl": j.start if j and j.start else None,
                    "result": _result(a, outs or {}), "results": _results(a, outs or {}), "counterpart": a.counterpart})
    return out


def type_tree() -> list[dict]:
    """Ust turler ve alt turleri (giris sayfasi olanlar)."""
    from app import directory

    page = {t.key: t for t in directory.listed_types()}
    tops = [t for t in page.values() if not t.parents]
    return [{"key": t.key, "label": capital(t.label),
             "kids": [{"key": k.key, "label": capital(k.label)} for k in page.values() if t.key in k.parents]} for t in tops]


def type_list(tree: list[dict]) -> list[dict]:
    """Agacin duz listesi: iki ust ture bagli tur (giyim: tekstil ve urun) yalniz ilk ustunun altinda yazilir. Denklemde
    dokunarak secerken iki yoldan da bulunur (type_tree)."""
    seen: set[str] = set()
    out = []
    for top in tree:
        kids = [k for k in top["kids"] if k["key"] not in seen]
        seen |= {k["key"] for k in kids}
        if kids or not top["kids"]:
            out.append({**top, "kids": kids})
    return out


async def rows(conn: AsyncConnection | None, *, cache: bool = True) -> dict:
    """Denklemin satirlari (5 dk onbellek). Veritabani yoksa aktor ve sonuc satirlari bos kalir (onbellege girmez)."""
    hit = _cache.get("rows")
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    actors_, outs, roles_ = [], {}, []
    if conn is not None:
        actors_, outs, roles_ = await _actors(conn), await _outcomes(conn), await _roles(conn)
    from app import directory
    d = {"actors": actors_, "journeys": journeys(outs), "types": type_tree(), "roles": roles_,
         # ise tur baglanmayan islemler (sozlukteki typed): her turle birlikte secilebilir
         "free": [a.key for a in actions.current().ordered() if "chat" in a.entry and a.flow and not a.typed],
         # giris sayfasi olan butun turler (alt turun alti dahil): sayfadan gelen tur denklemde bulunur
         "all_types": [{"key": t.key, "label": capital(t.label), "journeys": list(directory.sentences(t))}
                       for t in directory.listed_types()]}
    if cache and conn is not None:
        _cache["rows"] = (time.monotonic(), d)
    return d


async def screen(conn: AsyncConnection) -> dict:
    """Denklem ekrani: satirlar + satistaki turler. Urunu olan tur kendi ust turunun altinda da gorunur; goods: hemen
    alinabilen turler (cok urunluden aza), shelf: o turlerde urunleri getiren islemler. Tur ve islem adi burada yazmaz."""
    from app.agent import shelf
    from app.agent.intents import _buys

    d = await rows(conn)
    goods = [t for k in (await shelf.stock(conn)).types if (t := catalog.get(k))]
    buying = [j["key"] for j in d["journeys"] if _buys(j["key"])]
    if not goods or not buying:
        return d
    face = lambda t: {"key": t.key, "label": capital(t.label)}      # noqa: E731
    types, known = [], {t["key"] for t in d["all_types"]}
    for top in d["types"]:
        have = {k["key"] for k in top["kids"]}
        types.append({**top, "kids": [*top["kids"], *(face(t) for t in goods if t.key not in have and t.key != top["key"] and top["key"] in catalog.path(t.key))]})
    on_sale = {k for t in goods for k in catalog.path(t.key)}
    ways = lambda t: [j["key"] for j in d["journeys"] if j["key"] in t.routes]      # noqa: E731
    # Kendi alim cumlesi olmayan ust tur ("Saat ve aksesuar"): altinda urun varsa almak da secilebilir
    return {**d, "types": types, "goods": [face(t) for t in goods], "shelf": buying, "on_sale": sorted(on_sale),
            "all_types": [*({**x, "journeys": list(dict.fromkeys([*x["journeys"], *buying]))} if x["key"] in on_sale and x["journeys"] else x
                            for x in d["all_types"]),
                          *({**face(t), "journeys": ways(t)} for t in goods if t.key not in known)]}


# --- Canli satirlar: her kisiye ve role gore, gercek kullanimdan -----------------------------------------------------
USE_TTL = 3600          # baskalarinin kullanimi (135) en gec bu kadar surede tazelenir
IDEA_TTL = 86400        # rolun modelden gelen onerisi
OWN_READ, PAIRS = 200, 24
_use: tuple[float, list[dict]] | None = None
_use_task: asyncio.Task | None = None
_ideas: dict[tuple, tuple[float, list[tuple[str, str]]]] = {}


def forget() -> None:
    """Testler ve sozluk degisikligi icin."""
    global _use
    _use = None
    _ideas.clear()
    _cache.clear()


def _fits(d: dict, t: str | None, j: str | None) -> bool:
    """Tur ve islem sozlukte var ve birlikte yurur mu (cekirdegin denetimi; model ya da eski kayit ne derse desin)."""
    if t is None or j is None:
        return False
    ways = {x["key"]: x["journeys"] for x in d["all_types"]}
    return t in ways and (j in ways[t] or j in d["free"])


async def _read_use(conn: AsyncConnection) -> list[dict]:
    try:
        async with conn.transaction():
            return await (await conn.execute("SELECT role, type, action, people FROM core.equation_use()")).fetchall()
    except psycopg.Error:                   # 135 calistirilmadi: yalniz kisinin kendi isleri ve model
        return []


async def _renew_use() -> None:
    from app.db.pool import anon_tx

    global _use
    try:
        async with anon_tx() as conn:
            _use = (time.monotonic(), await _read_use(conn))
    except Exception as e:      # noqa: BLE001 -- eski sayilar gecerli kalir
        log.warning("denklem kullanimi okunamadi: %s", type(e).__name__)


def _people() -> list[dict]:
    """Baskalarinin hangi rolde ne yaptigi. Kimse sayimi beklemez: suresi dolan liste kullanilir, yenisi arkada okunur."""
    global _use_task
    if (_use is None or time.monotonic() - _use[0] > USE_TTL) and (_use_task is None or _use_task.done()):
        _use_task = asyncio.create_task(_renew_use())
    return _use[1] if _use else []


async def _own(conn: AsyncConnection, owner_id: UUID, role: str | None) -> list[tuple[str | None, str | None]]:
    """Kisinin bu roldeki son isleri (tur, islem), yeniden eskiye."""
    cur = await conn.execute(
        """SELECT coalesce(i.constraints ->> 'type', i.constraints #>> '{booking,business_type}', i.constraints #>> '{booking_draft,business_type}') AS t,
                  coalesce(i.constraints ->> 'route', i.kind) AS j
             FROM core.intents i LEFT JOIN core.edges e ON e.id = i.role_edge_id LEFT JOIN core.nodes r ON r.id = e.target_id
            WHERE i.owner_id = %s AND (%s::text IS NULL OR coalesce(r.name, 'personal') = %s)
              AND NOT coalesce((i.constraints ->> 'erased')::boolean, false)
            ORDER BY i.created_at DESC LIMIT %s""", (owner_id, role, role, OWN_READ))
    return [(r["t"], r["j"]) for r in await cur.fetchall()]


def _idea_key(me: dict) -> tuple:
    acts = actions.current()
    return (me["label"].casefold(), (me.get("occupation") or {}).get("key"), datetime.now(TR).month, id(acts), catalog.stamp()[1])


async def _ask(conn: AsyncConnection, owner_id: UUID, me: dict, d: dict) -> list[tuple[str, str]]:
    """Bu roldeki birinin en cok yapacagi isler: model yalniz sozlukteki tur ve islemlerden secer; cikan ciftler
    cekirdekte denetlenir (_fits). Kisinin isleri modele gitmez, cevap ayni roldeki herkes icin saklanir."""
    from app.agent import prompts
    from app.llm.client import call_json

    types = {t["label"]: t["key"] for t in d["all_types"]}
    acts = {j["label"]: j["key"] for j in d["journeys"] if j["label"]}
    data, err = await call_json(
        conn, owner_id=owner_id, intent_id=None, purpose="equation", prompt_version=prompts.EQUATION_VERSION, system=prompts.EQUATION_SYSTEM,
        user=json.dumps({"rol": me["label"], "meslek": (me.get("occupation") or {}).get("label"), "ay": MONTHS[datetime.now(TR).month - 1],
                         "turler": [{"ad": t["label"], "islemler": [x for x, k in acts.items() if k in t["journeys"]]} for t in d["all_types"]],
                         "her_turde": [x for x, k in acts.items() if k in d["free"]]}, ensure_ascii=False), think=False)
    if err:
        return []
    got = (data or {}).get("isler")
    pairs = [(types.get(str(x.get("tur"))), acts.get(str(x.get("islem")))) for x in (got if isinstance(got, list) else []) if isinstance(x, dict)]
    out = list(dict.fromkeys(p for p in pairs if _fits(d, *p)))[:PAIRS]
    if len(_ideas) > 2000:
        _ideas.clear()
    _ideas[_idea_key(me)] = (time.monotonic(), out)
    return out


async def live(conn: AsyncConnection, owner_id: UUID, role: str | None, *, name: str | None = None, ask: bool = False) -> dict:
    """Secili rolde one cikan (tur, islem) ciftleri; once kisinin kendi isleri, sonra ayni roldeki baskalarinin yaptiklari,
    sonra modelin onerisi. Satirlarin sirasi bundan cikar; hicbiri secim yerine gecmez. role None: butun roller.
    name: Rol satirindan secilen, henuz kisinin olmayan sozluk rolu; sozlukte yoksa yok sayilir. more: bu rol icin modele henuz sorulmadi (ekran beklemez, ikinci istek ask ile gelir)."""
    from app.agent.roles import PERSONAL, PERSONAL_LABEL, slugify, user_roles

    d = await screen(conn)
    known = name is not None and any(k["label"] == name for sec in d["roles"] for k in sec["kids"])
    if known:
        role = slugify(name)
    out: dict[tuple, str] = {}
    own = await _own(conn, owner_id, role)
    # bir kez kurulan sayfa yeniden onerilmez; satirda "Hepsi" altinda durur
    once = {j for _, j in own if (a := actions.get(j)) is not None and a.flow == "page_setup"}
    for p in own:
        if _fits(d, *p):
            out.setdefault(p, "own")
    for r in _people():
        p = (r["type"], r["action"])
        if (role is None or r["role"] == role) and _fits(d, *p):
            out.setdefault(p, "people")
    key = role or PERSONAL
    me = {"label": name} if known else {"label": PERSONAL_LABEL} if key == PERSONAL else next((r for r in await user_roles(conn, owner_id) if r["name"] == key), None)
    more = False
    if me is not None and not me.get("sensitive"):
        hit = _ideas.get(_idea_key(me))
        if hit is None or time.monotonic() - hit[0] > IDEA_TTL:
            more = not ask
            hit = (0, await _ask(conn, owner_id, me, d)) if ask else hit
        for p in hit[1] if hit else ():
            out.setdefault(p, "model")
    return {"pairs": [{"type": t, "journey": j, "by": by} for (t, j), by in out.items() if j not in once][:PAIRS * 2], **({"more": True} if more else {})}


def guess(text: str) -> dict:
    """Yazilan cumleden canli ipucu (model yok, kayit yok): islem, tur, il/ilce. Tur bulunup islem bulunamazsa
    turun gecerli islemleri secenek olarak doner."""
    from app import directory
    from app.places.search import resolve_place
    from app.places.trades import trade_for

    t = (text or "").strip()[:300]
    if len(t) < 3:
        return {}
    own = directory.said(t)
    g = actions.guess(t)
    j = own[0] if own else g[0] if g else None
    tr = own[1] if own else trade_for(t, j)
    out: dict = {}
    if j and (a := actions.get(j)) is not None and "chat" in a.entry:
        out["journey"] = {"key": j, "label": a.label}
    if tr is not None and catalog.search_policy(tr.key) != "never":
        out["type"] = {"key": tr.key, "label": capital(tr.label)}
        out["journeys"] = [x["key"] for x in journeys() if x["key"] in tr.routes]
    known = [{"city": c, "district": d, "n": 1} for c in tr_areas.cities() for d in tr_areas.districts(c)]
    if known and (p := resolve_place(t, known)):
        out["place"] = {"city": p["city"], **({"district": p["district"]} if p.get("district") else {})}
    return out


def examples(limit: int = 4, rng: random.Random | None = None) -> list[str]:
    """Ana ekran ornekleri, her acilista karisik: islemlerin kendi ornek cumleleri ve turlerin cumleleri
    (directory.sentences: turun kendi cumlesi ya da hizmet isleminin kalibi). Once farkli islemlerden birer tane."""
    from app import directory

    r = rng or random.Random()
    by: dict[str, list[str]] = {}
    for a in actions.current().ordered():
        if a.route:
            by.setdefault(a.key, []).extend(a.examples)
    for k, text in directory.example_sentences():
        by.setdefault(k, []).append(text[:1].replace("i", "İ").upper() + text[1:])
    keys = [k for k, v in by.items() if v]
    r.shuffle(keys)
    out = [r.choice(by[k]) for k in keys[:limit]]
    rest = [x for k in keys for x in by[k] if x not in out]
    r.shuffle(rest)
    return (out + rest)[:limit]


@lru_cache(maxsize=1)
def _needs() -> tuple[tuple[str, ...], ...]:
    raw = json.loads((SEED / "needs.json").read_text(encoding="utf-8"))
    return tuple(tuple(a["needs"]) for a in raw["areas"])


def needs(rng: random.Random | None = None) -> list[str]:
    """Ana ekrandaki ihtiyac cumleleri (db/seed/needs.json), her acilista karisik; sirayla farkli hayat alanlarindan gelir."""
    r = rng or random.Random()
    piles = [r.sample(a, len(a)) for a in _needs()]
    r.shuffle(piles)
    return [p[n] for n in range(max(map(len, piles))) for p in piles if n < len(p)]


def title() -> str:
    """Ana sayfa basligi. Islem adi saymaz; sozluge islem eklenince eksik ya da eski kalmaz."""
    from app import seo

    return seo.SITE_TITLE


def description() -> str:
    """Ana sayfa aciklamasi: sitenin tek tanimi (seo.SITE_SUMMARY). Aktorler ve islemler sayfanin icindedir (render)."""
    from app import seo

    return seo.SITE_SUMMARY


def render(d: dict) -> str:
    """Denklemin duz HTML hali (ana sayfa; arama motorlari ve yardimci teknolojiler icin). Turler illere,
    iller giris sayfalarina baglanir: tarayici ana sayfadan butun agaci bulur."""
    from html import escape as e

    from app import directory

    def chips(items):
        return "<ul class=\"eq-chips\">" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"

    # Kullanicinin da gordugu, kapali bir bolum (gizli metin degil): butun turler, islemler ve iller
    out = ["<details class=\"eq-ssr\"><summary>Bütün türler, işlemler ve iller</summary>"]
    if d["actors"]:
        out.append("<h2>Kim</h2>" + chips(e(x["label"]) for x in d["actors"]))
    out.append("<h2>Ne</h2>")
    for top in type_list(d["types"]):
        # tur adi turun ulke sayfasina baglanir (/turkiye/elektrik): il belirtmeyen arama icin
        out.append(f"<h3>{e(top['label'])}</h3>" + chips(
            f"<a href=\"{e(directory.country_path(k['key']))}\">{e(k['label'])}</a>" for k in top["kids"] or [top]))
    out.append("<h2>İşlem = Sonuç</h2>" + chips(
        e(x["label"]) + (f" = {e(x['result'])}" if x["result"] else "") for x in d["journeys"]))
    out.append("<h2>Nerede</h2>" + chips(
        f"<a href=\"/{directory.part(c)}\">{e(c)}</a>" for c in sorted(IL.values(), key=lambda c: c.replace("İ", "I"))))
    out.append("</details>")
    return "".join(out)
