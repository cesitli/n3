"""Arama motorlari (Anayasa 13.13): okunur adres, dizine acilma karari, baslik/aciklama, yapilandirilmis veri.

Isletme/rol sayfasi sahibinin "aramada gorunsun" onayiyla dizine acilir. Ilan ve 14 gunluk talepler (v1.25)
gorunurluk sartlarinda arama motorlari maddesi varken (match.TERMS_VERSION g3 ve sonrasi) yayinlandiysa tek tek
acilir; turun politikasi (catalog.search_policy) never ise hic, consent ise yalniz sahibi isaretlediyse.
Bu maddeden once yayinlanmis kayitlar acilmaz. Ozel nitelikli rol (unlisted) ve panel hicbir kosulda acilmaz.
Sayfada ve JSON-LD'de kimlik, telefon ve acik adres yoktur; konum il/ilce duzeyindedir, fiyat yalniz sahibinin
beyani, puan yalniz dogrulanmis yorumdan. Arama basligini ve aciklamasini model onerebilir; sahibi onaylamadan
yayina girmez ve cekirdek (check_text) denetler. Onay yoksa metin kuralla kurulur.
"""
from __future__ import annotations

import json
import re
from uuid import UUID

from app import images
from app.config import get_settings
from app.lexicon import lower_tr
from app.places.tr import fold

SHORT_ID = 12           # adresteki kisa kimlik: kayit kimliginin ilk 12 onaltilik hanesi (48 bit)
TITLE_MAX = 60
DESC_MAX = 155
# Sitenin kendi tanimi (proje sahibinin cumlesi): asistan, takip, sonuc; islem, tur ya da sektor adi saymaz. Ana sayfa, baglanti onizlemesi
# (paylasim.png'deki yazi dahil) ve ajan karti ayni cumleyi kullanir.
SITE_TITLE = "Kişisel Asistanınla İşlerini Bitir"
SITE_SUMMARY = ("Çeşitli İlanlar kişisel asistanın: işlerini ve müşterilerini takip eder, doğru kişiyi bulur, "
                "fiyat karşılaştırır, sonuca ulaştırır. Form yok, filtre yok.")
MIN_REVIEWS = 3         # puan yapilandirilmis veriye en az bu kadar dogrulanmis yorumla girer
BUSINESS = "offer_booking"   # booking.KIND (dongusel import olmasin diye burada)

_SLUG_PATH = re.compile(rf"^(?:[a-z0-9]+(?:-[a-z0-9]+)*-)?([0-9a-f]{{{SHORT_ID}}})$")


def base() -> str:
    return get_settings().public_base_url.rstrip("/")


def slugify(*parts: str | None) -> str:
    """"Selin Kuaför", "İlkadım", "Samsun" -> "selin-kuafor-ilkadim-samsun" (Turkce harfler ASCII)."""
    words = fold(" ".join(p for p in parts if p)).split()
    out: list[str] = []
    for w in words:   # tekrar eden sozcuk bir kez (ad zaten ilceyi iceriyorsa)
        if w not in out:
            out.append(w)
    return "-".join(out)[:80].strip("-")


def short_id(listing_id: UUID | str) -> str:
    return UUID(str(listing_id)).hex[:SHORT_ID]


def id_range(short: str) -> tuple[UUID, UUID]:
    """Kisa kimligin kapsadigi kayit kimligi araligi (birincil anahtar dizinini kullanir)."""
    return UUID(short + "0" * (32 - SHORT_ID)), UUID(short + "f" * (32 - SHORT_ID))


def parse_path(item: str) -> str | None:
    """/is/<ad>-<ilce>-<il>-<kisa-id> adresinden kisa kimlik; uymuyorsa None."""
    m = _SLUG_PATH.match(item)
    return m.group(1) if m else None


def is_business(attrs: dict | None) -> bool:
    return (attrs or {}).get("kind") == BUSINESS


def indexable(attrs: dict | None) -> bool:
    """Dizine acilir mi. Isletme/rol sayfasi: ozel nitelikli degil, sahibi onay vermis (onaysiz eski sayfa: hayir).
    Ilan/talep: arama maddesi olan sartlarla yayinlanmis (search_terms) ve turu aramaya kapali degil."""
    a = attrs or {}
    if a.get("unlisted"):
        return False
    if is_business(a):
        return a.get("search") is True
    return listing_indexable(a)


def listing_indexable(a: dict) -> bool:
    from app import catalog  # dongusel ice aktarmayi onler

    if not a.get("search_terms") or a.get("search") is False:   # sahibi kapattiysa kapali
        return False
    policy = catalog.search_policy(a.get("type"))
    return policy == "default" or policy == "consent" and a.get("search") is True


