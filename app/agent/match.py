"""Rizayla gorunurluk ve platform onerileri.

- Kullanici bir isini, o rol icin sartlari bir kez onaylayarak, ilgili kullanicilara gorunur yapar.
  Gorunen kayit: kullaniciya ait `listing` dugumu (visibility='public'); yalniz baslik, rol adi,
  nesne/eylem/ihtiyac, "karsi tarafa gider" isaretli cevaplar ve sahibinin ekledigi resimler (photos.py). Kimlik ve iletisim bilgisi yok.
- Oneriler: diger kullanicilarin gorunur kayitlari; once karsi taraf (satana alici, arayana sunan).
- Iletisim karsilikli onayla: ilgilenen kendi numarasini birakir, numara yalniz kayit sahibine gider
  (core.express_interest). Kayit sahibi isterse sitedeki konusmadan doner (147).
- Ozel nitelikli is (sensitive_flag) gorunur yapilamaz (13.7); oneri almak serbesttir (sorgu iceride kalir).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions, catalog, fees, licenses, limits, promos, seo, shares, sponsor
from app.agent import bidding, counterparts, photos, sellers, typeplaces
from app.agent.flow import FlowError
from app.agent.roles import display
from app.catalog import fetch as fetch_type
from app.catalog import local_trade
from app.config import get_settings
from app.llm.redact import redact
from app.places import areas as tr_areas
from app.places import ask as ask_place
from app.places import guide
from app.places import search as places
from app.places.tr import IL, fold, is_mobile, phone_e164

log = logging.getLogger("n3.match")

TERMS_VERSION = "g4"  # g2: eklenen resimler de gorunur (093); g3: arama motorlarinda da; g4: onaylanan ilan metni de. Fiyat hep gorunurdu ("isaretli bilgiler"); adi sonradan acikca yazildi, kapsam degismedi
VISIBLE_DAYS = 14
MAX_FIELDS = 24    # turun ve ustlerinin alanlari + yalniz ilanda sorulanlar + yer + tutar: verilen cevap ilandan dusmez
OPEN_PHASES = ("pick_providers", "awaiting_quotes")
_CLOSED = ("closed", "failed", "expired", "cancelled")

TERMS = [
    "Bu rolündeki işlerinden görünür yapmayı seçtiklerin, aynı konuyla ilgilenen platform kullanıcılarına gösterilir.",
    ("Görünen: başlık, yazdığın fiyat, eklediğin resimler, onayladığın metin, “karşı tarafa gider” işaretli diğer "
     "bilgiler ve rolünün adı. Adın, telefonun ve diğer işlerin görünmez. Resimlerin konum ve cihaz bilgisi silinir."),
    ("Yayındaki kaydın Google ve diğer arama motorlarında da görünür: başlığı, fiyatı, resimleri, metni, işaretli "
     "bilgiler ve il/ilçe. Adın, telefonun ve açık adresin orada da görünmez; kaydı kapatınca aramadan da çekilir."),
    f"Görünürlük en çok {VISIBLE_DAYS} gün sürer; istediğin an kapatırsın, iş kapanınca kendiliğinden kalkar.",
    "İlgilenen kişi sana kendi numarasıyla not bırakır. Dönüp dönmemek senin kararın.",
    "Sağlık, siyasi görev, dernek gibi özel nitelikli bilgiler ve çocuklara ait bilgiler görünür yapılmaz.",
]

# Konu anahtari: fiil ve dolgu sozcukleri atilir ("arabami satmak istiyorum" -> "arabami").
_FILLER = set("""
istiyorum istiyoruz istiyor isterim almak satmak kiralamak kiralama satin satis alim aliyorum satiyorum ariyorum
ariyoruz arayan lazim gerek gerekiyor gerekli icin bir ve ile veya bu su o benim bana bize yaptirmak yapmak yaptirma
etmek olarak acil yeni ikinci el alacagim satacagim kiralayacagim bulmak ihtiyacim ihtiyac var en cok iyi uygun
fiyat fiyatli tane adet hemen bugun yarin hafta ay sonu olan olsun da de mi ki
""".split())  # noqa: SIM905
_TR = str.maketrans("çğıöşüâîûÇĞİÖŞÜ", "cgiosuaiuCGIOSU")


def topic(text: str) -> str:
    words = [w for w in "".join(ch if ch.isalnum() else " " for ch in (text or "").replace("İ", "i").replace("I", "ı").lower()).split()
             if w.translate(_TR) not in _FILLER and len(w) > 1]
    return " ".join(words)[:120]


def _topic_of(r: dict) -> str:
    m = (r["constraints"] or {}).get("matrix") or {}
    return topic(m.get("object") or "") or topic(_object(r)) or topic(_first(r)) or _first(r)


def side_of(kind: str, action: str | None = None) -> str:
    """Kayit arz mi talep mi: satan/sunan 'supply', arayan/alan 'demand'. Eylemin sozcukleri islem sozlugunden (side_words)."""
    if actions.is_listing(kind):
        return "supply"
    return actions.side_from(action) or "demand"


def job_side(r: dict) -> str:
    """Isin oneri aramasindaki tarafi: sayfa kuran da sunandir (ona rakibi degil, arayan gosterilir)."""
    c = r["constraints"] or {}
    return "supply" if actions.is_setup(c.get("route") or r["kind"]) else side_of(r["kind"], (c.get("matrix") or {}).get("action"))


async def _intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    cur = await conn.execute(
        """SELECT i.id, i.kind, i.phase, i.state, i.role_edge_id, i.constraints, i.goal_summary, i.ttl_expires_at,
                  e.attributes AS role_attrs, r.attributes ->> 'label' AS role_label, r.name AS role_name,
                  coalesce((r.attributes ->> 'sensitive')::boolean, false) AS role_sensitive
             FROM core.intents i
             LEFT JOIN core.edges e ON e.id = i.role_edge_id AND e.owner_id = i.owner_id
             LEFT JOIN core.nodes r ON r.id = e.target_id
            WHERE i.id = %s AND i.owner_id = %s""",
        (intent_id, owner_id),
    )
    r = await cur.fetchone()
    if not r or r["state"] in _CLOSED:
        raise FlowError("iş bulunamadı", 404)
    await fetch_type(conn, (r["constraints"] or {}).get("type"))   # turun kisitlari (107) bellekten okunur
    return {**r, "photos": await photos.ids(conn, intent_id)}


def _first(r: dict) -> str:
    """Kullanicinin ilk cumlesi (maskelenmis). Yalniz konu anahtari icin; ilan basligi degildir."""
    c = r["constraints"] or {}
    return redact((c.get("first_message") or r["goal_summary"] or "").strip())[:120] or "Talep"


def _cap(t: str) -> str:
    return ({"i": "İ", "ı": "I"}.get(t[0]) or t[0].upper()) + t[1:] if t else t


RENT = "Kiralık"      # kiralik ilanin ilk sozcugu (listing_title); boyle ilandan siparis alinmaz (7.21)


def listing_title(kind: str, m: dict, fallback: str) -> str:
    """Ilan basligi isin nesnesinden ve eyleminden kurulur, kullanicinin cumlesinden degil:
    "bisikletimi satip telefon alacagim" -> "Satılık bisiklet". Nesne yoksa cumle (son care)."""
    obj = " ".join(str(m.get("object") or "").split())[:60]
    if not obj:
        return _cap(fallback)
    a = str(m.get("action") or "").lower()
    side = side_of(kind, a)
    if "kiraya" in a or ("kirala" in a and side == "supply"):
        return f"{RENT} {obj}"
    if "kirala" in a:
        return f"Kiralık {obj} aranıyor"
    if side == "supply":
        sells = "sat" in a or kind == "sell_asset" or bool((x := actions.get(kind)) and x.like and "satmak" in fold(x.label))
        return f"Satılık {obj}" if sells else _cap(obj)
    if any(w in a for w in ("tamir", "yaptır", "yaptir", "onar", "bakım", "bakim", "montaj", "temizl", "boya", "taşı", "tasi")):
        return f"{_cap(obj)} için usta aranıyor"
    return f"{_cap(obj)} aranıyor"


# Nesne cumleden anlasilmadiysa ne satildigi sohbette sorulmustur ("Satışa çıkaracağın şey: Mobilya")
_WHAT = ("satisa cikar", "satacagin", "sattigin", "satmak istedigin", "ne satiyorsun", "ne satmak", "ilana koyacagin", "ilanini verecegin",
         "almak istedigin", "ne alacaksin", "ne almak", "yaptirmak istedigin", "ne yaptir", "hangi is", "ihaleye cikar")


def _object(r: dict) -> str:
    """Isin nesnesi: modelin adlandirdigi; yoksa (ya da yalniz islemin adiysa: "açık artırma") sorulup cevaplanan sey."""
    c = r["constraints"] or {}
    obj = " ".join(str((c.get("matrix") or {}).get("object") or "").split())
    a = actions.get(bidding.kind_of(r))
    if obj and not (a and any(fold(obj).startswith(fold(w)) for w in a.words)):
        return obj
    return next((str(x["value"])[:60] for x in c.get("answers") or [] if x.get("shared") and x.get("value")
                 and any(w in fold(str(x.get("label") or "")) for w in _WHAT)), "")


def _title(r: dict) -> str:
    from app.agent import listing_face

    c = r["constraints"] or {}
    if p := listing_face.name(r):      # urun ilani: "Kadın tişört" (13.16)
        return redact(p)[:120]
    return redact(listing_title(r["kind"], {**(c.get("matrix") or {}), "object": _object(r)}, _first(r)))[:120]


def preview(r: dict) -> dict:
    """Gorunur yapilirsa tam olarak ne gorunecek (onaydan once kullaniciya gosterilir)."""
    c = r["constraints"] or {}
    m = c.get("matrix") or {}
    from app.agent import listing_face, listing_text
    from app.agent.jobs import nice_value

    money = (actions.money_question(r["kind"]) or {}).get("id")   # tutar en basta: alan siniri onu kesmesin
    fields = [{"label": a["label"][:80], "value": nice_value(redact(str(a["value"])))[:200]}
              for a in sorted(c.get("answers", []), key=lambda a: a.get("id") != money) if a.get("shared") and not bidding.covered(r, a)][:MAX_FIELDS]
    if bidding.on(r):      # teklif toplayan ilan (140): tutar tek satirda baslangic fiyatidir, gerisi teklif bolumunde
        fields = [*bidding.fields(r), *fields][:MAX_FIELDS]
    return {
        "title": _title(r),
        "role_label": display(r["role_name"] or "personal", r["role_label"]),
        "side": side_of(r["kind"], m.get("action")),
        "kind": r["kind"],
        "topic": _topic_of(r),
        **{k: str(m[k])[:80] for k in ("object", "action", "need") if m.get(k)},
        "fields": fields,
        **({"product": p} if not bidding.kind_of(r) and (p := listing_face.product(r, fields)) else {}),   # urun ilaninin yuzu (13.16)
        **({"text": t} if (t := listing_text.current(r)) else {}),   # yalniz sahibinin onayladigi metin
        **({"photos": r["photos"]} if r.get("photos") else {}),   # ilki kapak (093)
    }


def _blocked(r: dict) -> str | None:
    c = r["constraints"] or {}
    if c.get("sensitive_flag") or r["role_sensitive"]:
        return "Bu iş özel nitelikli bilgi içerdiği için herkese görünür yapılamaz. Rehberinden seçtiğin kişilere sorabilirsin."
    if no := limits.no_quotes(r):      # bu meslekte teklif ve ilan yok (107)
        return no["text"]
    if r["phase"] == "fulfil":
        return "Bu işte biriyle devam ediyorsun; yeniden yayınlamak için önce ondan vazgeç."
    if r["phase"] not in OPEN_PHASES:
        return "Önce özeti onayla; sonra görünür yapabilirsin."
    return None


async def _listing(conn: AsyncConnection, owner_id: UUID, r: dict) -> dict | None:
    lid = (r["constraints"] or {}).get("listing_id")
    if not lid:
        return None
    cur = await conn.execute(
        """SELECT id, status, attributes ->> 'expires_at' AS expires_at, attributes ->> 'search_terms' AS search_terms
             FROM core.nodes WHERE id = %s AND owner_id = %s AND kind = 'listing'""",
        (lid, owner_id),
    )
    n = await cur.fetchone()
    if not n or n["status"] != "active" or datetime.fromisoformat(n["expires_at"]) <= datetime.now(timezone.utc):
        return None
    return n


def _terms_ok(r: dict) -> bool:
    return ((r["role_attrs"] or {}).get("visibility_terms") or {}).get("v") == TERMS_VERSION


async def _accept_terms(conn: AsyncConnection, owner_id: UUID, r: dict, accept: bool) -> None:
    """Gorunurluk sartlari rol basina bir kez onaylanir."""
    if _terms_ok(r):
        return
    if not accept:
        raise FlowError("önce görünürlük şartlarını onayla", 412)
    if r["role_edge_id"]:
        stamp = {"visibility_terms": {"v": TERMS_VERSION, "at": datetime.now(timezone.utc).isoformat()}}
        await conn.execute(
            "UPDATE core.edges SET attributes = attributes || %s WHERE id = %s AND owner_id = %s",
            (Jsonb(stamp), r["role_edge_id"], owner_id))
    await _event(conn, owner_id, r["id"], "visibility_terms_accepted", {"version": TERMS_VERSION, "role": r["role_name"]})


def _area(c: dict) -> dict | None:
    """Isin il/ilce duzeyindeki yeri (mahalle ve acik adres degil): kullanicinin sectigi yer ya da konum cevabi."""
    from app.agent.intents import place_of

    p = c.get("place") or {}
    city, district = p.get("city"), p.get("district")
    if not city and (raw := place_of(c.get("answers") or [])):
        city, district = raw.get("area_id"), raw.get("district")
    if city not in IL.values():
        return None
    return {"city": city, **({"district": d} if (d := tr_areas.canonical_district(city, district)) else {})}


def _listing_attrs(r: dict, pv: dict, search_terms: str | None = None) -> dict:
    """Yayinlanan kaydin alanlari (sure haric). search_terms: kayit arama motorlari maddesini iceren sartlarla
    yayinlandi (g3+); yalniz yeni yayinda yazilir, var olan kaydin degeri korunur (eski kayit kendiliginden acilmaz)."""
    from app.agent.booking import role_ref
    from app.agent.sellers import listing_order
    c = r["constraints"] or {}
    return {**pv, "v": 1, "role_ref": role_ref(r["role_edge_id"]),
            **({"type": c["type"]} if c.get("type") else {}),   # turune gore fiyat (070)
            **({"area": a} if (a := _area(c)) else {}),
            **({"order": o} if not bidding.on(r) and (o := listing_order(r, pv["title"])) else {}),   # ilandan siparis (7.21)
            **bidding.attrs(r),   # sureli teklif toplama (140)
            **({"search_terms": search_terms} if search_terms else {})}


def search_view(r: dict) -> dict:
    """Kaydin Google'da ve paylasim onizlemesinde gorunecegi hali: yayindaki sayfayla ayni kuraldan. Sahibine gosterilir."""
    pv = preview(r)
    x = _listing_attrs(r, pv)
    return {"title": seo.listing_title(x), "description": seo.listing_description(x), "place": x.get("area")}


