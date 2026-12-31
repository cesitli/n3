"""Katalogda olmayan turu o anda kurmak (model onerir, cekirdek denetler).

Akis:
  1. Ipucu (modelin adlandirdigi nesne) varsa: ayni ya da cok benzer tur zaten var mi? Varsa o kullanilir
     (ikinci kopya acilmaz) ve kullanim sayaci artar.
  2. Yoksa tek model cagrisi: ad, ust kategori, sozcuk kokleri, Overture kategorileri, (isletme ise) hazir
     hizmetler, (urunse) urun agacindaki sinifi. Ust kategori, Overture kategorisi ve urun sinifi YALNIZ verilen
     listeden secilebilir; digerleri atilir. Urun sinifi adaylarini kural cikarir (core.product_class_suggest, 050).
  3. Cekirdek turu `core.type_create` ile acar (emerging). Tur kuranin isinde hemen calisir; farkli
     kullanicilar kullandikca ortak listeye kendiliginden gecer (core.type_use).

Ozel nitelikli alan (saglik vb.) tur olarak acilmaz (KVKK md.6 ve 9). Hata ya da butce asimi akisi bozmaz:
tur kurulamazsa None doner ve akis eskisi gibi (turusuz) devam eder.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Annotated
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import actions, catalog
from app.actions import page_setup
from app.agent import pagelearn, prompts
from app.cards.schema import _check_text
from app.llm.client import BudgetExceeded, call_json
from app.llm.redact import has_sensitive, redact
from app.places.search import categories
from app.places.tr import fold
from app.places.trades import trade_for

log = logging.getLogger("n3.types")
SIMILAR = 0.6          # anahtar benzerligi (pg_trgm): bunun ustu ayni tur sayilir
MAX_CONTEXT_TYPES = 150
MAX_CLASSES = 8        # modele verilen urun sinifi adayi


class _Offer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Annotated[str, Field(min_length=2, max_length=40)]
    minutes: int = 30
    unit: str | None = None
    goods: bool | None = None     # urun mu, yapilan is mi (084)


class _FieldOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = ""
    label: str = ""
    type: str = "text"
    unit: str | None = None
    options: list = []


class TypeOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    existing: str | None = None   # isletme sayfasi: verilen adaylardan biri (yalniz listeden kabul edilir)
    label: Annotated[str, Field(min_length=2, max_length=40)]
    parent: str | None = None
    words: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=12)] = []
    overture: Annotated[list[str], Field(max_length=6)] = []
    offerings: Annotated[list[_Offer], Field(max_length=12)] = []
    fields: Annotated[list[_FieldOut], Field(max_length=20)] = []   # kalem alanlari (yalniz kalem=true, 045)
    unit: str | None = None      # kalem=true: bu urunun fiyat birimi (083)
    goods: bool = False          # alinip satilan / kiralanan bir sey (hizmet degil)
    urun_sinifi: str | None = None   # urun agacindaki sinif kodu (yalniz verilen adaylardan; 050)
    sensitive: bool = False


# Ne yapildigini soylemeyen sozcukler: bunlardan ibaret bir ad tur degildir ("İşletme sayfası kurulumu")
_GENERIC = re.compile(r"(?:isletme|isyeri|is|yeri|sirket|firma|dukkan|kurum|hizmet|sayfa|kurulum|kurma|acma|olustur|online|yeni|genel)\w*")
_WEB = re.compile(r"\b(?:web|internet|site|e ticaret|sosyal medya|instagram)")


def is_generic(label: str) -> bool:
    """Bu ad bir isi mi anlatiyor, yoksa sayfanin kendisini mi? "İşveren sayfası" tur olmaz; "Web sayfası
    tasarımı" bir istir."""
    t = fold(label)
    words = t.split()
    return not words or all(_GENERIC.fullmatch(w) for w in words) \
        or any(w.startswith("sayfa") for w in words) and not _WEB.search(t)