def place_of(a: dict) -> dict:
    """Kaydin il/ilce duzeyindeki yeri: isletmede place, ilan/talepte area."""
    return (a.get("place") if is_business(a) else a.get("area")) or {}


def path_for(listing_id: UUID | str, name: str | None, attrs: dict | None) -> str:
    """Kaydin adresi. Aramaya acik kayit: /is/<ad>-<ilce>-<il>-<kisa-id>; isletme sayfasi her zaman (ozel nitelikli
    degilse); diger kayitlar /is/<kimlik>."""
    a = attrs or {}
    if a.get("unlisted") or not (is_business(a) or listing_indexable(a)):
        return f"/is/{listing_id}"
    p = place_of(a)
    slug = slugify(name or a.get("title"), p.get("district"), p.get("city"))
    return f"/is/{slug + '-' if slug else ''}{short_id(listing_id)}"


def url_for(listing_id: UUID | str, name: str | None, attrs: dict | None) -> str:
    return base() + path_for(listing_id, name, attrs)


def _cut(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0].rstrip(",;·-") + "…"


def title(x: dict) -> str:
    """Sahibin onayladigi arama basligi; yoksa "Selin Kuaför – Kuaför, İlkadım/Samsun" (site adi ayrica eklenir)."""
    if own := (x.get("schema") or {}).get("title"):
        return own
    biz = x.get("business") or {}
    p = biz.get("place") or {}
    where = "/".join(v for v in (p.get("district"), p.get("city")) if v)
    name = _upper_first(x["title"])
    what = biz.get("type_label")
    if not what or what == OTHER_LABEL:   # "Diger" aramada bir sey anlatmaz: ilk sunulan is
        what = next((o.get("name") for o in biz.get("offerings") or [] if o.get("name")), None)
    if what and fold(what) in fold(name):   # "Nail art – Nail art" tekrari olmasin
        what = None
    tail = ", ".join(v for v in (what, where) if v)
    return _cut(f"{name} – {tail}" if tail else name, TITLE_MAX)


OTHER_LABEL = "Diğer"   # booking.OTHER_LABEL (dongusel import olmasin diye burada)


def _upper_first(s: str) -> str:
    """Basligin ilk harfi buyuk (Turkce: i -> İ); sahibin yazdigi geri kalan aynen kalir."""
    s = " ".join(str(s).split())
    if not s or not s[0].islower():
        return s
    return ("İ" if s[0] == "i" else "I" if s[0] == "ı" else s[0].upper()) + s[1:]


def description(x: dict) -> str:
    """Sahibin onayladigi arama aciklamasi; yoksa onayli alanlardan: tanitim ya da sunulanlar, saatler, yetenekler."""
    if own := (x.get("schema") or {}).get("description"):
        return own
    biz = x.get("business") or {}
    p = biz.get("place") or {}
    where = ", ".join(v for v in (p.get("district"), p.get("city")) if v)
    offers = [o.get("name") for o in biz.get("offerings") or [] if o.get("name")]
    caps = biz.get("capabilities") or []
    can = [w for c, w in (("booking", "online randevu"), ("order", "sipariş"), ("rental", "kiralama"),
                          ("quote", "mesaj" if "quote" in (biz.get("closed") or []) else "teklif isteği")) if c in caps]
    parts = [
        f"{x['title']}{' (' + where + ')' if where else ''}",
        biz.get("intro") or (", ".join(offers[:4]) if offers else None),
        f"{biz['days_text']} {biz.get('open')}-{biz.get('close')}" if biz.get("days_text") and biz.get("open") else None,
        ("Sayfadan " + ", ".join(can) + ".") if can else None,
    ]
    return _cut(". ".join(s.rstrip(".") for s in parts[:3] if s) + ". " + (parts[3] or ""), DESC_MAX)


def photos(x: dict) -> list[dict]:
    """Kaydin resimleri (ilki kapak); isletmede kapak, logo ve sunduklarinin gorselleri."""
    if x.get("photos"):
        return [{"src": images.path(p), "alt": x.get("title") or ""} for p in x["photos"]]
    biz = x.get("business") or {}
    pics = pictures(x["title"], biz)
    all_ = [pics.get("cover"), pics.get("logo"), *(offer_picture(x["title"], biz, o) for o in biz.get("offerings") or [])]
    return list({p["src"]: p for p in reversed(all_) if p}.values())[::-1]     # ayni gorsel bir kez


def photo_urls(x: dict) -> list[str]:
    return [base() + p["src"] for p in photos(x)]