async def pay_view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Ucret odeme ekrani: ne yayinlanacak, ucreti, sartlar ve son kullanilan fatura bilgisi."""
    r = await _intent(conn, owner_id, intent_id)
    if actions.is_setup(r["kind"]):      # isletme sayfasi: yayin ya da form ucreti (082)
        from app.agent import booking
        return {**await booking.pay_view(conn, owner_id, intent_id), "billing": await _last_billing(conn, owner_id)}
    on = await _listing(conn, owner_id, r) is not None
    return {"on": on, "blocked": _blocked(r), "preview": preview(r), "terms_needed": not _terms_ok(r), "terms": TERMS,
            "role_label": display(r["role_name"] or "personal", r["role_label"]),
            "fee": None if on else await fees.view(conn, r["kind"], intent_id, r["constraints"], VISIBLE_DAYS),
            "billing": await _last_billing(conn, owner_id)}


async def _last_billing(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    cur = await conn.execute("SELECT billing FROM core.payments WHERE owner_id = %s ORDER BY created_at DESC LIMIT 1", (owner_id,))
    r = await cur.fetchone()
    return r["billing"] if r else None


async def prepare_payment(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, accept_terms: bool, expected_kurus: int) -> dict:
    """Ucretin kartla ya da havaleyle odenmesinden once (076): kullanicinin gordugu onizleme ise yazilir, odeme gelince
    cekirdek tam onu yayinlar (core.paid_publish). Donus: core.payment_start'in p_spend'i."""
    r = await _intent(conn, owner_id, intent_id)
    if actions.is_setup(r["kind"]):
        from app.agent import booking
        return await booking.prepare_payment(conn, owner_id, intent_id, accept_terms=accept_terms, expected_kurus=expected_kurus)
    if why := _blocked(r):
        raise FlowError(why, 409)
    if await _listing(conn, owner_id, r):
        raise FlowError("Bu zaten yayında; ücret gerekmez.", 409)
    f = await fees.view(conn, r["kind"], intent_id, r["constraints"], VISIBLE_DAYS)
    fees.check_payable(f, expected_kurus)
    _bid_ready(r)
    await _accept_terms(conn, owner_id, r, accept_terms)
    pv = preview(r)
    snap = {"price_key": f["price_key"], "name": pv["title"],
            "attributes": await sellers.keep_stock(conn, owner_id, r, _listing_attrs(r, pv, TERMS_VERSION)),
            "days": VISIBLE_DAYS}
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb({"on_payment": snap}), intent_id, owner_id))
    return {**await fees.order(conn, f, intent_id, r["constraints"]), "label": f["short"]}


def _bid_ready(r: dict) -> None:
    """Teklif toplanan islemde ilan, baslangic fiyati ve suresi yazilmadan yayinlanmaz."""
    if not bidding.on(r) and actions.bid_spec((r["constraints"] or {}).get("route") or r["kind"]):
        raise FlowError("Önce fiyatı, tekliflerin en az ne kadar değişeceğini ve süreyi yaz.", 409)


async def set_visibility(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, on: bool,
                         accept_terms: bool = False, expected_kurus: int | None = None) -> dict:
    """expected_kurus: kullanicinin ekranda gordugu ucret (ucretli adim varsa); tutar guncel degilse 409."""
    r = await _intent(conn, owner_id, intent_id)
    c = dict(r["constraints"] or {})
    cur_listing = await _listing(conn, owner_id, r)

    if not on:
        if cur_listing:
            await conn.execute("UPDATE core.nodes SET status = 'archived' WHERE id = %s AND owner_id = %s",
                               (cur_listing["id"], owner_id))
            await _event(conn, owner_id, intent_id, "visibility_off", {"listing_id": str(cur_listing["id"])})
            if cur_listing["search_terms"]:   # aramadan cekildi: arama motoru adresi yeniden okur (301/404)
                from app import indexnow
                indexnow.notify([share_url(cur_listing["id"])])
        return {"on": False}

    why = _blocked(r)
    if why:
        raise FlowError(why, 409)
    if not cur_listing:
        _bid_ready(r)
    await _accept_terms(conn, owner_id, r, accept_terms)
    pv = preview(r)
    # Ucretli adim (072) yayindan once, ayni islemde. Yayindaki kaydin guncellenmesi yeni ucret istemez.
    paid_until = None if cur_listing else await fees.settle(conn, r["kind"], intent_id, c, VISIBLE_DAYS, expected_kurus)
    if paid_until and paid_until > r["ttl_expires_at"]:
        # Odenen sure isin kendi omruyle kisalmaz
        await conn.execute("UPDATE core.intents SET ttl_expires_at = %s WHERE id = %s AND owner_id = %s",
                           (paid_until, intent_id, owner_id))
        r = {**r, "ttl_expires_at": paid_until}
    until = min(r["ttl_expires_at"], paid_until or datetime.now(timezone.utc) + timedelta(days=VISIBLE_DAYS))
    if cur_listing and actions.paid_step(r["kind"]):
        until = min(until, datetime.fromisoformat(cur_listing["expires_at"]))
    attrs = {**_listing_attrs(r, pv, cur_listing["search_terms"] if cur_listing else TERMS_VERSION),
             "expires_at": until.isoformat()}
    attrs = await sellers.keep_stock(conn, owner_id, r, attrs)
    if cur_listing:
        await conn.execute(
            "UPDATE core.nodes SET name = %s, attributes = %s WHERE id = %s AND owner_id = %s",
            (pv["title"], Jsonb(attrs), cur_listing["id"], owner_id))
        lid = cur_listing["id"]
    else:
        cur = await conn.execute(
            """INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
               VALUES (%s,'listing',%s,'public','active','user',%s) RETURNING id""",
            (owner_id, pv["title"], Jsonb(attrs)))
        lid = (await cur.fetchone())["id"]
        c["listing_id"] = str(lid)
        c.pop("on_payment", None)
        await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent_id))
        if bidding.on(r) and (b := await bidding.view(conn, lid)):      # bitis saatini teklif suresi belirler (140)
            until = datetime.fromisoformat(b["ends_at"])
    await _event(conn, owner_id, intent_id, "visibility_on", {"listing_id": str(lid), "until": until.isoformat(),
                                                             "fields": [f["label"] for f in pv["fields"]]})
    _ping(lid, pv["title"], attrs)
    return {"on": True, "until": until.isoformat()}


async def refresh_listing(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, stock: bool = False) -> bool:
    """Isin bilgileri degisince (edit.py) yayindaki kayit da degisir: ayni adres, ayni bitis tarihi, yeni ucret yok.
    Ucreti odenmeyi bekleyen onizleme de guncellenir. Donus: yayinda bir kayit var miydi.
    stock: sahibi adedi simdi yazdi; degilse yayindaki kalan adet korunur."""
    r = await _intent(conn, owner_id, intent_id)
    pv = preview(r)
    attrs = _listing_attrs(r, pv)
    if not stock:
        attrs = await sellers.keep_stock(conn, owner_id, r, attrs)
    if (snap := (r["constraints"] or {}).get("on_payment")):
        await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                           (Jsonb({"on_payment": {**snap, "name": pv["title"], "attributes": attrs}}), intent_id, owner_id))
    cur_listing = await _listing(conn, owner_id, r)
    if not cur_listing:
        return False
    if bidding.on(r) and await bidding.locked(conn, cur_listing["id"]):
        raise FlowError("Bu ilana teklif geldi. Teklif verenler bu bilgilere güvendi; süre bitene kadar ilan değişmez.", 409)
    keep = {"search_terms": cur_listing["search_terms"]} if cur_listing["search_terms"] else {}
    await conn.execute("UPDATE core.nodes SET name = %s, attributes = %s WHERE id = %s AND owner_id = %s",
                       (pv["title"], Jsonb({**attrs, **keep, "expires_at": cur_listing["expires_at"]}), cur_listing["id"], owner_id))
    _ping(cur_listing["id"], pv["title"], {**attrs, **keep})
    await _event(conn, owner_id, intent_id, "listing_edited", {"listing_id": str(cur_listing["id"]),
                                                              "fields": [f["label"] for f in pv["fields"]],
                                                              "photos": len(pv.get("photos") or [])})
    return True


def _ping(lid, name: str, attrs: dict) -> None:
    """Aramaya acik kayit yayinlandi ya da degisti: IndexNow (yalniz adres gider)."""
    if seo.indexable(attrs):
        from app import indexnow
        indexnow.notify([seo.url_for(lid, name, attrs)])


async def archive_for_intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Is kapaninca gorunurluk de kalkar."""
    await conn.execute(
        """UPDATE core.nodes SET status = 'archived'
            WHERE owner_id = %s AND kind = 'listing' AND status = 'active'
              AND id::text = (SELECT constraints ->> 'listing_id' FROM core.intents WHERE id = %s AND owner_id = %s)""",
        (owner_id, intent_id, owner_id))


