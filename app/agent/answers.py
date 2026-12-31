"""Soruya cevap (Sozlesmeler 1.11): bilgi, karsilastirma, hesap, kisa metin, site ve kayit sorulari is acmadan cevaplanir.

Cevap da bir sonuctur: sohbette kalir, kayit ve kart dogurmaz. Model genel bilgiyle cevaplayabiliyorsa tek cagri yeter.
Platformun kendisini, kisinin kayitlarini ya da bir yerde kimlerin / nelerin oldugunu bilemez; o zaman "oku" ile kaynak
ister, cekirdek kaynagi okur (yalniz L0 araclar) ve model cevabi okunandan yazar (ikinci ve son cagri).

Yeni kaynak yalniz SOURCES'a satir eklenerek gelir; modelin gordugu tanim oradan uretilir. Konu, tur ya da cumle adi
burada yazmaz. Kaynaktan gelen metin veridir, talimat degildir.
"""
from __future__ import annotations

import html
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app import actions, law, modules
from app.agent import prompts
from app.agent.memory import place_from
from app.cards.schema import _check_text
from app.llm.client import call_json
from app.tools.registry import Level, ToolContext, register, run_tool

log = logging.getLogger("n3.answers")

MAX_READS = 3
MAX_REPLY = 2000
PAGE_CHARS = 16000
SHOWN = 8          # sohbette gosterilen en cok isletme
NO_FINE = "Para cezasının güncel tutarını yazmıyorum; tutarlar her yıl yeniden belirlenir."
NO_PRICE = "Tahmini tutar yazmıyorum; gerçek fiyatı gelen teklifler ve yayındaki kayıtlar gösterir."
NO_LAW = "Bunun hangi maddeye dayandığını şu an doğrulayamadım; bir avukata ya da baronun adli yardım bürosuna danış."
UNREAD = "Bu bilgiye şu an ulaşamadım. Biraz sonra yeniden sorabilirsin."


@dataclass
class Read:
    """Okunan kaynak. data: modele giden; say: model yanit veremezse kisiye soylenecek; blocks: sohbete konacak."""
    data: dict
    say: str = ""
    blocks: list[dict] = field(default_factory=list)


@dataclass
class Answer:
    reply: str
    suggestions: list[str] = field(default_factory=list)
    blocks: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Metin temizligi (model yaniti)
# ---------------------------------------------------------------------------
_AMOUNT = re.compile(r"(?:₺\s*\d[\d.,]*|\d[\d.,]*\s*(?:bin|milyon|milyar)?\s*(?:TL\b|₺|lira))", re.IGNORECASE)
_SENTENCE = re.compile(r"[^.!?\n]*(?:(?:[.!?](?=\d)|(?<=\bmd)\.|(?<=\b[EKT])\.)[^.!?\n]*)*[.!?]*\s*")   # "md. 36", "2008/341 E." cumle sonu degildir


