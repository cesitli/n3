"""Satici bilgisi ve urun ilanindan satis (Anayasa 7.21, 13.16 d; db/migrations/114_seller_orders.sql).

- Satici bilgisi hesabindir (kisi ya da kurum): unvan, vergi, iletisim. Guven yoneticisi dogrulamadan hicbir ilan
  satisa acilmaz.
- Para sitenin sanal POS'una gelir (app/deals.py). Bu yuzden bugun yalniz POS'un sahibi olan sirketin kendi hesabi
  satar; baska saticinin payini odeme kurulusunun pazaryeri hizmeti dagitir, o acilinca closed() genisler (7.1).
- Ilanin siparis ayari isin `constraints.order` alanindadir:
    {"on": true, "stock": 3, "delivery": [{"kind": "cargo", "fee_try": 90}], "ship_days": 3, "exempt": null}
  Yayindaki kayda 012'nin bicimiyle yazilir (attributes.order); kalemin adi ve fiyati ilanin kendisinden gelir.
Hangi teslim sekli, hangi istisna oldugu veridir (delivery_kind, return_exempt); burada tur ya da sektor adi yazmaz.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import deals, legal
from app.agent import orders
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.config import get_settings
from app.lexicon import lower_tr

PRICE_MAX = 10_000_000
EXPLAIN = {
    "title": "Unvanını vergi levhasındaki gibi yaz.", "tax_office": "Vergi dairesini yaz.",
}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SellerIn(_In):
    title: Annotated[str, Field(min_length=3, max_length=160)]
    tax_office: Annotated[str, Field(min_length=2, max_length=60)]
    tax_no: Annotated[str, Field(max_length=20)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    address: Annotated[str, Field(min_length=1, max_length=300)]
    city: Annotated[str, Field(min_length=2, max_length=40)]
    district: Annotated[str, Field(min_length=2, max_length=60)]
    consent: Literal[True]


class ShipIn(_In):
    kind: Annotated[str, Field(min_length=1, max_length=40)]
    fee_try: Annotated[int, Field(ge=0, le=100_000)] = 0


class OrderSetupIn(_In):
    on: bool
    stock: Annotated[int, Field(ge=0, le=100_000)] | None = None      # yoksa sinirsiz
    delivery: Annotated[list[ShipIn], Field(max_length=6)] = []
    ship_days: Annotated[int, Field(ge=0, le=30)] = 3                 # yasal ust sinir 30 gun
    exempt: Annotated[str, Field(max_length=40)] | None = None


def _text(v: str, key: str) -> str:
    v = " ".join(v.split())
    try:
        _check_text(v)
    except ValueError as e:
        raise FlowError(EXPLAIN.get(key, "Bilgide bağlantı olamaz."), 422) from e
    if not v:
        raise FlowError(EXPLAIN.get(key, "Eksik bilgi var."), 422)
    return v


def _phone(v: str) -> str:
    """Isletme telefonu sabit hat da olabilir: +90 ve 10 hane."""
    d = re.sub(r"\D", "", v)
    d = d[2:] if len(d) == 12 and d.startswith("90") else d[1:] if len(d) == 11 and d.startswith("0") else d
    if not re.fullmatch(r"[2-58][0-9]{9}", d):
        raise FlowError("Telefon numarası hatalı. Alan koduyla yaz (örn: 0362 111 22 33).", 422)
    return "+90" + d


async def view(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Hesabin kendi satici bilgisi: yururlukteki, onay bekleyen ve durumu."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT live, draft, status, reason FROM core.sellers WHERE owner_id = %s", (owner_id,))
            r = await cur.fetchone()
    except errors.UndefinedTable:      # 114 kurulmamis
        return {"state": "closed", "open": False}
    if r is None:
        return {"state": "none", "open": False}
    return {"state": r["status"], "open": r["live"] is not None, "reason": r["reason"] if r["status"] in ("rejected", "revoked") else None,
            "values": r["draft"] or r["live"], "live_title": (r["live"] or {}).get("title")}


async def save(conn: AsyncConnection, owner_id: UUID, body: SellerIn, *, verified: bool) -> dict:
    from app.tools.registry import PhoneRequired

    if not verified and not get_settings().dev_allow_unverified_l2:
        raise FlowError("Satıcı bilgisi için telefon doğrulaması gerekiyor.", 403) from PhoneRequired("telefon")
    tax = re.sub(r"\D", "", body.tax_no)
    if len(tax) == 11:
        raise FlowError("T.C. kimlik numaranı yazma. Vergi levhandaki 10 haneli vergi kimlik numarasını yaz.", 422)
    cur = await conn.execute("SELECT core.vkn_ok(%s) AS ok", (tax,))
    if not (await cur.fetchone())["ok"]:
        raise FlowError("Vergi kimlik numarası hatalı. Vergi levhandaki 10 haneyi kontrol et.", 422)
    addr = orders.clean_address({"line": body.address, "city": body.city, "district": body.district})
    row = {"title": _text(body.title, "title"), "tax_office": _text(body.tax_office, "tax_office"), "tax_no": tax, "phone": _phone(body.phone),
           "address": addr["line"], "city": addr["city"], "district": addr["district"]}
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.seller_save(%s)", (Jsonb(row),))
    except errors.UndefinedFunction as e:
        raise FlowError("Satıcı bilgisi şu an alınamıyor.", 503) from e
    except errors.InvalidParameterValue as e:
        raise FlowError("Bilgiler kabul edilmedi. Alanları kontrol et.", 422) from e
    return await view(conn, owner_id)


async def closed(conn: AsyncConnection, seller: dict | None) -> str | None:
    """Bu satici su an neden satamiyor (sahibine gosterilir); None: satabilir."""
    if not (seller or {}).get("tax_no"):
        return "Satıcı bilgin onaylanınca satış açılır."
    if seller["tax_no"] != legal.company()["vergi_no"]:
        return ("Kartla gelen para bugün yalnız sitenin kendi şirketinin hesabına geçebiliyor. Başka satıcıya ödeme, "
                "ödeme kuruluşunun pazaryeri hizmeti açılınca başlayacak.")
    return None if await deals.ready(conn) else "Kartla ödeme şu an kapalı. Açılınca bu ilan satışa kendiliğinden açılır."


async def public(conn: AsyncConnection, listing_id: UUID) -> dict | None:
    """Yayindaki ilanin dogrulanmis saticisi. Adresi ve telefonu herkese acik kayda girmez; satin alma karti acilinca
    istenir (deals.view, 13.11)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.seller_public(%s) AS s", (listing_id,))
            return ((await cur.fetchone()) or {}).get("s")
    except errors.UndefinedFunction:   # 114 kurulmamis
        return None