async def _event(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, kind: str, payload: dict) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound',%s,%s)""",
        (owner_id, intent_id, kind, Jsonb(payload)))


RANKED = 40        # olcutlere gore siralanan aday (find.rank)
_TOPIC_MIN = 0.5   # konu benzerligi esigi (pg_trgm word_similarity, iki yonun buyugu)


async def alike(conn: AsyncConnection, r: dict, limit: int) -> list[dict]:
    """Yayindaki kayitlardan konusu harf harf benzeyenler (pg_trgm), once karsi taraf; bakanin kendi kayitlari girmez."""
    return await like(conn, _topic_of(r), job_side(r), limit)


async def like(conn: AsyncConnection, q: str, mine: str, limit: int) -> list[dict]:
    """mine: hangi tarafin karsisi once gelsin (supply | demand)."""
    # Aday satirlar trigram indeksinden gelir (054: nodes_listing_topic_trgm); eskiden her etkin kayit icin benzerlik
    # hesaplaniyordu (200 bin kayitta 2 sn). `konu %> terim` = word_similarity(terim, konu) >= esik: konunun icinde
    # aranan metne (ya da onun bir kelimesine) benzeyen bir parca var. Skor ve esik eskisiyle ayni.
    terms = [w for w in q.split() if len(w) >= 3][:8] + [q]
    await conn.execute("SELECT set_config('pg_trgm.word_similarity_threshold', %s, true)", (str(_TOPIC_MIN),))
    args = {"q": q, "terms": terms, "min": _TOPIC_MIN, "side": mine, "lim": limit}
    # Indeks satir guvenligi altinda kullanilamaz: adaylari 119'daki islev bulur, kayit yine guvenlikle okunur
    found = """SELECT n.id, n.owner_id, n.name, n.attributes, n.created_at, f.score
                 FROM core.listing_like(%(q)s, %(terms)s::text[], %(min)s::real, %(side)s, %(lim)s) WITH ORDINALITY AS f(id, score, nth)
                 JOIN core.nodes n ON n.id = f.id ORDER BY f.nth"""
    slow = """WITH cand AS (
             SELECT n.id, n.owner_id, n.name, n.attributes, n.created_at,
                    greatest(extensions.word_similarity(%(q)s::text, coalesce(n.attributes ->> 'topic', n.name)),
                             extensions.word_similarity(coalesce(n.attributes ->> 'topic', n.name), %(q)s::text))
                      AS score
               FROM core.nodes n
              WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
                AND coalesce(n.attributes ->> 'topic', n.name) OPERATOR(extensions.%%>) ANY (%(terms)s::text[])
                AND n.owner_id <> core.current_owner() AND NOT n.attributes ? 'unlisted'
                AND (n.attributes ->> 'expires_at')::timestamptz > now())
           SELECT * FROM cand WHERE score >= %(min)s
            ORDER BY (attributes ->> 'side' <> %(side)s) DESC, score DESC, created_at DESC
            LIMIT %(lim)s"""
    try:
        async with conn.transaction():
            cur = await conn.execute(found, args)
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):   # 119 calistirilmadi
        cur = await conn.execute(slow, args)
    return await cur.fetchall()