# Gorselin adi ve aciklamasi (13.13): yalniz sahibinin sayfasinda yazdiklarindan kurulur. Resmin icerigine bakilmaz;
# aciklama resmin sayfada neyin resmi oldugunu soyler, sozcuk yigmaz.
ALT_MAX = 120


def _picture(image_id: str, slug: str, alt: str) -> dict:
    return {"src": images.path(image_id, slug), "alt": _cut(alt, ALT_MAX)}


def pictures(name: str, biz: dict) -> dict[str, dict]:
    """Sayfanin kapagi ve logosu: {"cover": {"src", "alt"}, "logo": ...}; yuklenmemis olan yok."""
    im, p = biz.get("images") or {}, biz.get("place") or {}
    kind = biz.get("type_label")
    if not kind or kind == OTHER_LABEL or fold(kind) in fold(name):   # "Nail art, Nail art" tekrari olmasin
        kind = None
    alt = {"cover": ", ".join(v for v in (name, kind, _where(p)) if v), "logo": f"{name} logosu"}
    slug = {"cover": slugify(name, kind, p.get("district"), p.get("city")), "logo": slugify(name, "logo")}
    return {k: _picture(im[k], slug[k], alt[k]) for k in ("cover", "logo") if im.get(k)}


def offer_picture(name: str, biz: dict, offer: dict) -> dict | None:
    """Kalemin gorseli: "Protez tırnak, Selin Nail Art, İlkadım/Samsun"."""
    if not offer.get("photo"):
        return None
    # Ayni gorsel iki kalemde kullanildiysa adresi tek kalir (ilk kalemin adiyla); aciklamasi kalemin kendisinindir
    first = next((o for o in biz.get("offerings") or [] if o.get("photo") == offer["photo"]), offer)
    p = biz.get("place") or {}
    return _picture(offer["photo"], slugify(first.get("name"), name, p.get("district"), p.get("city")),
                    ", ".join(v for v in (offer.get("name"), name, _where(p)) if v))


def _where(p: dict) -> str:
    return "/".join(v for v in (p.get("district"), p.get("city")) if v)


def listing_title(x: dict) -> str:
    """Ilan/talep basligi: "2+1 daire – Satılık, Atakum/Samsun". Baslik sahibinin onayladigi kayit adidir."""
    from app import catalog

    what = (catalog.get(x.get("type")) or None)
    side = "İlan" if x.get("side") == "supply" else "Talep"
    kind = side if not what else f"{side} · {what.label}"
    if pr := x.get("product"):         # "Kadın tişört – Satılık giyim, Samsun"
        act = pr.get("act") or side
        kind = f"{act} {lower_tr(what.label)}" if what and fold(what.label) not in fold(x["title"]) else act
        kind = None if fold(act) in fold(x["title"]) else kind      # "Satılık gömlek – Satılık" tekrari olmasin
    tail = ", ".join(v for v in (kind, _where(x.get("area") or {})) if v)
    return _cut(f"{_upper_first(x['title'])} – {tail}", TITLE_MAX)


def _price(x: dict) -> str | None:
    """Satanin yazdigi tutar ("450 TL"); "Fiyatı sonra konuşalım" tutar degildir."""
    from app import actions

    if x.get("side") != "supply":
        return None
    if pr := x.get("product"):
        p = pr.get("price") or {}
        return p.get("value") if p.get("amount") else None
    q = actions.money_question(x.get("kind")) or {}
    label = q.get("short") or q.get("label")
    got = next((str(f["value"]) for f in x.get("fields") or [] if label and f["label"] == label), "")
    return got if any(c.isdigit() for c in got) else None


def listing_description(x: dict) -> str:
    """Sahibinin onayladigi metin varsa o; yoksa "karsi tarafa gider" isaretledigi bilgiler. Kimlik ve iletisim zaten yok."""
    if own := x.get("text"):
        out = " · ".join(v for v in (_price(x), own) if v)     # metin tutari yazmaz, aramada one gecer
        # Kisa metin tek basina ilani anlatmaz: metinde gecmeyen bilgiler sigdigi kadar eklenir
        rest: list[str] = []
        for f in x.get("fields") or []:
            row, said = f"{f['label']}: {f['value']}", fold(out)
            if str(f["value"]) not in out and not all(w in said for w in fold(str(f["value"])).split()) \
                    and len(" · ".join([out, *rest, row])) <= DESC_MAX:
                rest.append(row)
        if rest:
            out = f"{out.rstrip('.')}. {' · '.join(rest)}"
        return _cut(out, DESC_MAX)
    facts = " · ".join(f"{f['label']}: {f['value']}" for f in (x.get("fields") or [])[:5])
    where = _where(x.get("area") or {})
    head = f"{_upper_first(x['title'])}{' (' + where + ')' if where else ''}"
    act = "İlgileniyorsan sahibine haber ver." if x.get("side") == "supply" else "Sağlayabiliyorsan teklifini ilet."
    return _cut(". ".join(v for v in (head, facts) if v) + ". " + act, DESC_MAX)