def facts(s: dict) -> dict:
    """Saticinin okunur satirlari: siparis formu ve verilmis siparis ayni satirlari gosterir."""
    from app.agent.booking import phone_text

    where = " / ".join(x for x in (s.get("district"), s.get("city")) if x)
    rows = [("Satıcı", s.get("title")), ("Adres", ", ".join(x for x in (s.get("address"), where) if x)),
            ("Telefon", phone_text(s["phone"]) if s.get("phone") else None),
            ("Vergi", f"{s['tax_office']} · {s['tax_no']}" if s.get("tax_no") else None)]
    return {"title": s.get("title"), "rows": [{"k": k, "v": v} for k, v in rows if v]}


RETURN_DAYS = 14      # cayma suresi (Mesafeli Sozlesmeler Yonetmeligi; siparise 114 yazar)


def terms_rows(t: dict) -> list[dict]:
    """Teslim, cayma ve iade kosullari (yalniz urun ilaninda; isletme sayfasinda gonderim suresi yazilmaz)."""
    if t.get("ship_days") is None:
        return []
    out = [("Kargo", "Ödediğin gün kargoya verilir." if t["ship_days"] == 0 else f"Ödemeden sonra en geç {t['ship_days']} günde kargoya verilir.")]
    if t.get("return_days"):
        out += [("İade", f"Teslimden sonra {t['return_days']} gün içinde gerekçe göstermeden iade edebilirsin." + (f" {t['exempt']}." if t.get("exempt") else "")),
                ("İade kargosu", "Satıcı öder.")]
    else:
        out.append(("İade", f"Bu üründe cayma hakkı yok: {lower_tr(str(t.get('exempt') or ''))}. Kusurlu ya da yanlış ürünü iade edebilirsin."))
    return [{"k": k, "v": v} for k, v in out]


async def exempts(conn: AsyncConnection) -> list[dict]:
    cur = await conn.execute("""SELECT name AS id, attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'return_exempt'
                                 AND status = 'active' ORDER BY (attributes ->> 'sort')::int""")
    return [{"id": r["id"], "label": r["attributes"]["label"], "withdraw": bool(r["attributes"].get("withdraw"))} for r in await cur.fetchall()]


# ---------------------------------------------------------------------------
# Ilanin siparis ayari
# ---------------------------------------------------------------------------
def _price(r: dict) -> int | None:
    """Ilanin tam lira fiyati; yoksa siparis acilamaz (fiyat tahmin edilmez, 17.1)."""
    from app.agent import listing_face

    v = ((listing_face.product(r, []) or {}).get("price") or {}).get("amount")
    return int(v) if v and float(v).is_integer() and 0 < v <= PRICE_MAX else None


def sells(r: dict) -> bool:
    """Bu ilandan siparis alinabilir mi: urun yuzu olan ve kiralik olmayan ilan."""
    from app.agent import listing_face, match

    return bool(listing_face.spec(r)) and listing_face.act_of(r) != match.RENT