async def _read_fits(conn: AsyncConnection, ids: list) -> list[dict]:
    cur = await conn.execute(
        """SELECT n.id, n.owner_id, n.name, n.attributes, n.created_at, 1.0 AS score FROM core.nodes n
            WHERE n.id = ANY(%s) AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND NOT n.attributes ? 'unlisted'
              AND (n.attributes ->> 'expires_at')::timestamptz > now() ORDER BY array_position(%s::uuid[], n.id)""", (ids, ids))
    return await cur.fetchall()


def _sale(a: dict, listing_id: str, sale: dict[str, str | None]) -> dict:
    """Kartla satin alinabilen kayit: her yerdeki gibi "Satin al", dogrulanmis saticinin adi ve fiyati."""
    if listing_id not in sale:
        return {}
    price = ((a.get("product") or {}).get("price") or {}).get("value")
    return {"buy": True, **({"seller": sale[listing_id]} if sale[listing_id] else {}), **({"price": price} if price else {})}


def _about(r: dict, x: dict) -> bool:
    """Yapay zeka henuz okumamis kayit gosterilebilir mi: aranan sey kayitta SOZCUK olarak yaziyor ya da kaydin turu isin turudur.
    Harf benzerligi yalniz aday bulur ("tıraş" ile "charmlı" gibi), uydugunu soylemez. Satistaki urun, niyeti almak olmayan ise
    ("tıraş olmak") kendiliginden konmaz; alana da yalniz aranan sey urunun kendi adinda ya da bilgisinde yaziyorsa konur."""
    from app.agent import find, intents
    from app.agent.booking import KIND
    from app.agent.wants import tokens

    a, c = x["attributes"] or {}, r["constraints"] or {}
    goods = a.get("kind") != KIND and find._in_stock({"attributes": a})      # isletme sayfasi urun de satsa hizmeti icin gorunur
    if goods and not (job_side(r) == "demand" and intents._buys(c.get("route") or r["kind"])):
        return False
    words = [w for w in tokens(_topic_of(r)) if any(map(str.isalnum, w))]
    mine, theirs = c.get("type"), a.get("type") or a.get("trade")
    if not goods and mine and theirs and (mine in catalog.path(theirs) or theirs in catalog.path(mine)):
        return True
    recs = find.records({**x, "attributes": a}) if a.get("kind") else []
    said = [*tokens(x["name"]), *(t for y in recs for t in (*y.head, *(v for _, vs in y.vals for v in vs)))]
    if not goods:
        said += [t for v in (a.get("topic"), a.get("object"), a.get("need")) if isinstance(v, str) for t in tokens(v)] + find._type_words(theirs)
    return bool(words) and (find._in(said, words[-1]) is not None or all(find._in(said, w) for w in words))