def listing_json_ld(x: dict) -> str:
    """Ilan: Offer, talep: Demand (schema.org). Fiyat yalniz sahibinin yazdigi tutar alanindan; uydurulmaz."""
    from app import catalog

    p = x.get("area") or {}
    t = catalog.get(x.get("type"))
    item = {"@type": "Product" if x.get("side") == "supply" else "Thing", "name": x["title"]}
    if t:
        item["category"] = t.label
    if pics := photo_urls(x):
        item["image"] = pics
    if x.get("gtin"):                       # barkod: ayni urunu baska sitelerdekiyle eslestirir
        item["gtin"] = x["gtin"]
    data = {"@context": "https://schema.org", "@type": "Offer" if x.get("side") == "supply" else "Demand",
            "url": x["url"], "name": x["title"], "itemOffered": item, "description": x.get("text") or listing_description(x)}
    pr = x.get("product") or {}
    if amount := (pr.get("price") or {}).get("amount"):     # urun ilani, fiyati sahibi yazdi: Product + teklif
        desc = data.pop("description")
        data = {"@context": "https://schema.org", **item, "url": x["url"], "description": desc, "offers": {
            "@type": "Offer", "url": x["url"], "price": amount, "priceCurrency": "TRY", "availability": "https://schema.org/InStock",
            **({"itemCondition": "https://schema.org/" + pr["condition"]} if pr.get("condition") else {}),
            **({"priceValidUntil": x["until"][:10]} if x.get("until") else {})}}
        return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    if x.get("until"):
        data["availabilityEnds"] = x["until"]
    if p.get("city"):
        data["areaServed"] = {"@type": "AdministrativeArea", "name": ", ".join(v for v in (p.get("district"), p["city"]) if v)}
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def _hours(biz: dict) -> list[dict]:
    days = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}
    h = biz.get("hours") or {}
    if not h.get("days") or not h.get("open"):
        return []
    return [{"@type": "OpeningHoursSpecification", "dayOfWeek": [days[d] for d in h["days"] if d in days],
             "opens": h["open"], "closes": h["close"]}]


def schema_type(attrs: dict) -> str:
    """schema.org alt tipi turun kaydindan (catalog `schema_org`, 051): once tur, sonra ustleri; hicbirinde
    yoksa LocalBusiness. Sektor -> tip tablosu kodda degil, sozluktedir."""
    from app import catalog

    for k in [attrs.get("type"), *(attrs.get("type_path") or []), attrs.get("trade")]:
        for key in catalog.path(k) if isinstance(k, str) else ():
            t = catalog.get(key)
            if t and t.schema_org:
                return t.schema_org
    return "LocalBusiness"


def schema(attrs: dict) -> dict:
    """public_listing'e eklenen, JSON-LD icin gereken ham alanlar (tur ve calisma saatleri)."""
    from app import catalog

    sx = attrs.get("seo") or {}
    return {"type": schema_type(attrs), "hours": attrs.get("hours"), "key": attrs.get("type") if catalog.get(attrs.get("type")) else None,
            **({"title": sx["title"]} if sx.get("title") else {}),
            **({"description": sx["description"]} if sx.get("description") else {})}