def _snap(m: int) -> int:
    return min(catalog.MINUTES, key=lambda x: abs(x - m))


async def similar(conn: AsyncConnection, key: str) -> catalog.Type | None:
    """Ayni ya da cok benzer anahtarli etkin tur (yazim farki, ek: kuafor / kuafor_salonu degil)."""
    if t := catalog.get(key) or await catalog.fetch(conn, key):
        return t
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT name FROM core.nodes
                    WHERE owner_id IS NULL AND kind = 'type' AND status = 'active'
                      AND extensions.similarity(name, %(k)s) >= %(s)s
                    ORDER BY extensions.similarity(name, %(k)s) DESC LIMIT 1""", {"k": key, "s": SIMILAR})
            row = await cur.fetchone()
    except psycopg.Error:
        return None
    return await catalog.fetch(conn, row["name"]) if row else None


async def find(conn: AsyncConnection, text: str, route: str | None = None) -> catalog.Type | None:
    """Cumledeki tur, model cagrilmadan: once bellekteki katalog, yoksa kullanimla kurulmus turler (henuz ortak listeye
    gecmemis ya da yeni gecip bellege alinmamis). Adi ya da koku cumlede aynen gecen, bu islemde gecerli en uzun ad kazanir."""
    if t := trade_for(text, route):
        return t
    toks = fold(text).split()[:40]
    grams = list({" ".join(toks[i:i + n]) for n in (1, 2, 3) for i in range(len(toks) - n + 1)
                  if len(toks[i]) > 2})
    if not grams:
        return None
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT name FROM core.nodes
                    WHERE owner_id IS NULL AND kind = 'type' AND status = 'active'
                      AND attributes ->> 'tier' IN ('emerging', 'shared')
                      AND (name = ANY(%s) OR attributes -> 'words' ?| %s)
                    ORDER BY length(name) DESC, name LIMIT 5""", ([g.replace(" ", "_") for g in grams], grams))
            names = [r["name"] for r in await cur.fetchall()]
    except psycopg.Error as e:
        log.info("tur aranamadi: %s", e)
        return None
    for n in names:
        if (t := await catalog.fetch(conn, n)) and (not route or t.allows(route)) \
                and (n.replace("_", " ") in grams or any(catalog.names_type(t, w) for w in t.words if w in grams)):
            return t
    return None


async def use(conn: AsyncConnection, key: str) -> None:
    """Bu kullanici bu turu kullandi (farkli kullanici sayisi ortak listeye gecisi belirler)."""
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.type_use(%s)", (key,))
    except psycopg.Error as e:  # 009 yuklu degil: sayac yok, akis surer
        log.info("tur kullanimi kaydedilmedi (%s): %s", key, e)


def _context(text: str, hint: str | None, route: str | None, business: bool, item: bool = False,
             classes: list[dict] | None = None, candidates: list[catalog.Type] | None = None) -> dict:
    cur = catalog.current()
    types = sorted(cur.types.values(), key=lambda t: (len(t.parents) > 0, t.key))[:MAX_CONTEXT_TYPES]
    ctx = {
        "cumle": redact(text)[:300], "ipucu": hint, "yol": route, "isletme": business, "kalem": item,
        "kategoriler": [{"key": t.key, "label": t.label} for t in types],
        "overture": [{"key": c, "label": cur.cat_labels.get(c, c.replace("_", " "))}
                     for c in sorted(cur.all_categories)],
    }
    if classes:
        ctx["urun_siniflari"] = [{"kod": c["code"], "yol": c["path"]} for c in classes]
    if candidates:
        ctx["adaylar"] = [{"key": t.key, "label": t.label} for t in candidates]
    return ctx