async def suggestions(conn: AsyncConnection, owner_id: UUID, r: dict, limit: int = 6) -> list[dict]:
    """Diger kullanicilarin gorunur kayitlari: once karsi taraf. Yapay zekanin okuyup "bu isi karsilar" dedikleri basta;
    "karsilamaz" dedikleri gosterilmez (app/meaning). Henuz okunmayan, aranan sey onda yaziyorsa gorunur (_about)."""
    from app import meaning

    mine = job_side(r)
    said = await meaning.verdicts(conn, r["id"])
    from app.agent.booking import open_attrs

    from app.agent import find

    rows = await alike(conn, r, max(limit, RANKED))
    if said:
        fits = await _read_fits(conn, [k for k, v in said.items() if v])
        have = {x["id"] for x in fits}
        rows = [*fits, *(x for x in rows if x["id"] not in have)]
    rows = [x for x in rows if said.get(x["id"], None if _about(r, x) else False) is not False]

    def order(x: dict) -> tuple[bool, int]:
        return (x["attributes"] or {}).get("side") == mine, 0 if said.get(x["id"]) else 1

    if mine == "demand" and rows:
        # Arayanin cumlesindeki olcutler (renk, tutar, yer): tutanlar once. Yalniz sira degisir.
        off = find.rank(rows, _first(r))
        rows = [x for _, x in sorted(zip(off, rows, strict=True), key=lambda p: (*order(p[1]), p[0]))]
    elif said:
        rows = sorted(rows, key=order)
    rows = rows[:limit]
    cur = await conn.execute(
        """SELECT payload ->> 'listing_id' AS lid, payload ->> 'ref' AS ref FROM core.events
            WHERE owner_id = %s AND kind = 'interest_sent'""", (owner_id,))
    sent = {x["lid"]: x["ref"] for x in await cur.fetchall()}
    sale = await find.for_sale(conn, [x for x in rows if x["owner_id"] != owner_id])
    docs = await licenses.marks(conn, rows)
    out = []
    for x in rows:
        a = x["attributes"] or {}
        out.append({
            "listing_id": str(x["id"]), "title": x["name"], "role_label": a.get("role_label"), **_sale(a, str(x["id"]), sale), **docs.get(str(x["id"]), {}),
            "side": a.get("side"), "match": a.get("side") != mine,
            "fields": (a.get("fields") or [])[:MAX_FIELDS],
            **({"photo": a["photos"][0]} if a.get("photos") else {}),
            **{k: a[k] for k in ("object", "action", "need") if a.get(k)},
            "age_days": max(0, (datetime.now(timezone.utc) - x["created_at"]).days),
            "interested": str(x["id"]) in sent, **({"talk": sent[str(x["id"])]} if sent.get(str(x["id"])) else {}),
            # Randevu sayfasi: "Ilgileniyorum" yerine dogrudan randevu (hizmet + saat secimi)
            "booking": isinstance(open_attrs(a).get("booking"), dict),
        })
    return out


async def received(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None = None, limit: int = 20) -> list[dict]:
    """Kayitlarima gelen 'ilgileniyorum' bildirimleri; cevap konusmadan verilir (unread), numara yalniz konusmasi olmayan eskide durur."""
    cur = await conn.execute(
        """SELECT id, intent_id, payload, created_at FROM core.events
            WHERE owner_id = %s AND kind = 'interest_received' AND (%s::uuid IS NULL OR intent_id = %s)
            ORDER BY created_at DESC LIMIT %s""",
        (owner_id, intent_id, intent_id, limit))
    out = []
    for e in await cur.fetchall():
        p = e["payload"] or {}
        out.append({"id": str(e["id"]), "intent_id": str(e["intent_id"]) if e["intent_id"] else None,
                    "listing_title": p.get("listing_title"), "note": p.get("note") or "",
                    "phone": p.get("phone"), "from": p.get("from") or {}, "at": e["created_at"].isoformat()})
    from app.rooms import work

    return [{k: v for k, v in x.items() if k != "phone" or "unread" not in x} for x in await work.mark(conn, "interest", out)]


def share_url(listing_id: UUID | str) -> str:
    """Yayindaki kaydin paylasilabilir adresi: /is/<kayit-id> (WhatsApp onizlemesi bu adresten uretilir)."""
    return f"{get_settings().public_base_url.rstrip('/')}/is/{listing_id}"


async def public_listing(conn: AsyncConnection, listing_id: UUID, viewer: UUID | None = None, *, ended: bool = False) -> dict | None:
    """Yayindaki (gorunur, suresi dolmamis) bir kaydin herkese acik yuzu. Yalniz kullanicinin onayladigi
    alanlar: baslik, rol adi, "karsi tarafa gider" isaretli bilgiler; isletme sayfasinda sahibinin actigi iletisim.
    ended: suresi yeni bitmis isletme sayfasi da doner, iletisimi ve formlari kapali haliyle (yalniz sayfanin kendi adresi)."""
    from app.agent.booking import ENDED_DAYS, KIND, ended_attrs

    cur = await conn.execute(
        """SELECT id, owner_id, name, attributes, created_at, (attributes ->> 'expires_at')::timestamptz <= now() AS ended FROM core.nodes
            WHERE id = %s AND kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND (attributes ->> 'expires_at')::timestamptz > now()
                  - CASE WHEN %s AND attributes ->> 'kind' = %s THEN make_interval(days => %s) ELSE interval '0' END""",
        (listing_id, ended, KIND, ENDED_DAYS),
    )
    n = await cur.fetchone()
    if not n:
        return await _bidding_over(conn, listing_id, viewer) if ended and viewer else None
    if not n["ended"]:
        return await listing_face(conn, n, viewer)
    return await listing_face(conn, {**n, "attributes": ended_attrs(n["attributes"])}, viewer, ended=True)