def json_ld(x: dict) -> str:
    """LocalBusiness (alt tipi turden). Telefon ve acik adres yalniz sahibi sayfasinda actiysa; e-posta ve kisi adi yok."""
    biz = x.get("business") or {}
    ct = biz.get("contact") or {}
    pics = pictures(x["title"], biz)
    sc = x.get("schema") or {}
    p = biz.get("place") or {}
    d: dict = {
        "@context": "https://schema.org", "@type": sc.get("type") or "LocalBusiness", "name": x["title"], "url": x["url"],
        "address": {"@type": "PostalAddress", "addressCountry": "TR",
                    **({"addressRegion": p["city"]} if p.get("city") else {}),
                    **({"addressLocality": p["district"]} if p.get("district") else {}),
                    **({"streetAddress": ct["address"]} if ct.get("address") else {})},
        **({"telephone": ct["phone"]} if ct.get("phone") else {}),
        **({k: base() + pics[v]["src"] for k, v in (("image", "cover"), ("logo", "logo")) if pics.get(v)}),
    }
    if p.get("district") or p.get("city"):
        d["areaServed"] = {"@type": "AdministrativeArea", "name": ", ".join(v for v in (p.get("district"), p.get("city")) if v)}
    if biz.get("intro"):
        d["description"] = biz["intro"]
    if hs := _hours(sc):
        d["openingHoursSpecification"] = hs
    offers = []
    for o in (biz.get("offerings") or [])[:30]:
        if not o.get("name"):
            continue
        item: dict = {"@type": "Offer", "itemOffered": {"@type": "Service", "name": o["name"]}}
        if pic := offer_picture(x["title"], biz, o):
            item["itemOffered"]["image"] = {"@type": "ImageObject", "contentUrl": base() + pic["src"], "url": base() + pic["src"],
                                            "caption": pic["alt"]}
        if isinstance(o.get("price_try"), int | float) and o["price_try"] > 0:   # yalniz isletmenin yazdigi fiyat
            item.update({"price": o["price_try"], "priceCurrency": "TRY"})
        offers.append(item)
    if offers:
        d["makesOffer"] = offers
    rv = x.get("reviews") or {}
    if (rv.get("count") or 0) >= MIN_REVIEWS:
        d["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": round(float(rv["avg"]), 1),
                                "reviewCount": rv["count"], "bestRating": 5, "worstRating": 1}
    # </script> kacisi: JSON icinde "<" hic gecmez
    return json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")


# --- Arama basligi ve aciklamasi: model onerir, sahibi onaylar, cekirdek denetler (13.13) -------------------
TITLE_MIN, DESC_MIN = 10, 40
LINKISH = re.compile(r"https?:|www\.|\b[\w-]+\.(?:com|net|org|tr|io|app)\b|@", re.IGNORECASE)
_PRICE = re.compile(r"₺|\$|€|\b\d[\d.,]*\s*(?:tl|try|lira|bin)\b|\bfiyat\w*\s*:?\s*\d", re.IGNORECASE)


def check_text(v: str, *, low: int, high: int, what: str) -> str:
    """Arama metni: tek satir, uzunluk sinirli; telefon, e-posta, baglanti, fiyat ve ozel nitelikli bilgi yok."""
    from app.cards.schema import _check_text
    from app.llm.redact import has_sensitive, redact

    v = " ".join(str(v).split())
    if not low <= len(v) <= high:
        raise ValueError(f"{what} {low}-{high} karakter olmalı")
    _check_text(v)
    if redact(v) != v or LINKISH.search(v):
        raise ValueError(f"{what} telefon, e-posta veya bağlantı içeremez")
    if _PRICE.search(v):
        raise ValueError(f"{what} fiyat içeremez; fiyatı sayfadaki listeye yaz")
    if has_sensitive(v):
        raise ValueError(f"{what} özel nitelikli bilgi içeremez")
    return v


def check_title(v: str) -> str:
    return check_text(v, low=TITLE_MIN, high=TITLE_MAX, what="Arama başlığı")


def check_description(v: str) -> str:
    return check_text(v, low=DESC_MIN, high=DESC_MAX, what="Arama açıklaması")


def suggestion_context(name: str, type_label: str | None, place: dict, offerings: list[str], capabilities: list[str],
                       hours: str | None, intro: str | None) -> dict:
    """Modele giden yalniz sahibin sayfada onayladigi, herkese acik alanlar (kimlik, iletisim, fiyat yok)."""
    can = {"booking": "online randevu", "order": "sipariş", "rental": "kiralama", "quote": "mesaj / teklif isteği"}
    return {"ad": name, "tur": type_label, "il": place.get("city"), "ilce": place.get("district"),
            "mahalle": place.get("neighborhood"), "sunulanlar": offerings[:12],
            "yapilabilenler": [can[c] for c in capabilities if c in can], "saatler": hours,
            "tanitim": (intro or "")[:300] or None}


def rule_text(ctx: dict) -> dict:
    """Model yoksa ya da onerisi denetimden gecmezse: kuralla baslik ve aciklama."""
    x = {"title": ctx["ad"], "business": {
        "type_label": ctx.get("tur"), "place": {"city": ctx.get("il"), "district": ctx.get("ilce")},
        "intro": ctx.get("tanitim"), "offerings": [{"name": n} for n in ctx.get("sunulanlar") or []],
        "capabilities": [k for k, w in (("booking", "online randevu"), ("order", "sipariş"), ("rental", "kiralama"),
                                        ("quote", "mesaj / teklif isteği")) if w in (ctx.get("yapilabilenler") or [])]}}
    return {"title": title(x), "description": description(x), "by": "rule"}
