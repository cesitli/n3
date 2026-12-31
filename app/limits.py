"""Meslek kisitlari (107, meslek kanunlari): kanunun ucret duyurusunu, reklami ve musteri yonlendirmeyi kisitladigi mesleklerde
kapali yuzeyler.

Hangi turde neyin kapali oldugu katalogdadir (type.closed, ustten miras; app/catalog.py closed_in): kodda meslek adi yoktur,
yeni bir meslek yalniz kaydina `closed` yazilarak ya da kisitli bir ust ture baglanarak bu kurallara girer. Ustunun kapattigi
bir yuzey o meslekte serbestse kaydina `open` yazilir (131): diyetisyen soran kisiye ozel teklif verir, hekim vermez.

  quote    teklif toplanmaz, ilan ve talep yayinlanmaz: is, sayfalari listeler; kisi birini secip randevu ister ya da yazar
  price    sayfada fiyat, indirim, kapora ve kampanya olmaz
  sponsor  sponsorlu yer ve tanitim satilmaz, isine sponsorlu kayit gosterilmez
  review   puan ve yorum alinmaz, gosterilmez
  fee      platform bu meslekten yayin ucreti almaz

Sponsorlu yer, tanitim, kampanya ve yorum veritabaninda da durdurulur (core.type_closed tetikleyicileri).
"""
from __future__ import annotations

import re
from uuid import UUID

from psycopg import AsyncConnection, errors

from app import catalog
from app.places.trades import by_key, trade_for

NO_SPONSOR = "Bu meslekte sponsorlu yer kapalı."
NO_PRICE = "Bu meslekte fiyat ve indirim yazılamaz."
_MONEY = re.compile(r"₺|\b\d[\d.,]*\s*(?:tl|try|lira)\b|%\s*\d|\byüzde\s+\d|\b\d+\s*(?:indirim|iskonto)|\b(?:indirim|kampanya|ücretsiz|bedava)", re.IGNORECASE)


def of_type(key: str | None) -> dict | None:
    """Formun ve ekranlarin bildigi kisit: {"closed", "why", "license"}; kisit ve sicil istegi yoksa None."""
    closed, lic = catalog.closed_in(key), catalog.license_for(key)
    if not closed and not lic:
        return None
    return {"closed": [x for x in catalog.CLOSABLE if x in closed], **({"why": w} if (w := catalog.closed_why(key)) else {}),
            **({"license": lic} if lic else {})}


def job_type(r: dict) -> catalog.Type | None:
    """Isin turu, bellekten (model ve veritabani yok): secilen tur, yoksa talep metninden."""
    from app.places.search import intent_text

    c = r.get("constraints") or {}
    return next((t for k in (c.get("type"), c.get("trade")) if (t := by_key(k) if k else None)), None) \
        or trade_for(intent_text(r), c.get("route") or r.get("kind"))


def job_closed(r: dict) -> frozenset[str]:
    t = job_type(r)
    return catalog.closed_in(t.key) if t else frozenset()


def no_quotes(r: dict) -> dict | None:
    """Bu iste teklif toplanmiyorsa ekranda onun yerine soylenen: {"title", "text"}. Teklif ve ilan islemleri disinda None."""
    from app import actions

    kind = (r.get("constraints") or {}).get("route") or r.get("kind")
    if actions.is_setup(kind) or actions.solo(kind) or "quote" not in job_closed(r):
        return None
    name = job_type(r).label
    if actions.is_listing(kind):
        return {"title": "Bu meslekte ilan yayınlanmaz", "text": f"{name} için ilan yerine sayfa açılır: sayfanda konuların ve randevu saatlerin görünür."}
    return {"title": "Sayfasından randevu iste", "text": f"{name} için teklif toplamıyoruz, fiyat karşılaştırmıyoruz; mesleğin kuralları buna izin "
                                                         "vermiyor. Sayfası olanlardan birini seçip randevu isteyebilir ya da mesaj bırakabilirsin."}


def counterpart_type(kind: str) -> str | None:
    """Modelin kurdugu islemin karsi tarafi kisitli bir meslekse ("avukatlardan") o tur."""
    from app import actions

    a = actions.get(kind)
    t = trade_for(a.counterpart) if a and a.counterpart else None
    return t.key if t and catalog.closed_in(t.key) else None


def quoteless(text: str) -> str | None:
    """Metindeki meslekte teklif toplanmiyorsa adi: sohbet modeli teklif ya da fiyat sozu vermesin diye bilir."""
    t = trade_for(text)
    return t.label if t and "quote" in catalog.closed_in(t.key) else None


def find_type(name: str, items: list[str]) -> str | None:
    """Turu bos birakilmis sayfanin adi ya da sunduklari kisitli (ya da belgesi dogrulanmadan yayinlanamayan) bir meslegi soyluyorsa o tur:
    "Diğer" secmek kisiti kaldirmaz."""
    said = f" {catalog.fold(name)}"
    return next((t.key for x in (name, *items) for t in catalog.matches(x)[:1] if catalog.closed_in(t.key)), None) \
        or next((t.key for t in catalog.current().types.values() if t.license.get("check") and any(f" {w}" in said for w in t.name_words)), None)


def money_text(*texts: str | None) -> str | None:
    """Fiyat ya da indirim soyleyen ilk metin."""
    return next((t for t in texts if t and _MONEY.search(t)), None)


def without_prices(attrs: dict) -> dict:
    """Yayindaki kaydin fiyatsiz hali: kisit sonradan konduysa sayfada eskiden yazilmis fiyat da gorunmez."""
    if "price" not in catalog.closed_in(attrs.get("type")):
        return attrs
    drop = {"price_try", "prices", "rates", "deposit", "fee_try"}

    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if k not in drop}
        return [clean(x) for x in v] if isinstance(v, list) else v

    return {**attrs, **{k: clean(attrs[k]) for k in ("offerings", "booking", "order", "rental") if k in attrs}}


async def of_node(conn: AsyncConnection, node_id: UUID | str) -> frozenset[str]:
    """Yayindaki kaydin ya da rehberdeki isletmenin kapali yuzeyleri. 107 kurulmadiysa bos."""
    try:
        async with conn.transaction():
            r = await (await conn.execute("SELECT core.listing_closed(%s) AS c", (node_id,))).fetchone()
    except errors.UndefinedFunction:
        return frozenset()
    return frozenset(r["c"] or ())