async def _bidding_over(conn: AsyncConnection, listing_id: UUID, viewer: UUID) -> dict | None:
    """Suresi biten ya da kaldirilan teklifli ilan (140): sonucunu yalniz sahibi ve teklif verenler gorur, baskasina kapalidir."""
    b = await bidding.view(conn, listing_id)
    if not b or not (b["own"] or b.get("mine")):
        return None
    cur = await conn.execute("""SELECT id, owner_id, name, attributes, created_at FROM core.nodes
                                 WHERE id = %s AND kind = 'listing' AND visibility = 'public'""", (listing_id,))
    n = await cur.fetchone()
    return await listing_face(conn, n, viewer, ended=True) if n else None


async def listing_face(conn: AsyncConnection, n: dict, viewer: UUID | None = None, *, ended: bool = False) -> dict:
    """Kaydin herkese acik yuzu (n: id, owner_id, name, attributes, created_at). Sahibin onizlemesi de bunu
    kullanir: taslak nitelikler yayindaki kayitla ayni yoldan cizilir (booking.preview)."""
    from app.agent.booking import open_attrs, public_booking, public_business, public_rental

    a = limits.without_prices(open_attrs(n["attributes"] or {}))      # suresi biten form gorunmez (082)
    out = {
        "listing_id": str(n["id"]), "title": n["name"], "role_label": a.get("role_label"),
        "side": a.get("side"), "kind": a.get("kind"),
        "fields": (a.get("fields") or [])[:MAX_FIELDS],
        **({"photos": a["photos"]} if a.get("photos") else {}), **({"text": a["text"]} if a.get("text") else {}),
        **({"product": a["product"]} if isinstance(a.get("product"), dict) else {}), **({"gtin": a["gtin"]} if a.get("gtin") else {}),
        # Katalog urunu her okumada uzar (116): 24 saatlik sure aliciya bitis tarihi gibi gorunmesin
        "until": None if a.get("supply") else a.get("expires_at"), "url": seo.url_for(n["id"], n["name"], a),
        **({"area": a["area"]} if a.get("area") else {}), **({"type": a["type"]} if a.get("type") else {}),
        "indexable": seo.indexable(a),
        **({"schema": seo.schema(a)} if seo.indexable(a) else {}),
        "age_days": max(0, (datetime.now(timezone.utc) - n["created_at"]).days),
        "own_intent_id": None, **({"ended": True} if ended else {}),
    }
    if (biz := public_business(a)) is not None:
        from app.agent.booking import role_listings

        biz["listings"] = await role_listings(conn, n["owner_id"], a.get("role_ref"), n["id"])
        out["business"] = biz
        from app.orgs import public_badges

        if bd := await public_badges(conn, n["owner_id"]):   # sayfanin sahibi dogrulanmis bir kurum (042)
            biz["badges"] = bd
        if (key := (n["owner_id"], a.get("type"))) in (docs := await licenses.public(conn, [key])):      # kontrol edilmis meslek belgesi (138)
            biz["documents"] = docs[key]
        from app.orgs import public_branch

        if br := await public_branch(conn, n["id"]):   # kurumun subesi ve obur subeleri (043)
            biz["branch"] = br
        from app.orgs import public_dealers

        if dl := await public_dealers(conn, n["id"]):   # yetkili bayisi oldugu markalar / bayileri (044)
            biz["dealers"] = dl
        from app.orgs.agent_page import page_agent

        if (ag := None if ended else await page_agent(conn, n["id"])):   # kurumun vekili sayfada cevapliyor (048); konular asagida
            biz["agent"] = {"name": ag["name"]}
    else:
        from app import scenes

        out["scene"] = await scenes.find(conn, a)   # tur x islem cizimi (088); hazir degilse None
    b = public_booking(a)
    if b is not None:
        if b.get("auto") and not await shares.ready(conn, n["id"], "booking"):      # ucret izinle ayrilamiyor: istek isletmeyi bekler (150)
            b.pop("auto")
        out["booking"] = b
    if (rt := public_rental(a)) is not None:
        out["rental"] = rt
    from app.agent.orders import public_order

    if (o := await public_order(conn, n["id"], a)) is not None:
        out["order"] = o
    if isinstance(a.get("bid"), dict) and (bv := await bidding.view(conn, n["id"])):
        out["bidding"] = await bidding.shown(conn, n["id"], bv)
        out["until"] = bv["ends_at"]
    from app import promos

    promos.annotate(out, await promos.live(conn, n["id"]))   # kampanya fiyati (063); liste fiyati yaninda
    if out.get("business") is not None:
        from app.agent.reviews import public as public_reviews

        if (rv := await public_reviews(conn, n["id"])) is not None:
            out["reviews"] = rv
    if viewer is not None and n["owner_id"] == viewer:  # kendi kaydi: sayfanin basinda isine baglanti
        cur = await conn.execute(
            "SELECT id FROM core.intents WHERE owner_id = %s AND constraints ->> 'listing_id' = %s LIMIT 1",
            (viewer, str(n["id"])))
        r = await cur.fetchone()
        out["own_intent_id"] = str(r["id"]) if r else (a.get("supply") or {}).get("job")      # katalog urunu: katalogun isi (116)
        if a.get("supply"):                                     # hangi tedarikcilerden geldigini yalniz sahibi gorur
            from app import supply

            out["suppliers"] = await supply.suppliers(conn, n["id"])
    if (biz := out.get("business")) and biz.get("agent"):
        from app.orgs.agent_page import public_facts, topics_of

        biz["agent"]["topics"] = topics_of(public_facts(out))
    from app.screens.compose import listing_screen

    # Sayfayi sunucu kurar (bloklar + sira); tarayici yalniz cizer.
    out["screen"] = listing_screen(out, own=out["own_intent_id"] is not None)
    return out


async def match_view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, ask: bool = True) -> dict:
    """ask=False: karsi taraf henuz bilinmiyorsa model beklenmez, `pending` doner; ekran kalani finds ile ister."""
    r = await _intent(conn, owner_id, intent_id)
    local, pending = await near(conn, owner_id, r, ask=ask)
    listing = await _listing(conn, owner_id, r)
    from app.agent import listing_face, listing_text

    return {
        "visibility": {
            "on": listing is not None,
            "until": listing["expires_at"] if listing else None,
            "listing_id": str(listing["id"]) if listing else None,
            "url": share_url(listing["id"]) if listing else None,
            "blocked": _blocked(r), "closed": limits.no_quotes(r),
            "terms_needed": not _terms_ok(r),
            "terms": TERMS,
            "role_label": display(r["role_name"] or "personal", r["role_label"]),
            "preview": preview(r),
            "text": None if _blocked(r) else await listing_text.view(conn, r),
            "product": None if _blocked(r) or bidding.kind_of(r) else listing_face.owner_view(r),
            # Sureli teklif toplama (140): kosullar formu ve gelen teklifler; bu iste teklif toplanmiyorsa None
            "bidding": None if _blocked(r) or not (bs := bidding.setup(r)) else {
                **bs, "needed": bool(actions.bid_spec((r["constraints"] or {}).get("route") or r["kind"])),
                "share": None if listing else await bidding.share_now(conn, r),      # islem ucreti (149)
                "live": await bidding.shown(conn, listing["id"], bl) if listing and (bl := await bidding.for_job(conn, r)) else None,
                # Kazananla olmadi: siradaki teklife gecilebilir ya da onun cevabi bekleniyor (145)
                "last": bidding.face(bo) if not listing and (bo := await bidding.for_job(conn, r)) and (bo.get("next_left") or bo.get("offer")) else None},
            # Ilandan siparis (7.21): ayari, saticinin durumu, gelen siparisler; urun satisi degilse None
            "order": None if _blocked(r) and not listing or bidding.on(r) or bidding.kind_of(r) == r["kind"] else await sellers.setup_view(conn, owner_id, r),
            # Yayindan onceki ucret adimi (yoksa None): free | paid | due
            "fee": None if listing else await fees.view(conn, r["kind"], intent_id, r["constraints"], VISIBLE_DAYS),
        },
        "sponsored": await sponsored(conn, r),
        "suggestions": await suggestions(conn, owner_id, r),
        "booking_pages": await _booking_pages(conn, owner_id, r),
        "local": local, **({"pending": True} if pending else {}),
        "interests": await received(conn, owner_id, intent_id),
    }