def listing_order(r: dict, title: str) -> dict | None:
    """Yayindaki kayda yazilan siparis ayari (012 bicimi + terms)."""
    o = (r["constraints"] or {}).get("order") or {}
    price = _price(r) if o.get("on") and sells(r) else None
    if not price or not o.get("delivery"):
        return None
    return {"items": [{"name": title[:80], "price_try": price, "unit": "adet", **({"stock": o["stock"]} if o.get("stock") is not None else {})}],
            "delivery": [{"kind": d["kind"], **({"fee_try": d["fee_try"]} if d.get("fee_try") else {})} for d in o["delivery"]],
            "terms": {"ship_days": o.get("ship_days", 3), **({"exempt": o["exempt"]} if o.get("exempt") else {})}}


async def keep_stock(conn: AsyncConnection, owner_id: UUID, r: dict, attrs: dict) -> dict:
    """Ilanin baska bir bilgisi degisince kalan adet korunur: onaylanan siparisler yayindaki kayittan duser (012), isin
    ayarindaki sayi sahibinin yazdigi ilk sayidir. Kayit siparis onayi bitene kadar kilitlenir."""
    lid = (r["constraints"] or {}).get("listing_id")
    items = (attrs.get("order") or {}).get("items") or []
    if not lid or not items or "stock" not in items[0]:
        return attrs
    cur = await conn.execute("SELECT attributes #> '{order,items,0,stock}' AS n FROM core.nodes WHERE id = %s AND owner_id = %s FOR UPDATE",
                             (lid, owner_id))
    n = ((await cur.fetchone()) or {}).get("n")
    return attrs if n is None else {**attrs, "order": {**attrs["order"], "items": [{**items[0], "stock": n}]}}


async def setup_view(conn: AsyncConnection, owner_id: UUID, r: dict) -> dict | None:
    """Ilanin sahibine: siparis acik mi, neyi eksik, gelen siparisler. Siparis alinamayacak iste None."""
    if not sells(r):
        return None
    seller = await view(conn, owner_id)
    if seller["state"] == "closed":
        return None
    cur = await conn.execute("SELECT live FROM core.sellers WHERE owner_id = %s", (owner_id,))
    why = await closed(conn, ((await cur.fetchone()) or {}).get("live"))
    o = dict((r["constraints"] or {}).get("order") or {})
    if lid := (r["constraints"] or {}).get("listing_id"):
        cur = await conn.execute("SELECT attributes #> '{order,items,0,stock}' AS n FROM core.nodes WHERE id = %s AND owner_id = %s", (lid, owner_id))
        if o.get("stock") is not None and (n := ((await cur.fetchone()) or {}).get("n")) is not None:
            o["stock"] = n
    kinds = await orders.delivery_kinds(conn)
    return {"on": bool(o.get("on")), "setup": o or None, "price": _price(r), "closed": why, "seller": {k: v for k, v in seller.items() if k != "values"},
            "delivery_kinds": [{"id": k, "label": v["label"]} for k, v in kinds.items()], "exempts": await exempts(conn),
            "orders": await orders.job_orders(conn, owner_id, r["id"])}


async def setup_save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: OrderSetupIn) -> dict:
    from app.agent import match

    r = await match._intent(conn, owner_id, intent_id)
    if not sells(r):
        raise FlowError("Bu ilandan sipariş alınamıyor.", 409)
    old = (r["constraints"] or {}).get("order") or {}
    if body.on:
        if why := match._blocked(r):
            raise FlowError(why, 409)
        if _price(r) is None:
            raise FlowError("Sipariş almak için önce ilana tam lira olarak fiyat yaz.", 409)
        kinds, ex = await orders.delivery_kinds(conn), {e["id"] for e in await exempts(conn)}
        if not body.delivery:
            raise FlowError("En az bir teslim şekli seç.", 422)
        if len({d.kind for d in body.delivery}) != len(body.delivery) or any(d.kind not in kinds for d in body.delivery) \
           or (body.exempt and body.exempt not in ex):
            raise FlowError("Bu seçenek artık yok. Sayfayı yenile.", 409)
        put = body.model_dump()
    else:
        put = {**old, "on": False}
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb({"order": put}), intent_id, owner_id))
    await match._event(conn, owner_id, intent_id, "order_setup", {"on": body.on})
    if not await match.refresh_listing(conn, owner_id, intent_id, stock=body.on) and (lid := (r["constraints"] or {}).get("listing_id")):
        # Yayinda degil: eski kayittaki kalan adet, sahibinin simdi yazdigi sayinin onune gecmesin
        await conn.execute("UPDATE core.nodes SET attributes = attributes - 'order' WHERE id = %s AND owner_id = %s", (lid, owner_id))
    r["constraints"] = {**(r["constraints"] or {}), "order": put}
    return await setup_view(conn, owner_id, r)


def check_choice(attrs: dict, choice: dict[str, str]) -> list[dict]:
    """Alicinin secimi ilanin kendi seceneklerinden; her secenek icin bir deger gerekir."""
    out = []
    for o in ((attrs.get("product") or {}).get("options") or []):
        v = o["values"][0] if len(o["values"]) == 1 else choice.get(o["id"])
        if v not in o["values"]:
            raise FlowError(f"{o['label']} seç.", 422)
        out.append({"label": o["label"], "value": v})
    return out
