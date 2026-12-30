"""Satistaki urunler (Sozlesmeler 1.10): niyeti almak olan kisiye once hemen alabilecegi urunler gosterilir.

Niyeti ve hangi turlerin uydugunu model soyler ("iç çamaşırı" -> "İç giyim ve pijama", "sevgilime hediye" -> birkac tur);
yalniz `types` listesinden secebilir. Urunu cekirdek bulur: tur, urun adinda gecen sozcuk, kisinin yazdigi tutar siniri ve
stok. Istenen ad hicbir urunde gecmiyorsa rafin baska urunleri onun yerine kendiliginden konmaz: hangisinin istenen sey,
hangisinin onun muadili (ayni isi goren baska urun) oldugunu model nedeniyle soyler (_same). Muadil hicbir zaman aranan urun
gibi gosterilmez; ayri baslikta durur. Ayni ihtiyaci gideren bir hizmet varsa o da onerilir (services). Tur ya da urun adi burada yazmaz: satisa yeni bir tur girince liste kendiliginden degisir.
Uyan urun yoksa None doner ve cumle eskisi gibi is olur.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from itertools import chain, zip_longest
from uuid import UUID

import psycopg
from psycopg import AsyncConnection

from app import catalog
from app.agent import find, prompts, sellers
from app.agent.wants import MAX_PICKS, Pick, Want, Word, parse, tokens
from app.llm.client import call_json
from app.llm.redact import has_sensitive, redact

log = logging.getLogger("n3.shelf")

_AMOUNT = re.compile(r"\d|₺|\b(?:tl|lira|ucuz|indirim)\b", re.IGNORECASE)      # nedende tutar ve fiyat iddiasi olmaz
MAX_TRAITS = 3
MAX_TYPES = 150         # modele giden en cok tur (cok urunluden aza)
REFRESH_S = 600
ASK = 40                # istenen ad hicbir urunde gecmiyorsa modele okutulan urun adi
_SEEN = 200             # tur basina bakilan en yeni kayit: sayi degil, "var mi" ve sira icin


@dataclass(frozen=True)
class Stock:
    """Satista en az bir stoklu urunu olan turler (cok urunluden aza) ve her birinden bir kayit."""
    types: tuple[str, ...] = ()
    sample: tuple[UUID, ...] = ()
    at: float = field(default=0.0, compare=False)


_stock: Stock | None = None
_fresh: asyncio.Task | None = None


def forget() -> None:
    global _stock
    _stock = None


async def _read(conn: AsyncConnection) -> Stock:
    """Her turun en yeni kayitlarina bakilir; kayitlarin tamami okunmaz (adaylari bulan islev: 106, 123)."""
    keys = list(catalog.current().types)
    cur = await conn.execute(
        """SELECT k.key, x.n, x.id FROM unnest(%(keys)s::text[], %(marks)s::text[]) k(key, mark),
             LATERAL (SELECT count(*) AS n, (array_agg(n.id))[1] AS id
                        FROM core.listing_find(k.mark::tsquery, 'supply', NULL, NULL, NULL, NULL, 'new', %(seen)s) f(id) JOIN core.nodes n ON n.id = f.id
                       WHERE jsonb_typeof(n.attributes #> '{order,items}') = 'array' AND n.attributes #>> '{order,items,0,stock}' IS DISTINCT FROM '0'
                         AND n.attributes #> '{order,items,0}' IS NOT NULL) x
            WHERE x.n > 0 ORDER BY x.n DESC, k.key""",
        {"keys": keys, "marks": [find._type_mark(k) for k in keys], "seen": _SEEN})
    rows = await cur.fetchall()
    return Stock(tuple(r["key"] for r in rows), tuple(r["id"] for r in rows), time.monotonic())


async def warm() -> None:
    """Sunucu acilirken bir kez: ilk sohbet listeyi beklemez."""
    if _stock is None:
        await _renew()


async def _renew() -> None:
    from app.db.pool import anon_tx

    global _stock
    try:
        async with anon_tx() as conn:
            _stock = await _read(conn)
    except Exception as e:      # noqa: BLE001 -- eski liste gecerli kalir, sonraki istek yeniden dener
        log.warning("satistaki turler yenilenemedi: %s", type(e).__name__)


async def stock(conn: AsyncConnection) -> Stock:
    """Satistaki turler. Suresi dolan liste kullanilmaya devam eder, yenisi arkada okunur: kimse bunu beklemez."""
    global _stock, _fresh
    if _stock is None:
        try:
            async with conn.transaction():
                _stock = await _read(conn)
        except psycopg.Error as e:                                # 123 kurulmamis: raf yok, sohbet bugunku yoldan
            log.warning("satistaki turler okunamadi: %s", type(e).__name__)
            _stock = Stock(at=time.monotonic())
    elif time.monotonic() - _stock.at > REFRESH_S and (_fresh is None or _fresh.done()):
        _fresh = asyncio.create_task(_renew())
    return _stock


async def for_model(conn: AsyncConnection) -> list[str]:
    return [t.label for k in (await stock(conn)).types[:MAX_TYPES] if (t := catalog.get(k))]


def sold_by(kind: str | None) -> bool:
    """Bu islem satistaki turlerden birinin yolu mu (stock bir kez okunduktan sonra)."""
    return any(kind in t.routes for k in (_stock.types if _stock else ()) if (t := catalog.get(k)))


async def under(conn: AsyncConnection, key: str) -> list[Pick]:
    """Dokunarak secilen turun satistaki raflari: once kendisi, sonra altindaki turler (cok urunluden aza)."""
    keys = sorted((k for k in (await stock(conn)).types if key in catalog.path(k)), key=lambda k: k != key)
    return [Pick(tur=catalog.get(k).label) for k in keys[:MAX_PICKS]]


def _want(key: str, p: Pick, text: str, money: tuple) -> Want:
    """Turun kendisi + urun adinda gecen adlardan biri + ozellikler + kisinin yazdigi tutar siniri."""
    label = " ".join(tokens(catalog.get(key).label))
    words = [Word("t0", (label,), types=frozenset({key}))]
    names = tuple(dict.fromkeys(" ".join(tokens(x)) for x in p.ad if any(w.isalnum() for w in tokens(x))))
    words += [Word("n0", names, named=True)] if names else []
    bounds = list(money)
    for i, x in enumerate(p.ozellik[:MAX_TRAITS]):
        said = parse(x)
        words += [replace(w, key=f"o{i}{w.key}") for w in said.words if not w.types]
        bounds += [replace(b, key=f"o{i}{b.key}") for b in said.bounds if b.unit != "money"]
    return Want(text=text, words=tuple(words), bounds=tuple(bounds), sort=parse(text).sort)


@dataclass
class _Row:
    m: find.Matcher
    rows: dict[str, dict]
    good: list[find.Fit]
    near: list[find.Fit]
    order: str
    more: bool
    missed: list[str]
    named: bool = True      # istenen ad satista var
    asked: tuple[str, ...] = ()      # yoksa istenen ad ve es anlamlilari


async def _rows(conn: AsyncConnection, key: str, want: Want) -> list[dict]:
    return [r for r in await find._pool(conn, want) if find._in_stock(r) and key in catalog.path((r["attributes"] or {}).get("type"))]


async def _one(conn: AsyncConnection, owner_id: UUID, key: str, p: Pick, text: str, money: tuple, most: int = find.POOL) -> _Row | None:
    """most: tek tek karsilastirilan en cok kayit; birkac rafli istekte pay edilir (veritabani tutara ve siraya gore secer)."""
    want = _want(key, p, text, money)
    rows = await _rows(conn, key, want)
    if not rows and (bare := tuple(w for w in want.words if w.types or w.named)) != want.words:
        rows = await _rows(conn, key, replace(want, words=bare))      # ozelligi yazan yok: olmayan ozellik asagida ayrilir
    many, rows = len(rows) >= min(most, find.pool_size(want)), rows[:most]
    m = await asyncio.to_thread(lambda: find.Matcher(want, [x for r in rows for x in find.records(r, owner_id)]))
    m.topic = None                                                # aranan sey turun kendisi; ozellikteki "iphone" telefon aratmaz
    names = next((w.alts for w in want.words if w.named), ())
    if names and not any(find._in(r.head, a) for r in m.recs for a in names):
        whole = any(find._calls_type(key, a) for a in names)      # turun kendi adi: "takı"
        r = await _one(conn, owner_id, key, p.model_copy(update={"ad": []}), text, money, most)
        if r is None or whole:
            return r
        # Bu ad satista yok: turun urunleri "budur" diye degil, modelin sectikleri (_same) yakin diye ve nedeniyle gosterilir
        return replace(r, good=[], near=[replace(f, why=[f"Adında “{p.ad[0].strip()}” yazmıyor", *f.why]) for f in (*r.good, *r.near)], named=False,
                       asked=tuple(p.ad))
    if not m.recs:
        return None
    # Kayitlarin alaninda ya da adinda olmayan ozellik ("sıcak içecek") kimseyi elemez; listenin altinda soylenir (missed)
    loose = {w.key for w in m.want.words if not w.types and not w.named and not m.labels[w.key] and w.key not in m.heads}
    loose |= {w.key for w in m.unknown}
    missed = [x.strip() for i, x in enumerate(p.ozellik) if any(k.startswith(f"o{i}") for k in loose)]
    m.want = m.want.without(loose)
    fits, order = await asyncio.to_thread(lambda: find._sorted(m.fits(), m.want))
    return _Row(m, {str(r["id"]): r for r in rows}, [f for f in fits if not f.why], [f for f in fits if f.why], order, many, missed)


async def _elsewhere(conn: AsyncConnection, owner_id: UUID, picks: list[Pick], text: str, money: tuple) -> _Row | None:
    """Istenen ad modelin sectigi raflarda yok: satistaki urunun turu baska yazilmis olabilir (tedarikcinin kategorisi). Adi butun
    raflarda aranir; "pantolon askısı" pantolon degildir, hangisinin istenen sey oldugunu yine model soyler (_same)."""
    names = tuple(dict.fromkeys(" ".join(tokens(x)) for p in picks for x in p.ad if any(w.isalnum() for w in tokens(x))))
    if not names:
        return None
    want = Want(text=text, words=(Word("n0", names, named=True),), bounds=money, sort=parse(text).sort)
    async with conn.transaction():
        rows = [r for r in await find._pool(conn, want) if find._in_stock(r)]
    m = await asyncio.to_thread(lambda: find.Matcher(want, [x for r in rows for x in find.records(r, owner_id) if any(find._in(x.head, a) for a in names)]))
    m.topic = None
    if not m.recs:
        return None
    fits, order = await asyncio.to_thread(lambda: find._sorted(m.fits(), m.want))
    fits = sorted(fits, key=lambda f: bool(f.why))[:ASK]
    same, _ = await _same(conn, owner_id, text, [f.rec.name for f in fits], names)
    fits = [f for i, f in enumerate(fits) if i in same]
    return _Row(m, {str(r["id"]): r for r in rows}, [f for f in fits if not f.why], [f for f in fits if f.why], order, False, []) if fits else None


def _reason(x: object) -> str:
    """Modelin yazdigi neden: kisa, tutarsiz ve hassas bilgi tasimayan bir soz; degilse genel soz."""
    t = redact(" ".join(str(x or "").split())).strip(" .")
    return t[:70] if len(t) > 3 and len(t) <= 70 and not has_sensitive(t) and not _AMOUNT.search(t) else "aynı ihtiyacı karşılar"


async def _same(conn: AsyncConnection, owner_id: UUID, text: str, names: list[str],
                asked: tuple[str, ...] = ()) -> tuple[set[int], dict[int, str]]:
    """Istenen ad kayitlarin hicbirinde gecmiyor: hangisi yine de istenen sey ("iç çamaşırı" -> "dantelli sütyen takımı")?
    Degilse hangisi muadili ("tül perde" -> "stor perde") ve neden? Karari model verir, yalniz listedekilerden (sira no)
    secebilir. Cevap yoksa hicbiri gosterilmez: tişört arayana ic giyim cikmaz."""
    data, _ = await call_json(
        conn, owner_id=owner_id, intent_id=None, purpose="shelf", prompt_version=prompts.SHELF_VERSION, system=prompts.SHELF_SYSTEM,
        user=json.dumps({"cumle": redact(text)[:300], "aranan": list(dict.fromkeys(asked))[:12],
                         "urunler": [{"no": i + 1, "ad": redact(x)[:120]} for i, x in enumerate(names[:ASK])]}, ensure_ascii=False), think=False)      # kisi bekler
    got, alt = (data or {}).get("ayni"), (data or {}).get("muadil")
    ok = lambda n: type(n) is int and 0 < n <= len(names[:ASK])      # noqa: E731
    same = {n - 1 for n in got if ok(n)} if isinstance(got, list) else set()
    return same, {x["no"] - 1: _reason(x.get("neden")) for x in (alt if isinstance(alt, list) else [])
                  if isinstance(x, dict) and ok(x.get("no")) and x["no"] - 1 not in same}


async def only_same(conn: AsyncConnection, owner_id: UUID, text: str, b: dict) -> dict | None:
    """Kuralla bulunan liste (find.look) cumlenin bir sozcugunu hicbir kayitta bulamadiysa: "bıçak seti" yazana "seti" gecen
    yapboz konmaz. Yalniz modelin sectikleri kalir, muadiller ayri durur; hicbiri degilse None."""
    if not b.get("missed"):
        return b
    rows = [*b["items"], *b["near"]]
    same, alt = await _same(conn, owner_id, text, [" · ".join(x for x in (r["title"], r.get("sub"), r.get("page")) if x) for r in rows])
    if len(same) == min(len(rows), ASK):
        return b
    good, near = ([r for i, r in enumerate(rows) if i in same and (i < len(b["items"])) == side] for side in (True, False))
    alts = [] if good or near else [{**r, "why": [alt[i], *(r.get("why") or [])][:4]} for i, r in enumerate(rows) if i in alt][:find.MAX_NEAR]
    return {**{k: v for k, v in b.items() if k != "more"}, "items": good, "near": near, "total": len(good),
            **({"alts": alts} if alts else {})} if good or near or alts else None


def _mixed(lists: list[list]) -> list:
    """Her turden sirayla birer tane."""
    return [x for x in chain.from_iterable(zip_longest(*lists)) if x is not None]


async def show(conn: AsyncConnection, owner_id: UUID, picks: list[Pick], text: str, after: str | None = None) -> dict | None:
    """Sohbete konacak liste blogu (screens.blocks.Results) ya da None. after: ekrandaki liste; tutar siniri ondan surer.
    Muadil raflara yalniz aranan bulunamayinca bakilir ve urunleri hep modelden gecer."""
    first = [p for p in picks if not p.muadil]
    b = await _show(conn, owner_id, first, text, after) if first else None
    if b is not None and (b["items"] or b["near"]) or len(first) == len(picks):
        return b
    return await _show(conn, owner_id, [p for p in picks if p.muadil], text, after,
                       tuple(dict.fromkeys(x for p in first for x in p.ad)) or (text,)) or b


async def _show(conn: AsyncConnection, owner_id: UUID, picks: list[Pick], text: str, after: str | None,
                instead: tuple[str, ...] = ()) -> dict | None:
    """instead: bu raflar aranan seyin (adlari) yerine bakiliyor; icindeki hicbir urun "aranan bu" diye gosterilmez."""
    open_ = {find.fold(t.label): k for k in (await stock(conn)).types if (t := catalog.get(k))}
    money = tuple(b for b in parse(f"{after}; {text}" if after else text).bounds if b.unit == "money")
    got: dict[str, _Row] = {}
    async with conn.transaction():
        for p in picks[:MAX_PICKS]:
            key = open_.get(find.fold(p.tur))
            if key and key not in got and (r := await _one(conn, owner_id, key, p, text, money, find.POOL // len(picks[:MAX_PICKS]))) is not None:
                got[key] = r
        if instead:
            got = {k: replace(r, good=[], near=[*r.good, *r.near], named=False, asked=instead) for k, r in got.items()}
        if any(r.good for r in got.values()):
            got = {k: r for k, r in got.items() if r.named}
    alts: dict[str, str] = {}
    if other := [r for r in got.values() if not r.named]:         # baglanti model beklerken havuza doner: islemin disinda sorulur
        found = _mixed([r.near for r in other])
        ayni, alt = await _same(conn, owner_id, text, [f.rec.name for f in found], tuple(x for r in other for x in r.asked))
        same = {found[i].rec.id for i in ayni}
        if not same and not any(r.near or r.good for r in got.values() if r.named):
            alts = {found[i].rec.id: why for i, why in alt.items()}
        for r in other:
            r.near = [f for f in r.near if f.rec.id in (same or alts)]
        got = {k: r for k, r in got.items() if r.good or r.near}
    if not instead and (alts or not got) and (r := await _elsewhere(conn, owner_id, picks, text, money)) is not None:
        got, alts = {"": r}, {}
    async with conn.transaction():
        rows = list(got.values())
        if not (any(r.good for r in rows) or any(r.near for r in rows)):
            return None
        way = find._way(rows[0].m.want)[0]
        items = []
        for side, most in (("good", find.MAX_ITEMS), ("near", find.MAX_NEAR)):
            lists = [getattr(r, side) for r in rows if getattr(r, side)]
            fits = _mixed(lists) if way == "new" else find._sorted(list(chain.from_iterable(lists)), rows[0].m.want)[0]
            fits = list({f.rec.id: f for f in fits}.values())
            fits.sort(key=lambda f: f.rec.own)
            shown = [find._item(f) for f in fits[:most]]
            for r in rows:
                await find._buyable(conn, r.m, r.rows, [x for x in shown if x["listing_id"] in r.rows])
            items.append((shown, len(fits)))
    (good, total), (near, _) = items
    subs = [{**x, "why": [alts[x["listing_id"]], *[w for w in x.get("why") or [] if not w.startswith("Adında “")]][:4]} for x in near] if alts else []
    near = [] if alts else near
    kinds = [k for k, r in got.items() if r.good]
    return {"type": "results", "id": "find", "q": text[:600], "drop": [], "chips": [], "items": good, "near": near, "total": total,
            **({"alts": subs} if subs else {}), **({"more": True} if any(r.more for r in rows) else {}), "side": "supply", "start": text[:300],
            "order": "türlere göre karışık" if len(kinds) > 1 and way == "new" else rows[0].order,
            **({"missed": [x[:40] for x in dict.fromkeys(chain.from_iterable(r.missed for r in rows))][:3]} if all(r.missed for r in rows) else {})}


def reply(b: dict) -> str:
    n = b["total"]
    if n:
        many = "en az " if b.get("more") else ""
        return f"Satışta buna uyan {many}{n} ürün var; {b['order']} sıraladım." if n > 1 else "Satışta buna uyan 1 ürün var."
    if b["near"]:
        return "Satışta buna tam uyan ürün yok. En yakınlarını, neyi tutmadığını yazarak sıraladım."
    if b.get("alts"):
        return "Aradığın ürün şu an satışta yok. Onun yerine kullanılabilecek muadilleri, nedenini yazarak sıraladım."
    return "Aradığın ürün şu an satışta yok. Aynı işi görebilecek bir hizmet var; istersen ona bak, istersen aradığını iş olarak başlat."


def services(names: list[str], text: str) -> list[dict]:
    """Modelin "bu hizmet de ayni ihtiyaci giderir" dedikleri, yalniz katalogda olan hizmet turleri; cumleyi katalog kurar."""
    from app import directory
    from app.places.trades import trade_for

    out: dict[str, dict] = {}
    for x in names:
        t = trade_for(x)
        say = directory.sentences(t) if t else {}
        if (s := next((say[k] for k in catalog.SERVICE_ROUTES if k in say), None)) and t.key not in out:
            out[t.key] = {"label": t.label, "say": s[:1].replace("i", "İ").upper() + s[1:]}
    return list(out.values())[:3]


def only_services(names: list[str], text: str) -> dict | None:
    """Satista ne urunu ne muadili var, ama ihtiyaci gideren bir hizmet var: liste yerine o onerilir."""
    xs = services(names, text)
    return {"type": "results", "id": "find", "q": text[:600], "drop": [], "chips": [], "items": [], "near": [], "total": 0, "side": "supply",
            "start": text[:300], "order": "sana uygun olana göre", "services": xs} if xs else None


async def facts(conn: AsyncConnection) -> tuple[dict, list[str]]:
    """"Ne satıyorsunuz, nasıl öderim, kargo kaç günde": kayitlardan okunan satis bilgisi ve satistaki turlerin adlari."""
    s = await stock(conn)
    labels = [t.label for k in s.types if (t := catalog.get(k))]
    if not labels:
        return {"satista_urun": "şu an yok"}, []
    cur = await conn.execute("SELECT id, attributes -> 'order' AS o FROM core.nodes WHERE id = ANY(%s)", (list(s.sample),))
    who: dict[str, None] = {}
    why, days, fees, bound = None, set(), set(), False
    for r in await cur.fetchall():
        o, seller = r["o"] or {}, await sellers.public(conn, r["id"])
        if seller and seller.get("title"):
            who[seller["title"]] = None
        shut = await sellers.closed(conn, seller)
        why = why or (shut and "Kartla ödeme şu an kapalı; ürünler görünür, satın alma açılınca başlar.")
        if (t := o.get("terms") or {}).get("ship_days") is not None:
            days.add(t["ship_days"])
        fees |= {d.get("fee_try") or 0 for d in o.get("delivery") or []}
        bound = bound or bool(t.get("exempt"))
    span = lambda xs, u: f"{min(xs)} {u}" if len(xs) == 1 else f"{min(xs)} - {max(xs)} {u}"   # noqa: E731
    return {"satista_urun": "var, bu siteden kartla satın alınır" if why is None else "var", "turler": labels[:MAX_TYPES],
            **({"satici": list(who)} if who else {}),
            "odeme": why or "Kartla bu sitede ödenir: ürünün kartında adet, adres ve toplam tutar görünür, sonra ödenir. Ödeme satıcıyla elden konuşulmaz.",
            **({"kargoya_verilme": f"ödemeden sonra en geç {span(days, 'gün')}"} if days else {}),
            **({"kargo_ucreti": "ücretsiz" if fees == {0} else span(fees, "TL")} if fees else {}),
            "iade": f"Teslimden sonra {sellers.RETURN_DAYS} gün içinde gerekçe göstermeden iade edilir, iade kargosunu satıcı öder."
                    + (" Cayma hakkı olmayan ürünün kartında bu yazar." if bound else "")}, labels


__all__ = ["facts", "for_model", "forget", "only_same", "only_services", "reply", "services", "show", "stock"]