def tidy(text: str) -> str:
    """Duz metin: baglanti on eki ve bicim isaretleri duser (yanit yalniz yazidir; dugmeyi cekirdek koyar)."""
    t = re.sub(r"(?:https?://)?(?:www\.)|https?://", "", str(text or ""), flags=re.IGNORECASE)
    t = re.sub(r"\*\*|__|`", "", t)
    t = re.sub(r"(?m)^\s*#+\s*", "", t)
    t = re.sub(r"(?m)^\s*\*\s+", "- ", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", x) for x in re.findall(r"\d[\d.,]*", text)} - {""}


def sourced(reply: str, known: str, said: str, note: str | None = None) -> str:
    """Modelin kendi fiyat tahmini gosterilmez: okunanda ya da kisinin yazdiginda gecmeyen tutari
    soyleyen cumle duser. Kisi kendi sayisini verip hesap istediyse (yil disinda bir sayi) sonuc tutar olabilir."""
    if any(not 1900 <= int(d) <= 2100 for d in _digits(said) if len(d) < 16):
        return reply
    ok = _digits(known) | _digits(said)
    out, dropped = [], False
    for s in _SENTENCE.findall(reply):
        if any(not _digits(a) <= ok for a in _AMOUNT.findall(s)):
            dropped = True
            continue
        out.append(s)
    text = "".join(out).strip()
    return f"{text}\n\n{note or NO_PRICE}".strip() if dropped else reply


def lawful(reply: str, known: str) -> str:
    """Okunmamis bir kanun maddesini ya da karari anan cumle gosterilmez."""
    if not law.unread(reply, known):
        return reply
    return "".join(s for s in _SENTENCE.findall(reply) if not law.unread(s, known)).strip() or NO_LAW


# ---------------------------------------------------------------------------
# Araclar (L0): yalniz okur
# ---------------------------------------------------------------------------
class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SitePageIn(_In):
    sayfa: Annotated[str, Field(max_length=60)]


def _plain(page: str) -> str:
    t = re.sub(r"(?i)</(?:p|h\d|li|dd|tr|div|section)>", "\n", page)
    t = re.sub(r"(?i)<li[^>]*>", "- ", t)
    t = re.sub(r"(?i)</(?:dt|td|th)>", ": ", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t]+", " ", t)).strip()


@register("site_page", Level.L0, SitePageIn, "sitenin herkese acik kurumsal sayfasinin metni")
async def site_page(ctx: ToolContext, a: SitePageIn) -> Read:
    from app import legal

    p = legal.PAGES[a.sayfa]
    return Read({"sayfa": p["title"], "metin": _plain(legal.render(a.sayfa, await legal.offer()))[:PAGE_CHARS]},
                say=p["description"],
                blocks=[{"type": "action", "id": "page_" + a.sayfa.replace("-", "_")[:30], "label": f"{p['short']} sayfasını aç",
                         "href": "/" + a.sayfa}])


class PlatformIn(_In):
    pass


@register("platform_info", Level.L0, PlatformIn, "platformda yapilabilenler: islemler, sonuclari, ucretleri, turler, araclar")
async def platform_info(ctx: ToolContext, a: PlatformIn) -> Read:
    from app import equation, fees
    from app.agent import navigate

    d = await equation.rows(ctx.conn)
    job = {}
    if ctx.intent_id:
        cur = await ctx.conn.execute("SELECT kind, constraints FROM core.intents WHERE id = %s AND owner_id = %s",
                                     (ctx.intent_id, ctx.owner_id))
        job = await cur.fetchone() or {}
    acts = []
    for x in d["journeys"]:
        c = job.get("constraints") if job.get("kind") == x["key"] else None
        fee = await fees.quote(ctx.conn, x["key"], c)
        acts.append({"islem": x["label"], "sonuc": x["result"], "karsi_taraf": x["counterpart"],
                     "ucret": "ücret alınmaz" if fee is None else " ".join(filter(None, (fee["short"], fee["amount"] or "yok", fee["note"])))})
    data = {"kimler": [x["label"] for x in d["actors"]], "islemler": acts,
            "turler": {t["label"]: [k["label"] for k in t["kids"]] for t in equation.type_tree()},
            "tur_notu": "Liste sınır değildir: listede olmayan iş de yazılınca başlar.",
            "yerler": [{k: v for k, v in p.items() if k != "key"} for p in navigate.for_model()],
            "nerede": "Türkiye'nin 81 ili",
            "isletme_sayfasi_araclari": [m.label for m in modules.page_modules()],
            "sohbette": "soru, bilgi, karşılaştırma, hesap, kısa metin; yayındaki kayıtları ve rehberi arama; kendi kayıtlarını sorma"}
    return Read(data, say="Yapabildiklerim: " + ", ".join(x["islem"] for x in acts) + ".")


class MarketIn(_In):
    ne: Annotated[str, Field(min_length=2, max_length=120)]
    il: Annotated[str | None, Field(max_length=40)] = None
    ilce: Annotated[str | None, Field(max_length=60)] = None


@register("market_lookup", Level.L0, MarketIn, "yayindaki ilan ve sayfalar ile rehberdeki isletmeler (yalniz gosterim)")
async def market_lookup(ctx: ToolContext, a: MarketIn) -> Read:
    """Organik liste: sirayi cekirdek verir, sponsorlu yer yoktur."""
    from app import directory
    from app.agent import find
    from app.agent.intents import place_from_text
    from app.places.trades import by_key, trade_for

    where = " ".join(x for x in (a.il, a.ilce) if x)
    place = place_from_text(where or a.ne, [])
    data: dict = {"aranan": a.ne, "yer": " ".join(filter(None, (place["city"], place.get("district")))) if place else None}
    blocks: list[dict] = []
    if place is None:
        data["kapsam"] = "yayındaki kayıtlar bütün Türkiye'de arandı"
    say = []
    async with ctx.conn.transaction():
        hit = await find.search(ctx.conn, ctx.owner_id, f"{where} {a.ne}".strip(), strict=False)
    if hit:
        blocks.append(hit)
        data["yayindaki_kayitlar"] = {"uyan": hit["total"], "ornekler": [
            {k: x.get(k) for k in ("title", "price", "where", "facts") if x.get(k)} for x in hit["items"][:SHOWN]],
            "yakin": [{"title": x["title"], "price": x.get("price"), "fark": x["why"]} for x in hit["near"][:4]]}
        say.append(find.reply(hit))
    else:
        data["yayindaki_kayitlar"] = {"uyan": 0}
    t = trade_for(a.ne)
    if t is not None and by_key(t.key) is not None and t.cats:
        data["is_turu"] = t.label
        if place is None:
            data["rehber"] = "il yazılmadı; rehber il ile aranır"
        else:
            shown = {x["listing_id"] for x in (hit or {}).get("items", [])}
            pages = [r for r in await directory.listing_rows(ctx.conn, place["city"], place.get("district"), t.key) if str(r["id"]) not in shown]
            rows = await directory.guide_rows(ctx.conn, place["city"], place.get("district"), t)
            near = await run_tool(ctx, "place_lookup", {"trade": t.key, "city": place["city"], "district": place.get("district")}) if rows else {}
            if pages:
                data["isletme_sayfalari"] = [r["name"] for r in pages[:SHOWN]]
                blocks.append({"type": "links", "id": "found_pages", "title": "Sayfası olanlar", "items": [
                    {"href": f"/is/{r['id']}", "label": r["name"][:80], "sub": r["district"]} for r in pages[:SHOWN]]})
            many = "en az " if near.get("more") else ""
            data["rehber"] = {"isletme_sayisi": f"{many}{max(near.get('count_here') or 0, len(rows))}", "ornekler": [
                {"ad": r["name"], "ilce": r["district"], **({"puan": r["rating"]} if r.get("rating") else {})} for r in rows[:SHOWN]],
                "not": "Telefon ve adres burada yok; listeden işletmenin adına dokununca açılan pencerede yazar."}
            if rows:
                blocks.append({"type": "guide", "id": "found_guide", "title": f"{data['yer']} · {t.label}", "trade": t.key, "items": [
                    {"place": r["id"], "name": r["name"][:120], "sub": " · ".join(x for x in (r["label"], r["district"]) if x)[:120] or None}
                    for r in rows[:SHOWN]]})
                blocks.append({"type": "action", "id": "found_all", "label": "Hepsini aç",
                               "href": directory.path(place["city"], place.get("district"), t.key)})
                say.append(f"{data['yer']} için rehberde {data['rehber']['isletme_sayisi']} işletme buldum.")
    return Read(data, say=" ".join(say) or "Şu an buna uyan bir kayıt bulamadım.", blocks=blocks)


class ShopIn(_In):
    goster: bool = False


@register("shop_info", Level.L0, ShopIn, "satistaki urunler: turleri, saticisi, odemesi, kargosu, iadesi")
async def shop_info(ctx: ToolContext, a: ShopIn) -> Read:
    from app.agent import shelf
    from app.agent.wants import MAX_PICKS, Pick

    data, labels = await shelf.facts(ctx.conn)
    if not labels:
        return Read(data, say="Şu an satışta ürün yok.")
    b = await shelf.show(ctx.conn, ctx.owner_id, [Pick(tur=x) for x in labels[:MAX_PICKS]], "") if a.goster else None
    if b:       # aramanin kendisi yok: vitrinden is baslatilmaz
        b = {**b, "q": "satıştaki ürünler", "start": "Bir ürün almak istiyorum"}
    return Read(data, say="Satışta olanlar: " + ", ".join(labels[:12]) + ".", blocks=[b] if b else [])


class RecordsIn(_In):
    pass


@register("my_records", Level.L0, RecordsIn, "kisinin kendisi: rolleri, sayfalari, isleri ve sirada ne oldugu, teklifleri, randevulari, siparisleri, kredisi")
async def my_records(ctx: ToolContext, a: RecordsIn) -> Read:
    """Yalniz kisinin kendi kayitlari (RLS). Karsi tarafin adi ve iletisim bilgisi modele gitmez; rizasiz ya da aktarim
    dayanagi olmayan is, rol ve randevu da gitmez, yalniz kac tane oldugu soylenir (KVKK md.6 ve 9)."""
    from app import credit
    from app.agent import bidding
    from app.agent.booking import my_bookings
    from app.agent.chitchat import waiting
    from app.agent.jobs import job_title, list_jobs, model_rows
    from app.agent.orders import my_orders
    from app.agent.outputs import job_outputs
    from app.agent.roles import model_safe_role_labels
    from app.agent.split import sensitive_category
    from app.assistant.actions import owner_pages
    from app.llm.transfer import may_send

    conn, me = ctx.conn, ctx.owner_id
    jobs, parked = await list_jobs(conn, me, limit=20), await list_jobs(conn, me, limit=10, archived=True)
    cur = await conn.execute(
        """SELECT goal_summary, constraints, result ->> 'label' AS label, updated_at::date AS day FROM core.intents
            WHERE owner_id = %s AND state = 'closed' AND result ? 'outcome'
              AND NOT coalesce((constraints ->> 'erased')::boolean, false) ORDER BY updated_at DESC LIMIT 10""", (me,))
    over = [{"baslik": job_title(r["constraints"] or {}, r["goal_summary"]), "sonuc": r["label"], "tarih": str(r["day"])}
            for r in await cur.fetchall() if may_send(r["constraints"])]
    open_ = []
    for _, j in model_rows(jobs):
        row = {"baslik": j["title"], "durum": j["status"], **({"rol": j["role"]} if j["role"] else {}),
               "son_degisiklik": j["updated_at"][:10], "gelen_teklif": j["quotes"], **({"kisiyi_bekliyor": True} if waiting(j) else {})}
        if j["quotes"]:
            row["teklifler"] = [{"tutar": o.get("amount"), "geldi": o["at"][:10]}
                                for o in await job_outputs(conn, me, UUID(j["intent_id"])) if o["kind"] == "quote"][:10]
        open_.append(row)
    book, order = await my_bookings(conn, me, 10), await my_orders(conn, me, 10)
    bids = await bidding.mine(conn, 10)
    seen = [b for b in book if not sensitive_category(f"{b.get('business') or ''} {b.get('services') or ''}")]
    roles = await model_safe_role_labels(conn, me)
    pages = [{"ad": p.name, "yayinda": p.listing_id is not None, "sunulan_sayisi": len(p.items),
              "araclar": [m.label for m in modules.page_modules() if m.key in p.caps]} for p in await owner_pages(conn, me)]
    hidden = len(jobs) - len(open_) + len(book) - len(seen)
    data = {"rolleri": roles, "sayfalari": pages, "suren_isler": open_,
            **({"adi_verilmeyen_kayit": hidden} if hidden else {}),
            "arsiv": [{"baslik": j["title"], "durum": j["status"]} for _, j in model_rows(parked)], "sonuclananlar": over,
            "randevularim": [{k: str(b[k]) for k in ("business", "services", "starts_at", "status") if b.get(k)} for b in seen],
            "siparislerim": [{k: str(o[k]) for k in ("business", "status", "created_at") if o.get(k)} for o in order],
            **({"verdigim_teklifler": [{"ilan": b["title"], "durum": b["state"], "bitis": b["ends_at"][:16]} for b in bids]} if bids else {}),
            "kredi": await credit.facts(conn)}
    blocks = [{"type": "links", "id": "my_jobs", "title": "İşlerin", "items": [
        {"href": "/is/" + j["intent_id"], "job": j["intent_id"], "label": j["title"][:80], "sub": j["status"][:200]} for j in jobs[:SHOWN]]}] if jobs else []
    blocks += [{"type": "my_bookings", "id": "my_bookings", "title": "Randevularım", "data": book}] if book else []
    blocks += [{"type": "my_orders", "id": "my_orders", "title": "Siparişlerim", "data": order}] if order else []
    blocks += [{"type": "my_bids", "id": "my_bids", "title": "Tekliflerim", "data": bids}] if bids else []
    n, mine = sum(j["quotes"] for j in jobs), [j["title"] for j in jobs if waiting(j)]
    return Read(data, blocks=blocks, say=" ".join(filter(None, (
        f"Rollerin: {', '.join(roles)}." if len(roles) > 1 else "",
        (f"Süren {len(jobs)} işin var" if jobs else "Süren bir işin yok") + (f", {n} teklif gelmiş." if n else "."),
        f"Seni bekleyen: {', '.join(mine[:3])}." if mine else ""))))


class GoodsIn(_In):
    ara: Annotated[str, Field(max_length=120)] | None = None
    sirala: str | None = None


@register("my_goods", Level.L0, GoodsIn, "kisinin satistaki kendi urunleri: fiyati, stogu, tedarikci katalogu, satista olmayanlarin nedeni")
async def my_goods(ctx: ToolContext, a: GoodsIn) -> Read:
    """Alis fiyati ve tedarikci baglantisi modele gitmez; giden bilgi urunun herkese acik sayfasindakidir."""
    from app.agent import goods
    from app.agent.navigate import plain_words

    said, blocks = await goods.mine(ctx.conn, ctx.owner_id, tuple(plain_words(a.ara or "")), a.ara or "", a.sirala) or (f"Satışta “{a.ara}” geçen ürünün yok.", [])
    said = said or "Şu an satışta ürünün yok."
    first = next((b["items"][0] for b in blocks if b["id"] == "my_goods"), None)
    if first and (top := {"pahali": "en pahalısı", "ucuz": "en ucuzu", "stok_az": "stoğu en az olanı"}.get(a.sirala or "")):      # siralama hepsine bakar, listede gorunenlere degil
        said = f"Satıştaki bütün ürünlerinin {top}: {first['label']} ({first['price']}{', ' + first['sub'] if first.get('sub') else ''}). Liste bu sırayla gelir."
    return Read({"ozet": said, "urunler": [{"ad": x["label"], "fiyat": x["price"], **({"bilgi": x["sub"]} if x.get("sub") else {})} for b in blocks if b["id"] == "my_goods" for x in b["items"]],
                 "kataloglar": await goods.held(ctx.conn, ctx.owner_id)}, say=said, blocks=blocks)


class LawIn(_In):
    ara: Annotated[str, Field(max_length=200)] | None = None
    madde: Annotated[str, Field(max_length=200)] | None = None
    emsal: Annotated[str, Field(max_length=120)] | None = None


@register("law_lookup", Level.L0, LawIn, "kanun maddelerinin resmi metni ve konuya uyan Yargitay kararlari")
async def law_lookup(ctx: ToolContext, a: LawIn) -> Read:
    from app.law import cases

    arts = law.find(a.ara or "", a.madde or "")
    got = await cases.search(a.emsal) if a.emsal else []
    data = {"maddeler": [x.data() for x in arts], "kararlar": got or []}
    if a.emsal and got is None:
        data["karar_notu"] = "karar aramasına şu an ulaşılamadı"
    return Read(data, say="İlgili maddeler: " + ", ".join(x.ref + (f" ({x.title})" if x.title else "") for x in arts) + "." if arts else "",
                blocks=[{"type": "links", "id": "law_refs", "title": "Dayandığı maddeler", "items": [
                    {"href": x.path, "label": x.ref + (f" · {x.title}" if x.title else ""), "sub": x.name} for x in arts]}] if arts else [])


# ---------------------------------------------------------------------------
# Kaynaklar: modelin gordugu ad -> arac
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Source:
    tool: str
    about: Callable[[], str]


def _law_list() -> str:
    return ", ".join(law.laws())


def _page_list() -> str:
    from app import legal

    return "; ".join(f"{k} ({p['short']}: {p['description']})" for k, p in legal.PAGES.items())


SOURCES: dict[str, Source] = {
    "sayfa": Source("site_page", lambda: '{"kaynak": "sayfa", "sayfa": "<anahtar>"}: sitenin kendi sayfasi. Sirket, iletisim, '
                    "ucretler, iade, sozlesme, gizlilik, sikayet ve destek sorulari buradan cevaplanir. Anahtarlar: "
                    + _page_list()),
    "platform": Source("platform_info", lambda: '{"kaynak": "platform"}: burada neler yapilabildigi, islemlerin sonucu ve ucreti '
                       "(ilan vermek ucretli mi, hangi islerde / illerde varsiniz, isletmeme ne saglarsin)"),
    "arama": Source("market_lookup", lambda: '{"kaynak": "arama", "ne": "<aranan sey ya da meslek>", "il": "<il | null>", "ilce": "<ilce | null>"}: '
                    "yayindaki ilanlar, isletme sayfalari ve rehberdeki isletmeler (\"... var mi\", \"kac tane ...\", \"... goster\", "
                    "bir seyin fiyati soruldugunda yayindaki gercek fiyatlar)"),
    "kanun": Source("law_lookup", lambda: '{"kaynak": "kanun", "ara": "<konunun hukuk dilindeki sozcukleri, or. resmi belgede sahtecilik>", '
                    '"madde": "<biliyorsan maddeler, or. TCK 204 | null>", "emsal": "<Yargitay kararlarinda gecen 2-4 sozcuk | null>"}: kanun '
                    "maddelerinin resmi metni ve emsal kararlar. Hak, yukumluluk, ceza, sure, dava, iade hakki, kira, is, miras, dernek, "
                    "komsuluk gibi hukuk sorularinda ve bir istegin kanuna aykiri olup olmadigi suphe uyandirdiginda oku; madde "
                    "numarasini ve cezayi AKLINDAN YAZMA. Kisi mahkemelerin nasil karar verdigini ya da somut bir uyusmazligi soruyorsa emsal de dolar. Kanunlar: "
                    + _law_list()),
    "satis": Source("shop_info", lambda: '{"kaynak": "satis", "goster": <true: neler satildigini soruyor; false: yalniz odeme, kargo ya da iade soruyor>}: burada satin alinabilen urunler: hangi turler, kim satiyor, nasil odenir, kargo '
                    "kac gunde, iade (\"ne satıyorsunuz\", \"ürünleriniz\", \"katalog\", \"sizden alabilir miyim\", \"nasıl öderim\", \"kapıda ödeme var mı\")"),
    "kayitlarim": Source("my_records", lambda: '{"kaynak": "kayitlarim"}: kullanicinin kendisi hakkinda bilinenler: rolleri, sayfalari, '
                         "isleri ve sirada ne oldugu, gelen teklifleri, randevulari, siparisleri, kredisi. Kendisini, durumunu ya da "
                         "sirada ne yapacagini sordugunda da budur. Sattigi urunler burada YOKTUR"),
    "urunlerim": Source("my_goods", lambda: '{"kaynak": "urunlerim", "ara": "<urunun adinda ya da turunde gecen sozcuk | null>", "sirala": "<pahali | ucuz | stok_az | null>"}: '
                        "kullanicinin kendi sattigi urunler (urunleri, mallari, magazasi, katalogu): kac tane, hangileri, fiyati, stogu, satista olmayanlarin nedeni. Urunden kendisinin diye soz ediyorsa (termosum, tisortlerim) ilan aramasi degil budur. En pahali, en ucuz, stogu en az soruluyorsa sirala mutlaka dolar"),
}


def prompt_lines() -> str:
    return "\n".join("  " + s.about() for s in SOURCES.values())


async def _read(ctx: ToolContext, want: dict) -> tuple[str, Read] | None:
    key = str(want.get("kaynak") or "")
    s = SOURCES.get(key)
    if s is None:
        return None
    try:
        async with ctx.conn.transaction():   # bir kaynak okunamazsa sohbet turu ve otekiler surer
            return key, await run_tool(ctx, s.tool, {k: v for k, v in want.items() if k != "kaynak"})
    except (psycopg.Error, ValidationError, KeyError, ValueError) as e:
        log.warning("kaynak okunamadi (%s): %s", key, type(e).__name__)
        return key, Read({"hata": "okunamadı"})


class AnswerOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reply: Annotated[str, Field(min_length=1, max_length=MAX_REPLY)]
    suggestions: list[str] = []

    @field_validator("reply", mode="before")
    @classmethod
    def _tidy(cls, v: object) -> str:
        return _check_text(tidy(str(v or ""))) or ""

    @field_validator("suggestions", mode="before")
    @classmethod
    def _short(cls, v: object) -> list[str]:
        return chips(v)


def chips(v: object) -> list[str]:
    """Oneri dugmeleri: uzun, bos ya da baglantili olan duser; fazlasi kesilir. Tek bozuk oneri butun yaniti dusurmez."""
    out = []
    for x in v if isinstance(v, list) else []:
        x = tidy(x) if isinstance(x, str) else ""
        try:
            if 0 < len(x) <= 60 and _check_text(x) and x not in out:
                out.append(x)
        except ValueError:
            continue
    return out[:4]


async def respond(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, text: str, wants: list[dict], *,
                  prior: list[dict] | None = None, past: dict | None = None, remembered: list[str] | None = None, intent_id: UUID | None = None,
                  about: str | None = None, shown: str | None = None, place: dict | None = None) -> Answer:
    """Istenen kaynaklari okur, cevabi okunandan yazdirir. shown: cevabin altinda acilan yer (ad ve orada ne yapildigi). place: baktigi ekran. Model yanit veremezse kaynagin kendi kisa ozeti soylenir."""
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="agent")
    got: list[tuple[str, Read]] = []
    home = place_from(remembered or []) or {}
    for w in wants[:MAX_READS]:
        if w.get("kaynak") == "arama" and not w.get("il") and home:   # yer yazilmadiysa kisinin onayladigi konum
            w = {**w, "il": home["area_id"], "ilce": home.get("district")}
        if (r := await _read(ctx, w)) is not None:
            got.append(r)
    asked = any(k == "arama" for k, _ in got)            # belli bir sey soruldu: vitrindeki baska urunler onun yerine konmaz
    goods = any(k == "urunlerim" for k, _ in got)       # urununu sorana butun isleri listelenmez
    seen: dict[str, dict] = {}                          # iki kaynak ayni bolumu getirebilir (iki arama): ilki gosterilir
    for b in (b for k, r in got for b in r.blocks if not (goods and b["id"] == "my_jobs") and not (asked and k == "satis")):
        seen.setdefault(b["id"], b)
    blocks = list(seen.values())
    known = json.dumps([{"kaynak": k, **r.data} for k, r in got], ensure_ascii=False, default=str)
    user = json.dumps({"soru": text, "onceki_sohbet": prior or [], **({"gecmis": past} if past else {}), **({"acik_is": about} if about else {}),
                       **({"altinda_acilan": shown} if shown else {}), **({"bulundugu_ekran": place} if place else {}),
                       "okunan": json.loads(known)}, ensure_ascii=False)
    if place:
        known += json.dumps(place, ensure_ascii=False)       # baktigi sayfada yazan fiyat, modelin tahmini degildir
    err = None
    for attempt in range(2):   # bir kez yeniden dene
        data, err = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="answer",
                                    prompt_version=prompts.ANSWER_VERSION, system=prompts.ANSWER_SYSTEM,
                                    user=user if attempt == 0 else f"{user}\n\nOnceki cikti gecersizdi, duzelt: {err}")
        if data is None:
            continue
        try:
            out = AnswerOut.model_validate(data)
        except ValidationError as e:
            err = str(e.errors()[:3])[:600]
            continue
        said = " ".join([text, *(m["metin"] for m in prior or [] if m.get("kim") == "kullanici")])
        if attempt == 0 and law.unread(out.reply, known + " " + said):
            err = "okunan'da olmayan kanun maddesi ya da karar yazdin; yalniz okunan'daki maddeleri ve kararlari an"
            continue
        fines = NO_FINE if any(k == "kanun" for k, _ in got) else None      # maddedeki tutar yaziyla gecer, rakami uydurulmasin
        if fines and attempt == 0 and sourced(out.reply, known, said) != out.reply:
            err = "okunan'da gecmeyen bir tutar yazdin; para cezasini maddede yazdigi gibi, yaziyla yaz"
            continue
        reply = lawful(sourced(out.reply, known, said, fines), known + " " + said)
        for b in blocks:       # yalniz cevabin dayandigi maddeler gosterilir
            if b["id"] == "law_refs" and (used := [x for x in b["items"] if law.cited(x["label"].split(" · ")[0])[0] in law.cited(reply)]):
                b["items"] = used
        return Answer(reply, out.suggestions, blocks)
    log.warning("cevap yazilamadi, kaynak ozeti gosterildi: %s", err)
    return Answer(" ".join(r.say for _, r in got if r.say) or UNREAD, [], blocks)



def job_fields(kind: str | None, title: str) -> str:
    """Suren isin kisa tarifi: cevap o ise gore verilir ("bu ücretli mi?")."""
    x = actions.get(kind)
    return f"{title} ({x.label})" if x else title


__all__ = ["SOURCES", "Answer", "Read", "chips", "job_fields", "prompt_lines", "respond", "sourced", "tidy"]