def searchable(r: dict) -> bool:
    """Bu iste baskasi aranir mi: konusu belli, sayfa kurulumu degil. Planda gidilecek yer, belge isinde o belgeyle
    ilgilenen aranir (agent/counterparts.py); uyan yoksa liste bos kalir."""
    from app.agent.jobs import undecided

    c = r["constraints"] or {}
    kind = c.get("route") or r["kind"]
    return not actions.is_setup(kind) and (not undecided(kind) or bool((c.get("matrix") or {}).get("object")))


async def finds(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, ask: bool = True) -> dict | None:
    """Is baslar baslamaz gorunen oneriler (sorular surerken de): uyan isletme sayfalari, yayindaki kayitlar ve yerel
    isletmeler. Konusu belli olmayan iste ve sayfa kurulumunda None."""
    r = await _intent(conn, owner_id, intent_id)
    if r["phase"] not in ("collect", "confirm", *OPEN_PHASES) or not searchable(r):
        return None
    local, pending = await near(conn, owner_id, r, ask=ask)
    return {"side": side_of(r["kind"], ((r["constraints"] or {}).get("matrix") or {}).get("action")),
            "sponsored": await sponsored(conn, r),
            "suggestions": await suggestions(conn, owner_id, r),
            "booking_pages": [p for p in await _booking_pages(conn, owner_id, r) if not p["own"]],
            "local": local, **({"pending": True} if pending else {})}


async def _booking_pages(conn: AsyncConnection, owner_id: UUID, r: dict) -> list[dict]:
    """Randevu alinabilen platform isletmeleri (talep gondermenin yaninda dogrudan randevu)."""
    from app.agent.booking import pages_for_intent

    try:
        async with conn.transaction():
            return await pages_for_intent(conn, owner_id, r)
    except Exception:
        log.exception("randevu sayfasi aramasi basarisiz")
        return []


async def near(conn: AsyncConnection, owner_id: UUID, r: dict, *, ask: bool = True) -> tuple[dict | None, bool]:
    """Yerel isletmeler; is rehberdeki bir isletmenin penceresinden basladiysa o isletme basta (places/guide.py)."""
    local, pending = await _near(conn, owner_id, r, ask=ask)
    if pending:
        return local, pending
    try:
        async with conn.transaction():
            return await guide.with_wanted(conn, owner_id, r, local), False
    except Exception:
        log.exception("istenen isletme eklenemedi")
        return local, False


async def _near(conn: AsyncConnection, owner_id: UUID, r: dict, *, ask: bool = True) -> tuple[dict | None, bool]:
    """(yerel isletmeler, karsi taraf modele sorulmayi bekliyor mu). Istege bagli: hata olursa blok gizlenir, eslesme
    gorunumu bozulmaz. Kimin aranacagini isin formulu soyler (counterparts); model cevap veremediyse turun eslemesi
    calisir, o yolda arz tarafina (satan, randevu veren) isletme listelenmez: rakibi cikardi."""
    side = job_side(r)
    try:
        cp, pending = await counterparts.find(conn, owner_id, r, side, ask=ask)
        if pending or (side == "supply" and not (cp and cp.cats)):
            return None, pending
        # Turun kendi eslemesi uyuyorsa o kullanilir (kategori disinda ada da bakar); arz tarafinda her zaman karsi taraf
        t = await places.intent_type(conn, r)
        own = cp and cp.by_type and side == "demand" and t and (up := local_trade(t.key)) and (up.cats or up.near)
        if cp and not own:
            if not cp.cats:
                return None, False
            async with conn.transaction():
                return await places.local_for_intent(conn, owner_id, r, cp.trade()), False
        if ask and not cp and not (r["constraints"] or {}).get("sensitive_flag"):
            # Turun hangi isletmelere bakacagi belirlenmemisse model bir kez secer, sonra herkes icin kayittadir
            await typeplaces.ensure(conn, owner_id, r["id"], t)
        async with conn.transaction():
            return await places.local_for_intent(conn, owner_id, r), False
    except Exception:
        log.exception("yerel isletme aramasi basarisiz")
        return None, False


async def sponsored(conn: AsyncConnection, r: dict, limit: int = sponsor.PER_LIST) -> list[dict]:
    """Bu ise konu olarak uyan sponsorlu kayitlar (066): etiketli ve nedenli; yoksa bos, yeri organik onerilere kalir."""
    from app.agent.booking import open_attrs

    if "sponsor" in limits.job_closed(r):      # bu meslege para karsiligi yonlendirme yapilmaz (107)
        return []
    q = _topic_of(r)
    terms = [w for w in q.split() if len(w) >= 3][:8] + [q]
    side = job_side(r)
    out = []
    for s in await sponsor.for_job(conn, q, terms, side, limit=limit):
        if not _about(r, {**s, "id": s["listing_id"], "created_at": None}):     # odeyen de olsa konusu baska olan kayit cikmaz
            continue
        live = await promos.live(conn, s["listing_id"])
        a = s["attributes"] or {}
        out.append({"listing_id": str(s["listing_id"]), "title": s["name"], "role_label": a.get("role_label"),
                    "booking": isinstance(open_attrs(a).get("booking"), dict), "match": True, "side": a.get("side"),
                    **({"photo": a["photos"][0]} if a.get("photos") else {}),
                    "sponsored": True, "sponsorship_id": str(s["sponsorship_id"]), "why": sponsor.REASON,
                    **({"promo": promos.describe(live[0])} if live else {})})
    return out