async def product_classes(conn: AsyncConnection, text: str, hint: str | None) -> list[dict]:
    """Urun agacindan (049 product_class, 050) adaylar: kural cikarir, model yalniz bunlardan secer.
    Sozluk yuklu degilse ya da aday yoksa bos liste (tur yine kurulur, sinifsiz)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT key, code, path FROM core.product_class_suggest(%s, %s)",
                                     ((hint or redact(text))[:120], MAX_CLASSES))
            return [r for r in await cur.fetchall() if r["path"]]
    except psycopg.Error as e:  # 050 yuklu degil
        log.info("urun sinifi adaylari alinamadi: %s", e)
        return []


def class_from(out: TypeOut, classes: list[dict]) -> str | None:
    """Modelin sectigi sinif yalniz adaylardan biriyse ve urunse kabul edilir (model onerir, cekirdek karar verir)."""
    if not out.goods or not out.urun_sinifi:
        return None
    return next((c["key"] for c in classes if c["code"] == str(out.urun_sinifi).strip()), None)


def routes_for(route: str | None) -> list[str] | None:
    """Yeni turun gecerli oldugu islemler (036). Hizmet isinde kurulan tur eski bicimde kalir (routes yok =
    hizmet almak + randevu). Alim, satis, kiralama ve ilanda kurulan tur bu islemlerin hepsinde gecerlidir:
    "cep telefonu" alinir da, satilir da. Liste islem sozlugunden gelir (typed=true), kodda sektor yok. Baska bir islemin
    turlerini kullanan islem (like) ayrica yazilmaz: Type.allows onu kendiliginden kabul eder."""
    route = (a.like if (a := actions.get(route)) else None) or route
    if not route or route in catalog.SERVICE_ROUTES or not actions.is_typed(route) or catalog.open_action(route):
        return None
    return goods_routes()


def goods_routes() -> list[str]:
    """Alinip satilan bir seyin turu bu islemlerde gecerlidir."""
    return [r for r in actions.typed_routes() if r not in catalog.SERVICE_ROUTES and not actions.get(r).like and not catalog.open_action(r)][:8]


def fields_from(out: TypeOut) -> list[dict]:
    """Modelin onerdigi kalem alanlari, cekirdek kuraliyla (catalog.field_of; veritabaninda
    core.type_fields_check). Gecersiz, yinelenen ya da ozel nitelikli alan atilir; fiyat alani olmaz
    (fiyati yalniz isletme yazar, kalemin kendi fiyat kutusunda)."""
    out_f, seen = [], set()
    for f in out.fields:
        fid = (catalog.slug(f.id) or catalog.slug(f.label))[:30].rstrip("_")
        label = " ".join(str(f.label).split())
        if not fid or fid in seen or not catalog.FIELD_ID_RE.match(fid) or has_sensitive(label):
            continue
        if "fiyat" in fold(label) or "ucret" in fold(label):
            continue
        opts = [o for o in f.options if isinstance(o, str) and not has_sensitive(o)]
        try:
            _check_text(label)
            fd = catalog.field_of({"id": fid, "label": label, "type": f.type, "unit": f.unit, "options": opts})
        except (ValueError, TypeError):
            continue
        seen.add(fid)
        out_f.append(fd.to_dict())
        if len(out_f) >= catalog.MAX_FIELDS:
            break
    return out_f


def offers_from(out: TypeOut) -> list[dict]:
    """Modelin yazdigi yaygin hizmetler, denetlenmis (ad ve sure; fiyat yok)."""
    offers, seen = [], set()
    for o in out.offerings:
        name = " ".join(o.name.split())
        if fold(name) in seen or has_sensitive(name):
            continue
        try:
            _check_text(name)
        except ValueError:
            continue
        seen.add(fold(name))
        unit = catalog.clean_unit(o.unit, page_setup().units)
        offers.append({"name": name, "minutes": _snap(o.minutes), **({"unit": unit} if unit else {}),
                       **({} if o.goods is None else {"goods": o.goods})})
    return offers


# Katalogdaki turun hazir hizmeti yoksa ("kombi ve klima servisi") modelin yazdiklari: yalniz oneri, sureç belleginde
MAX_OFFERS = 20
_offers: dict[str, tuple[tuple[str, int], ...]] = {}
_units: dict[str, dict[str, str]] = {}     # tur -> modelin yazdigi birimler (katlanmis ad -> birim, 083)
_goods: dict[str, dict[str, bool]] = {}    # tur -> modelin urun dedikleri (katlanmis ad -> evet/hayir, 084)


def offers_for(t: catalog.Type) -> tuple[tuple[str, int], ...]:
    """Turun hazir hizmetleri: once ayni turdeki isletmelerin yayinladiklari (pagelearn.py), sonra katalogdaki kayit; ikisi
    de yoksa modelin bu tur icin son onerisi."""
    fixed = {fold(n): (n, m) for n, m in t.offerings or _offers.get(t.key, ())}
    minutes = page_setup().item_minutes
    out = {fold(n): (n, m or fixed.get(fold(n), (n, minutes))[1]) for n, m in pagelearn.get(t.key).items}
    return tuple({**out, **{k: v for k, v in fixed.items() if k not in out}}.values())[:MAX_OFFERS]


def item_unit(name: str | None, t: catalog.Type | None, kind: catalog.Type | None = None) -> str | None:
    """Kaleme onerilen fiyat birimi (083; model cagrilmaz): ayni turdeki isletmelerin o kalemde kullandigi, turun kaydi,
    modelin son onerisi, kalemin kendi turu, islem kaydindaki sozcukler. Hicbiri yoksa None: fiyat toplamdir."""
    k = fold(name)
    if t:
        for units in (pagelearn.get(t.key).item_units, t.units, _units.get(t.key, {})):
            if k in units:
                return units[k]
    return (kind.unit if kind else None) or catalog.unit_words_match(name, page_setup().unit_words)


def offer_goods(name: str | None, t: catalog.Type | None) -> bool | None:
    """Bu turun hazir sunulanlarindan biri urun mu (084; model cagrilmaz): turun kaydi, yoksa modelin son onerisi."""
    k = fold(name)
    return t.goods.get(k, _goods.get(t.key, {}).get(k)) if t else None


def _keep_offers(t: catalog.Type, out: TypeOut) -> None:
    offers = offers_from(out)
    for kept, got in ((_units, catalog.offering_units(offers)), (_goods, catalog.offering_goods(offers))):
        if got:
            if len(kept) >= 1000:
                kept.pop(next(iter(kept)))
            kept[t.key] = got
    if not t.offerings and offers:
        if len(_offers) >= 1000:
            _offers.pop(next(iter(_offers)))
        _offers[t.key] = tuple((o["name"], o["minutes"]) for o in offers[:12])


def attrs_from(out: TypeOut, *, hint: str | None, business: bool, item: bool = False) -> dict | None:
    """Model ciktisini cekirdek kurallarina gore suzer. Gecersizse None."""
    if out.sensitive:
        return None
    label = " ".join(out.label.split())
    try:
        _check_text(label)
    except ValueError:
        return None
    if has_sensitive(label) or is_generic(label):
        return None
    allowed = catalog.current().all_categories
    words = []
    for w in [label, hint or "", *out.words]:
        f = fold(w)
        if 3 <= len(f) <= 40 and f not in words:
            words.append(f)
    offers = offers_from(out) if business else []
    a: dict = {"label": label, "words": words[:8], "origin": {"by": "model", "v": prompts.TYPE_VERSION}}
    if out.parent and catalog.get(out.parent):
        a["parents"] = [out.parent]
    if cats := [c for c in dict.fromkeys(out.overture) if c in allowed][:3]:
        a["overture"] = {"cats": cats}
    if offers:
        a["offerings"] = offers[:12]
        a["capabilities"] = ["booking"]
    if item:
        if fields := fields_from(out):
            a["fields"] = fields
        a["item_words"] = words[:8]
        if out.goods and (rs := routes_for("create_listing")):
            a["routes"] = rs   # urun: alinir, satilir, kiralanir (islem sozlugunden)
        if unit := catalog.clean_unit(out.unit, page_setup().units):
            a["unit"] = unit
    return a


async def build_type(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, text: str, *,
                     hint: str | None = None, route: str | None = None,
                     business: bool = False, item: bool = False,
                     candidates: list[catalog.Type] | None = None) -> catalog.Type | None:
    """Uyan turu bulur ya da modelle kurar. Kurulamazsa None (akis turusuz devam eder).
    item=True: isletme sayfasindaki bir kalemin turu (045); model turun kalem alanlarini da onerir.
    candidates: isletme sayfasinda kuralin buldugu yakin turler; model yalniz bunlardan birini secebilir ya da
    yenisini tanimlar."""
    if has_sensitive(text) or (hint and has_sensitive(hint)):
        return None
    def fits(t: catalog.Type) -> bool:
        # Var olan tur yalniz bu islemde gecerliyse kullanilir: "kombimi satiyorum" isine kombi tamiri baglanmaz
        return business or not route or t.allows(route)

    if hint and (key := catalog.slug(hint)) and (t := await similar(conn, key)) and fits(t):
        await use(conn, t.key)
        return t
    # Urun ağacı adaylari yalniz urun olabilecek islerde (kalem ya da alim/satim/kiralama yolu)
    classes = await product_classes(conn, text, hint) if item or routes_for(route) or catalog.open_action(route) else []
    ctx = _context(text, hint, route, business, item, classes, candidates)
    if await categories(conn):   # isletme kategorisi, ilk gerektiginde rehberin tam listesinden secilir (typeplaces.ensure)
        ctx["overture"] = []
    try:
        data, err = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="type_build",
                                    prompt_version=prompts.TYPE_VERSION, system=prompts.TYPE_SYSTEM,
                                    user=json.dumps(ctx, ensure_ascii=False))
    except BudgetExceeded:
        return None
    if not data:
        log.info("tur kurulamadi: %s", err)
        return None
    try:
        out = TypeOut.model_validate(data)
    except ValidationError:
        return None
    if t := next((c for c in candidates or [] if c.key == out.existing), None):
        if out.sensitive:
            return None
        _keep_offers(t, out)
        await use(conn, t.key)
        return t
    attrs = attrs_from(out, hint=hint, business=business, item=item)
    key = catalog.slug(attrs["label"]) if attrs else ""
    if not attrs or not key:
        return None
    # Her ture acik islemde (ters ihale) urun mu hizmet mi oldugunu modelin turu soyler (141)
    if not business and (rs := goods_routes() if out.goods and catalog.open_action(route) else routes_for(route)):
        attrs["routes"] = rs
    if t := await similar(conn, key):   # model bilinen bir turu adlandirdi
        if not fits(t):
            return None   # ayni adli tur baska islemler icin; bu is turusuz devam eder
        if business:
            _keep_offers(t, out)
        await use(conn, t.key)
        return t
    tries = [attrs, {k: v for k, v in attrs.items() if k != "unit"}] if "unit" in attrs else [attrs]   # 083 yoksa birimsiz
    for i, a in enumerate(tries):
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT core.type_create(%s, %s) AS key", (key, Jsonb(a)))
                key = (await cur.fetchone())["key"] or ""
            break
        except psycopg.Error as e:  # 009 yuklu degil ya da cekirdek reddetti
            log.info("tur acilamadi (%s): %s", key, e)
            if i + 1 == len(tries):
                return None
    if key and (cls := class_from(out, classes)):
        try:
            async with conn.transaction():
                await conn.execute("SELECT core.type_set_product_class(%s, %s)", (key, cls))
        except psycopg.Error as e:  # sinif o arada kapandi: tur sinifsiz kalir
            log.info("urun sinifi yazilmadi (%s): %s", key, e)
    return await catalog.fetch(conn, key) if key else None