async def place_detail(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, node_id: UUID) -> dict:
    """Rehberdeki isletmenin kendi yayimladigi bilgileri (acik veri; giris sayfalarindaki gibi, v1.26) ve kullanicinin
    kendi eliyle gonderecegi hazir mesaj. Mesajda yalniz "karsi tarafa gider" isaretli bilgiler olur; platform gondermez."""
    r = await _intent(conn, owner_id, intent_id)
    cur = await conn.execute(
        """SELECT id, name, city, district, attributes ->> 'phone' AS phone, attributes ->> 'address' AS address,
                  attributes ->> 'website' AS website, attributes ->> 'category' AS category, attributes -> 'categories' AS cats,
                  extensions.st_y(geom::extensions.geometry) AS lat,
                  extensions.st_x(geom::extensions.geometry) AS lon
             FROM core.nodes WHERE id = %s AND kind = 'provider' AND source = 'overture'
              AND visibility = 'public' AND status = 'active'""", (node_id,))
    n = await cur.fetchone()
    if not n:
        raise FlowError("Bu işletme artık listede değil.", 404)
    e164 = phone_e164(n["phone"])
    web = n["website"] if (n["website"] or "").startswith(("https://", "http://")) else None
    where = ", ".join(dict.fromkeys(x for x in (n["address"], n["district"], n["city"]) if x))
    spot = f"{n['name']}, {where}"
    closed = "quote" in limits.job_closed(r)      # teklif baglantisi hazirlanmaz (107); kisi kendisi arar ya da yazar
    can_ask = r["phase"] in OPEN_PHASES and not closed
    x = (await guide.info(conn, [node_id])).get(str(node_id)) or {}
    c = r["constraints"] or {}
    # Urun, hizmet ve randevu (13.18 g): sayfasi varsa oradan (istemci /v1/listings'ten alir), yoksa turunde sik sunulanlar
    offer = {"page": x.get("listing_id"), "claim": ("other" if x["claimed"] else "none") if x else None}
    if not (c.get("sensitive_flag") or r["role_sensitive"]):
        t = guide.type_of(n, c.get("type"))
        opt, ask = ask_place.options(t, n, c.get("route") or r["kind"]), ask_place.saved(c, node_id)
        have = {y["name"] for y in opt["items"]}      # giris sayfasindaki pencerede (baska turle) isaretledigi de gorunur
        opt = {**opt, "items": opt["items"] + [{"name": y, "goods": False} for y in ask.get("items") or [] if y not in have]}
        offer |= {"type": t.key if t else None, "options": opt, "ask": ask}
    return {"node_id": str(n["id"]), "name": n["name"], "city": n["city"], "district": n["district"], "address": n["address"],
            "website": web, "phone": e164, "tel": f"tel:{e164}" if e164 else None,
            "wa_link": "https://wa.me/" + e164[1:] + "?text=" + quote(await _hello(conn, owner_id, r, offer.get("ask"))) if e164 and is_mobile(e164) else None,
            "map": "https://www.google.com/maps/search/?api=1&query=" + quote(spot),
            "rating": x.get("rating"), **offer,
            "can_ask": can_ask and bool(e164), **({"no_quote": True} if closed else {}), "asked": str(n["id"]) in await places.asked_places(conn, owner_id, intent_id),
            "source": places.ATTRIBUTION}


async def place_ask(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, node_id: UUID, body: ask_place.AskIn) -> dict:
    """Bu isletmeden istenen urun, hizmet ve gun (13.18 g): hazir mesaj ve teklif baglantisi bunlarla kurulur."""
    p = await place_detail(conn, owner_id, intent_id, node_id)
    if "options" not in p:
        raise FlowError("Bu işte seçim yapılamaz.", 409)
    await ask_place.save(conn, owner_id, intent_id, node_id, ask_place.clean(body, p["options"]))
    return await place_detail(conn, owner_id, intent_id, node_id)


async def _hello(conn: AsyncConnection, owner_id: UUID, r: dict, ask: dict | None = None) -> str:
    c = r["constraints"] or {}
    if c.get("sensitive_flag") or r["role_sensitive"]:
        return "Merhaba, bir konuda bilgi almak istiyorum."
    from app.agent.jobs import job_title

    kind = c.get("route") or r["kind"]
    if actions.solo(kind):
        lines = [f"Merhaba, {redact(job_title(c, r['goal_summary']))} için yazıyorum."]
    else:
        lines = [f"Merhaba, {'ilanım' if side_of(kind) == 'supply' else 'talebim'}: {_title(r)}."]
        lines += [f"{f['label']}: {f['value']}" for f in preview(r)["fields"][:6]]
    lines += ask_place.lines(ask)
    if live := await _listing(conn, owner_id, r):
        lines.append(share_url(live["id"]))
    return "\n".join([*lines, "Uygun olur musunuz?"])[:900]


async def set_place(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, city: str, district: str | None,
                    neighborhood: str | None = None) -> dict:
    """Kullanicinin sectigi il/ilce/mahalle (metinden bulunanin yerine gecer)."""
    r = await _intent(conn, owner_id, intent_id)
    if city not in IL.values():
        raise FlowError("il bulunamadı", 422)
    if district:
        d = tr_areas.canonical_district(city, district)
        if d is None and not any(a["city"] == city and a["district"] == district for a in await places.areas(conn)):
            raise FlowError("ilçe bulunamadı", 422)
        district = d or district
    nb = tr_areas.canonical_neighborhood(city, district, neighborhood) if district and neighborhood else None
    if neighborhood and not nb:
        raise FlowError("mahalle bulunamadı", 422)
    c = dict(r["constraints"] or {})
    c["place"] = {"city": city, "district": district or None, "by": "user", **({"neighborhood": nb} if nb else {})}
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s AND owner_id = %s",
                       (Jsonb(c), intent_id, owner_id))
    await _event(conn, owner_id, intent_id, "place_set", {"city": city, "district": district, "neighborhood": nb})
    return {"ok": True, "place": c["place"]}


async def express_interest(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, *, phone_e164: str | None,
                           note: str, intent_id: UUID | None) -> dict:
    """Ilgilenen kullanici: kisa notunu kayit sahibine birakir; cevap sitedeki konusmadan gelir. Donus: konusmanin kimligi (talk)."""
    frm = {}
    if intent_id:
        r = await _intent(conn, owner_id, intent_id)
        if not (r["constraints"] or {}).get("sensitive_flag"):
            pv = preview(r)
            key = (owner_id, r["constraints"].get("type") or r["constraints"].get("trade"))
            docs = (await licenses.public(conn, [key])).get(key) if key[1] else None      # bu isin meslegine ait onayli belgesi (138)
            frm = {"title": pv["title"], "role_label": pv["role_label"], "fields": pv["fields"][:4], **({"documents": [d["label"] for d in docs]} if docs else {})}
    payload = {**({"phone": phone_e164} if phone_e164 else {}), "note": redact(note.strip())[:280], "from": frm}
    try:
        cur = await conn.execute("SELECT core.express_interest(%s, %s) AS id", (listing_id, Jsonb(payload)))
    except (errors.NoDataFound, errors.RaiseException) as e:
        raise FlowError("Bu kayıt artık görünür değil.", 404) from e
    except errors.InvalidParameterValue as e:
        raise FlowError("Numara veya not geçersiz.", 422) from e
    eid = (await cur.fetchone())["id"]
    if eid is None:
        old = await (await conn.execute("""SELECT payload ->> 'ref' AS ref FROM core.events WHERE owner_id = %s AND kind = 'interest_sent'
                                              AND payload ->> 'listing_id' = %s ORDER BY created_at DESC LIMIT 1""", (owner_id, str(listing_id)))).fetchone()
        return {"ok": True, "duplicate": True, "talk": (old or {}).get("ref")}
    await _event(conn, owner_id, intent_id, "interest_sent", {"listing_id": str(listing_id), "ref": str(eid)})
    return {"ok": True, "duplicate": False, "talk": str(eid)}
