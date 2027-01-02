"""Sureli teklif toplama (140, acik artirma): `bid` adimi olan islemin ilani yayindayken teklif gelir, sure bitince is
sonucla kapanir (kazanan, "Satılmadı" ya da iptal).

- Yon islem kaydindadir (bid.best): high acik artirma (en yuksek kazanir), low ters ihale (tavandan asagi, en dusuk kazanir; 141).
- Hangi islemde calistigi, sureler ve uzatma islem sozlugundedir (actions.bid_spec); burada sektor ya da islem adi yok.
- Kosullar (baslangic, en az artis, gun) isin kendisinde durur (constraints.bid), ilana `bid` olarak yazilir. Baslatan, tutari
  ve sureyi denetleyen, kazanani secen veritabanidir (core.bid_place, core.bidding_settle); model hicbirine karismaz.
- Kazananin adi yalniz ilan sahibine gider, numarasi kimseye gitmez: iki taraf sitede yazisir (147). Teklif verenler birbirini gormez.
- Is yazismadan izlenir: sira kimde, gun belli mi, oneriye cevap geldi mi (core.deal_turn). Susan tarafa hatirlatilir, is sonucla kapanir.
- Platform para tutmaz: odeme alici ile satici arasindadir. Teklif verenden ilan basina bir kez, fiyati aciksa, hizmet kredisi
  alinir (144); ilan kaldirilirsa ya da ilan sahibi kazanani aramazsa geri doner.
- Ilan sahibi isterse depozito ayirir (144): yalniz cevapsiz kapaniste yanar, teklif verenlere site hediye kredi verir.
- Kazanan birakirsa ya da ulasilamazsa ilan sahibi siradakine sordurur (145): teklif sahibi kendi tutariyla kabul ederse is ona gecer,
  istemezse bir sonrakine sorulur. Kazanip birakmak kisinin kaydina gecer, siradakinin kabul etmemesi gecmez.
- Kazanan belli olunca kaydindaki surede (bid.answer) ilan sahibi ona yazmazsa is cevapsizliktan kapanir (core.biddings_silence).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import actions, shares
from app.agent.flow import FlowError
from app.places.tr import fold
from app.tools.registry import Level, PhoneRequired, ToolContext, ToolDenied, register, run_tool

log = logging.getLogger("n3.bidding")

TERMS_VERSION = "b6"      # b6: kazanirsa ayrilan islem ucreti ve sirasi gelene sorulan tutar (149); b5: numara kimseye gitmez, yazisma sitededir ve isin kaydidir (147); b4: kazanip birakan kisinin kaydi ve siradaki teklif (145); b2: ilan sahibi tamamlanan is sayisini gorur (143); b3: kazananin kisaltilmis adi ve sarti otekilere gorunur (144)
MAX_TRY = 1_000_000_000
NEWS_DAYS, NEWS_MAX = 14, 5      # haber bu kadar gun durur, ana ekranda en cok bu kadari gorunur
TZ = ZoneInfo("Europe/Istanbul")
_MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")
_NICE = (1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10_000, 25_000, 50_000, 100_000)


# Ekrandaki sozcukler yone gore: ilan sahibi satan (high) ya da alan (low) kisidir
WORDS = {
    "high": {"top": "En yüksek teklif", "none": "Satılmadı", "owner": "satıcı", "Owner": "Satıcı",
             "won": "Kazandın: {}.", "sold": "{} karşılığında aldın. İş iki tarafın onayıyla kapandı."},
    "low": {"top": "En düşük teklif", "none": "Teklif gelmedi", "owner": "alıcı", "Owner": "Alıcı",
            "won": "İşi aldın: {}.", "sold": "{} karşılığında verdin. İş iki tarafın onayıyla kapandı."},
}


def words(v: dict) -> dict:
    return WORDS["low" if v.get("best") == "low" else "high"]


def tl(n: int | float) -> str:
    return f"{int(n):,}".replace(",", ".") + " TL"


def until(v: dict, key: str = "ends_at") -> str:
    """Bitis ani, ekrandaki gibi: "8 Ocak 04:19"."""
    t = datetime.fromisoformat(v[key]).astimezone(TZ)
    return f"{t.day} {_MONTHS[t.month - 1]} {t:%H:%M}"


# ---------------------------------------------------------------------------
# Isin kosullari
# ---------------------------------------------------------------------------
def kind_of(r: dict) -> str | None:
    """Isin teklif toplanan islemi: kendi islemi; degilse kisinin ilk cumlesinin soyledigi islem (sozlukten). Ikincisi, bu
    adim yokken acilmis ilanlari da calisir hale getirir."""
    c = r["constraints"] or {}
    own = c.get("route") or r["kind"]
    if actions.bid_spec(own):
        return own
    if actions.flow(own) not in ("listing", "quote"):
        return None
    g = actions.guess(str(c.get("first_message") or ""))
    return g[0] if g and g[1] and actions.bid_spec(g[0]) and actions.supply(g[0]) == actions.supply(own) else None


def _amount(a: dict) -> int | None:
    raw = a.get("raw")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw) if 1 <= raw <= MAX_TRY else None
    m = re.search(r"\d[\d.]*", str(a.get("value") or ""))
    n = int(m.group().replace(".", "")) if m and m.group().replace(".", "") else 0
    return n if 1 <= n <= MAX_TRY else None


def _asks(a: dict, spec: dict, what: str) -> bool:
    label = fold(str(a.get("label") or ""))
    return any(fold(w) in label for w in (spec.get("asked") or {}).get(what) or ())


def covered(r: dict, a: dict) -> bool:
    """Cevap teklif bolumunde zaten yaziyor mu (baslangic, artis, sure): ilanda ikinci kez yazilmaz."""
    if not on(r):
        return False
    spec = actions.bid_spec(kind_of(r)) or {}
    money = {q["id"] for k in (r["kind"], kind_of(r)) for q in actions.questions(k) if q.get("measure") == "money"}
    return a.get("id") in money or any(_asks(a, spec, w) for w in ("start", "step", "days"))


def on(r: dict) -> bool:
    """Bu isin ilani teklif topluyor mu (kosullari yazildi)."""
    return isinstance((r["constraints"] or {}).get("bid"), dict)


def step_for(start: int) -> int:
    """Onerilen artis: baslangicin yaklasik yirmide biri, yuvarlak."""
    return max((n for n in _NICE if n <= max(1, start / 20)), default=1)


def setup(r: dict) -> dict | None:
    """Yayin adimindaki form: yazilmis kosullar, yoksa kisinin sohbette verdigi cevaplardan. Teklif toplanmayan iste None."""
    kind = kind_of(r)
    if kind is None:
        return None
    spec, c = actions.bid_spec(kind), r["constraints"] or {}
    got = c.get("bid") if on(r) else {}
    if not got:
        answers = c.get("answers") or []
        money = {q["id"] for k in (r["kind"], kind) for q in actions.questions(k) if q.get("measure") == "money"}
        start = next((n for a in answers if _asks(a, spec, "start") and (n := _amount(a))), None) \
            or next((n for a in answers if a.get("id") in money and not _asks(a, spec, "step") and (n := _amount(a))), None)
        step = next((n for a in answers if _asks(a, spec, "step") and not _asks(a, spec, "start") and (n := _amount(a))), None)
        days = next((int(m.group(1)) for a in answers if _asks(a, spec, "days") and (m := re.search(r"(\d+)\s*gün", str(a.get("value"))))), None)
        got = {"start": start, "step": step or (step_for(start) if start else None),
               "days": days if days in spec["days"] else min(spec["days"], key=lambda d: abs(d - 7))}
    return {"start": got.get("start"), "step": got.get("step"), "days": got.get("days"), "saved": on(r), "best": spec["best"],
            "days_options": list(spec["days"]), "extend": int(spec.get("extend") or 0), "answer_days": (spec.get("answer") or {}).get("days")}


def fields(r: dict) -> list[dict]:
    """Ilanda ve listelerde gorunen satir; ayrintisi teklif bolumundedir."""
    q = actions.money_question(kind_of(r)) or {}
    return [{"label": q.get("short") or "Başlangıç fiyatı", "value": tl(r["constraints"]["bid"]["start"])}] if on(r) else []


def attrs(r: dict) -> dict:
    """Yayindaki kayda yazilan kosullar; veritabanindaki tetikleyici teklif toplamayi bununla baslatir."""
    if not on(r):
        return {}
    spec, b = actions.bid_spec(kind_of(r)) or {}, r["constraints"]["bid"]
    return {"bid": {"start": b["start"], "step": b["step"], "days": b["days"], "extend": int(spec.get("extend") or 0)}}


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: int = Field(ge=1, le=MAX_TRY)
    step: int = Field(ge=1, le=MAX_TRY)
    days: int = Field(ge=1, le=14)


async def installed(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regprocedure('core.bidding_view(uuid)') IS NOT NULL AS ok")
    return bool((await cur.fetchone())["ok"])


async def save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: SetupIn) -> dict:
    """Kosullari yazar. Ilan yayindaysa teklif toplama hemen baslar; ilk tekliften sonra kosul degismez."""
    from app import fees
    from app.agent import match

    r = await match._intent(conn, owner_id, intent_id)
    if why := match._blocked(r):
        raise FlowError(why, 409)
    kind = kind_of(r)
    if kind is None:
        raise FlowError("Bu işte teklif toplanmıyor.", 409)
    if (actions.bid_spec(kind) or {}).get("best") == "low" and body.step >= body.start:
        raise FlowError("En az düşüş, tavan fiyattan küçük olmalı.", 422)
    if not await installed(conn):
        raise FlowError("Teklif toplama henüz kurulmadı.", 503)
    spec = actions.bid_spec(kind)
    if body.days not in spec["days"]:
        raise FlowError("Süreyi listeden seç.", 422)
    live = await match._listing(conn, owner_id, r)
    now = await view(conn, UUID(str(live["id"]))) if live else None
    if now:
        if now["bids"]:
            raise FlowError("Teklif geldi; koşullar artık değiştirilemez.", 409)
        if body.days != (r["constraints"].get("bid") or {}).get("days"):
            raise FlowError("Süre başladı; yalnız başlangıç fiyatı ve artış değişir.", 409)
    elif live and actions.paid_step(r["kind"]):
        fee = await fees.view(conn, r["kind"], intent_id, r["constraints"], match.VISIBLE_DAYS)
        if fee and fee["state"] == "paid" and datetime.now(timezone.utc) + timedelta(days=body.days) > datetime.fromisoformat(fee["paid_until"]):
            raise FlowError("İlan ücretin bu kadar günü kapsamıyor. Daha kısa bir süre seç.", 409)
    c = {**r["constraints"], "bid": body.model_dump()}
    if c.get("route"):
        c["route"] = kind
    await conn.execute("UPDATE core.intents SET kind = %s, constraints = %s, ttl_expires_at = greatest(ttl_expires_at, now() + make_interval(days => %s)) WHERE id = %s AND owner_id = %s",
                       (kind, Jsonb(c), body.days + 1, intent_id, owner_id))
    await match._event(conn, owner_id, intent_id, "bidding_set", body.model_dump())
    await match.refresh_listing(conn, owner_id, intent_id)
    return {"ok": True}


async def locked(conn: AsyncConnection, listing_id: UUID | str) -> bool:
    """Ilana teklif geldi mi: gelen teklif gordugu bilgiye dayanir, ilan artik degismez."""
    x = await view(conn, UUID(str(listing_id)))
    return bool(x and x["bids"])


# ---------------------------------------------------------------------------
# Durum
# ---------------------------------------------------------------------------
async def view(conn: AsyncConnection, listing_id: UUID) -> dict | None:
    """Ilanin teklif durumu, bakana gore (core.bidding_view); suresi dolduysa once sonucu yazilir. 140 kurulmamissa None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.bidding_view(%s) || core.bid_quits(%s) || core.bid_deal(%s) || core.bid_share(%s) AS v", (listing_id,) * 4)
            v = (await cur.fetchone())["v"]
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return None
    if v and any(s.get("requester") or s.get("provider") for s in (v.get("steps") or {}).get("steps") or []):
        v.pop("answer_by", None)      # biri adimi onayladiysa gorusmuslerdir (core.biddings_silence de oyle sayar)
        v.pop("nudged", None)
    if v and turn_of(v).get("why") == "reply":      # ilan sahibinin yazdigi ortada: "beni aramadi" sorulmaz
        v.pop("can_deny", None)
    return v


async def rows(conn: AsyncConnection, listing_id: UUID) -> list[dict]:
    """Teklifler tek tek, en iyiden (core.bid_list): tutar ve zaman. Ilan sahibine ayrica kacinci teklif veren oldugu ve tamamladigi is
    sayisi; ad ve numara hicbir zaman buradan gitmez."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT v FROM core.bid_list(%s) AS v", (listing_id,))
            return [x["v"] for x in await cur.fetchall()]
    except errors.UndefinedFunction as e:
        raise FlowError("Tekliflerin ayrıntısı henüz kurulmadı.", 503) from e


async def for_job(conn: AsyncConnection, r: dict) -> dict | None:
    """Isin satirindan (constraints) teklif durumu."""
    lid = (r["constraints"] or {}).get("listing_id")
    return await view(conn, UUID(lid)) if lid and on(r) else None


async def mine(conn: AsyncConnection, limit: int = 20) -> list[dict]:
    """Teklif verdigim ilanlar."""
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT v || coalesce(core.bid_quits((v ->> 'listing_id')::uuid), '{}') || core.bid_deal((v ->> 'listing_id')::uuid)
                                               || core.bid_share((v ->> 'listing_id')::uuid) AS v
                                          FROM core.my_bids(%s) AS v""", (limit,))
            return [{**x["v"], "state": bidder_line(x["v"])} for x in await cur.fetchall()]
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return []


async def settle_due(conn: AsyncConnection) -> int:
    """Suresi dolanlari kapatir, eski iletisim bilgilerini siler (dongu ve gece gorevi)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.biddings_due() + core.deals_follow() AS n, core.bids_forget() AS f")
            return int((await cur.fetchone())["n"])
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return 0


def face_line(v: dict) -> str:
    """Kaybedene kazanan: kisaltilmis adi (ya da sayfasinin adi) ve sarti. Koşulunda bunu okumamis kazananda bos."""
    f = v.get("winner_face") or {}
    return (f" Kazanan: {f['name'].rstrip('.')}." if f.get("name") else "") + (f" Şartı: “{f['note']}”." if f.get("note") else "")


def _kurus(n: int) -> str:
    from app.cashbook import tl as kurus
    return kurus(n)


def back_line(v: dict) -> str:
    """Geri donen teklif ucreti ve depozitodan gelen hediye."""
    share = (v.get("deposit") or {}).get("share")
    return (" Teklif ücretin krediye döndü." if v.get("fee_back") else "") + (f" Depozitosundan sana {_kurus(share)} hediye kredi verildi." if share else "")


def deposit(v: dict, have: int | None = None) -> dict | None:
    """Guvenceli ilan: ayrilmis depozito (herkese), ilan sahibine oneri ya da ekleme. have: kredisi, kurus."""
    w, d, offer = words(v), v.get("deposit"), v.get("deposit_offer")
    unit = (offer or d or {}).get("unit")
    sizes = [{"places": n, "amount": _kurus(n * unit), "enough": have is not None and have >= n * unit} for n in offer["places"]] if offer else []
    ask = {"unit": _kurus(unit), "unit_kurus": unit, "sizes": sizes, "available": _kurus(have or 0), "terms": [
        "Seçtiğin tutar kredinden ayrılır, harcanmaz. İlanında “Güvenceli ilan” yazar.",
        "Kazanana yazdığında, teklif gelmezse, ilanı kaldırırsan ya da kazanan vazgeçerse tamamı sana döner.",
        f"Kazanana {v.get('answer_days') or 3} gün içinde yazmazsan güvenceli her teklif veren için {_kurus(unit)} yanar, kalanı sana döner. "
        "Site onlara bu tutarda hediye kredi verir. Öncesinde hatırlatırız.",
        "Seçtiğin kişi sayısı dolarsa teklif gelmeye devam eder, sonrakiler güvencesiz olur. Süre bitmeden ekleyebilirsin.",
        "İlk teklif gelene kadar vazgeçebilirsin."]} if offer else {}
    if d:
        amount, n, taken = _kurus(d["kurus"]), d.get("places"), d.get("taken") or 0
        if d.get("end"):
            burned = d.get("burned") or d["kurus"]
            return {"state": d["end"], "amount": amount, "say": f"Ayırdığın {amount} depozito sana geri döndü." if d["end"] == "back" else
                    f"Ayırdığın {amount} depozito yandı." if burned == d["kurus"] else f"Ayırdığın {amount} depozitonun {_kurus(burned)} kadarı yandı, kalanı sana döndü."}
        if v["own"]:
            say = f"Kazanana yazmazsan {f'teklif veren kişi başına {_kurus(unit)}' if n else f'ayırdığın {amount}'} yanar; öteki her durumda sana döner."
            if n:
                say += f" {n} kişilik ayırdın, {f'{taken} kişi teklif verdi' if taken else 'henüz teklif yok'}." if taken < n else f" {n} kişilik yer doldu; sonraki teklifler güvencesiz gelir."
        elif not n:
            say = f"{w['Owner']} {amount} depozito ayırdı. Kazanana yazmazsa site, teklif verenlere bu tutarı eşit bölüp hediye kredi verir."
        elif d.get("covered"):
            say = f"Teklifin güvenceli: {w['owner']} kazanana yazmazsa site sana {_kurus(unit)} hediye kredi verir."
        elif v.get("mine") or taken >= n:
            say = f"{w['Owner']} ilk {n} teklif veren için depozito ayırdı ve yerler doldu. " + (
                "Teklifin geçerli ama güvencesiz." if v.get("mine") else "Yine de teklif verebilirsin, teklifin güvencesiz olur.")
        else:
            say = f"{w['Owner']} kazanana yazmazsa site ilk {n} teklif verenin her birine {_kurus(unit)} hediye kredi verir. {n - taken} kişilik yer var."
        return {"state": "on", "amount": amount, "say": say, **({"places": n} if n else {}), **({"ask": ask} if ask else {})}
    return {"state": "offer", "ask": ask} if ask else None


def bidder_line(v: dict) -> str:
    """Teklif verene durum cumlesi."""
    st, top, own, w = v["status"], tl(v.get("top") or 0), tl(v.get("mine") or 0), words(v)
    if st == "open":
        return f"{w['top']} senin: {own}." if v.get("leading") else f"Teklifin geçildi: şu an {top}, seninki {own}."
    if v.get("silent"):
        return (f"Kazanmıştın, ama {w['owner']} sana yazmadı. İş kapandı." if v.get("won") else f"{w['Owner']} kazanana yazmadı, iş tamamlanmadı.") + back_line(v)
    if o := v.get("offer"):
        if o.get("mine"):
            less = f" Son teklifin {tl(v['mine'])} idi; kazanıp bırakanın tekliflerini saymadım, o olmasaydı bu tutar yetecekti." if v.get("mine") not in (None, o["amount"]) else ""
            return f"Kazananla olmadı, sıra sende: {tl(o['amount'])} teklifinle {'işi' if v.get('best') == 'low' else 'ürünü'} almak ister misin?{less} Cevap için son an: {until(o, 'by')}."
    if v.get("quit") and st == "dropped":
        return ("Kazanmıştın, ama " if v.get("won") else "") + f"{w['owner'] if v.get('won') else w['Owner']} vazgeçti, iş kimseyle sürmedi." + back_line(v)
    if v.get("fail") and not (v.get("won") and st in ("won", "sold")):
        return f"Kazanmıştın, iş tamamlanmadı: {fail_line(v)}" + back_line(v)
    if v.get("walked") and not (v.get("won") and st in ("won", "sold")):
        return ("Kazanmıştın, yazılana cevap vermedin; iş senden çıktı." if v.get("lapsed") == "reply" else "Kazanmıştın, vazgeçtin." if v["walked"] == "bidder" else f"Kazanmıştın; {w['owner']} seninle tamamlanmadığını söyledi.") + back_line(v)
    if v.get("won"):
        own = tl(deal_price(v))
        if st == "dropped" and v.get("lapsed"):
            return "Sonucu iki taraf da bildirmedi, iş kapandı."
        return {"won": w["won"].format(own) + " " + (deal_say(v) or f"{w['Owner']} sana buradan yazacak."), "sold": w["sold"].format(own),
                "dropped": "Kazanmıştın, ama iş tamamlanmadı."}.get(st, "Kapandı.")
    return {"cancelled": f"{w['Owner']} ilanı kaldırdı. Teklifin düştü." + back_line(v), "dropped": "Başkası kazandı, iş tamamlanmadı." + back_line(v)}.get(st, f"Başkası kazandı: {top}." + face_line(v))


# ---------------------------------------------------------------------------
# Anlasma: yazisma, sira, iki onayli kosullar (147)
# ---------------------------------------------------------------------------
def turn_of(v: dict) -> dict:
    return (v.get("talk") or {}).get("turn") or {}


def _moment(iso: str) -> str:
    return until({"t": iso}, "t")


def term_lines(agree: list[dict] | None, terms: dict | None) -> list[dict]:
    """Kosullar ekrandaki gibi; adi ve turu islem kaydindan (bid.agree)."""
    say = {"time": _moment, "money": tl, "text": str}
    return [{"label": a["label"], "value": say[a["input"]](terms[a["id"]])} for a in agree or [] if (terms or {}).get(a["id"]) is not None]


def _said(lines: list[dict]) -> str:
    return ", ".join(f"{x['label']}: {x['value']}" for x in lines)


def deal_price(v: dict) -> int:
    """Isin tutari: iki onayla degistiyse yenisi."""
    agreed = (v.get("talk") or {}).get("agreed") or {}
    return next((agreed[a["id"]] for a in v.get("agree") or [] if a["input"] == "money" and a["id"] in agreed), v.get("mine") or v.get("top") or 0)


# ---------------------------------------------------------------------------
# Islem ucreti: iki taraftan esit, is tamamlaninca (149)
# ---------------------------------------------------------------------------
async def share_now(conn: AsyncConnection, r: dict) -> str | None:
    """Yayinlamadan once: bugunku fiyata gore kosul; ilan yayinlaninca donar."""
    a = actions.get(kind_of(r))
    return shares.line(await shares.today(conn, a.share), "requester") if a and a.share else None


def share_said(v: dict) -> str:
    """Bakanin payinin son durumu."""
    s = v.get("share") or {}
    return {"held": "İşlem ücreti olarak ayırdığın {} iş bitene kadar bekliyor.", "taken": "İşlem ücretin {} kesildi.",
            "back": "İşlem ücreti olarak ayırdığın {} sana geri döndü."}.get(s.get("state") or "", "").format(_kurus(s["kurus"]) if s.get("kurus") else "")


async def share_ask(conn: AsyncConnection, v: dict) -> dict | None:
    """Yazmadan once ayrilacak pay: tutar, kredisi yetiyor mu, neyi kabul ettigi."""
    s = v.get("share") or {}
    if not (due := s.get("due")):
        return None
    have = await _credit(conn)
    return {"amount": _kurus(due), "amount_kurus": due, "enough": have >= due, "available": _kurus(have),
            "say": f"Yazışmaya başlamak için {_kurus(due)} işlem ücretini ayır. Karşı taraf da aynı tutarı ayırır." if len(s["who"]) > 1 else f"Yazışmaya başlamak için {_kurus(due)} işlem ücretini ayır.",
            "terms": [*shares.rules(s, (v.get("talk") or {}).get("side") or ("requester" if v["own"] else "provider")),
                      "“Olmadı” sorusuna hiç cevap vermeyen, söyleneni kabul etmiş sayılır."]}


def fail_line(v: dict) -> str:
    """Isin hangi sozle kapandigi ve kimin kaydina gectigi, bakana gore (148)."""
    f = v["fail"]
    at = None if not f.get("fault") else (f["fault"] == "requester") == v["own"]
    return f"“{f['label']}”. " + {
        "split": "Sözleriniz çelişti, kimsenin kaydına geçmedi.", "open": "Söze cevap verilmedi, kimsenin kaydına geçmedi."}.get(
        f["how"], "Kimsenin kaydına geçmedi." if at is None else ("Cevap verilmediği için söz kabul edildi; " if f["how"] == "silent" else "") +
        (f"sonraki {'ilanlarında' if v['own'] else 'tekliflerinde'} görünür." if at else f"karşı tarafın sonraki {'tekliflerinde' if v['own'] else 'ilanlarında'} görünür."))


def deal_say(v: dict) -> str:
    """Siradaki adim, onu kimin atacagi: bakan kisiye gore tek cumle."""
    t, side = turn_of(v), (v.get("talk") or {}).get("side")
    other = ((v.get("winner") or {}).get("name") or "Kazanan") if v["own"] else words(v)["Owner"]
    mine = t.get("who") in (side, "both")
    by = f"{until(v, 'answer_by')} saatine kadar " if v.get("answer_by") else ""
    if (v.get("talk") or {}).get("split"):
        return "Sözleriniz çelişti. Konuşup yeni gün önerebilirsiniz. Olmuyorsa işi anlaşmazlıkla kapat; kimsenin kaydına geçmez."
    claim = ((v.get("talk") or {}).get("offer") or {}).get("claim")
    return {
        "claim": f"{other} “{claim}” dedi. Doğru mu? Cevap vermezsen söz kabul edilmiş sayılır" + ("; ayırdığın işlem ücreti kesilebilir." if (v.get("share") or {}).get("state") == "held" else ".") if mine else f"“{claim}” dedin. {other} cevap verecek, vermezse iş bu sözle kapanır.",
        "write": f"Sıra sende: {by}ona yaz." + (" Yazmazsan iş kapanır." if by else "") if mine else f"{other} {by}sana yazacak. İstersen önce sen yaz.",
        "reply": f"{other} sana yazdı, cevabını bekliyor." if mine else f"Yazdın, {other} henüz cevap vermedi. Vermezse hatırlatırım.",
        "offer": f"{other} bir öneri yaptı, cevabın bekleniyor." if mine else f"Önerine {other} cevap verecek.",
        "day": "Gün henüz belli değil. Konuşmadan gün öner, öteki onaylayınca kesinleşir.",
        "wait": f"Gün belli: {_moment(t['since'])}. O gün geçince nasıl gittiğini sorarım." if t.get("why") == "wait" else "",
        "shut": "Konuşma bir şikâyet üzerine kapatıldı. Anlaşma sürüyorsa bitince onayla, sürmüyorsa işi bırak.",
        "done": "Anlaştığınız gün geçti. Olduysa onayla, olmadıysa konuşmadan yeni gün öner.",
        "confirm": f"{other} tamamlandığını bildirdi. Senin onayın bekleniyor." if mine else f"Onayını verdin. {other} da onaylayınca iş kapanır.",
    }.get(t.get("why") or "", "")


def with_talk(v: dict) -> dict:
    """Ekrana giden konusma bilgisi: siradaki adimin cumlesi ve iki onayli kosullar yazili gelir."""
    t = v.get("talk")
    return {**v, "talk": {**t, "say": deal_say(v) if v["status"] == "won" else "", "agreed_lines": term_lines(v.get("agree"), t.get("agreed"))}} if t else v


def _deal_notice(v: dict) -> tuple[str, str] | None:
    """Yazismadan dogan haber: gelen oneri, onerine gelen cevap, hatirlatma. Okunmamis mesajin kendi haberi ayridir (news._talks)."""
    talk, t = v.get("talk") or {}, turn_of(v)
    side, told, o, a = talk.get("side"), talk.get("told") or 0, talk.get("offer"), talk.get("answer")
    other = ((v.get("winner") or {}).get("name") or "Kazanan") if v["own"] else words(v)["Owner"]
    if o and o["side"] != side and o.get("claim"):
        return f"claim:{o['id']}:{told}", deal_say(v)
    if o and o["side"] != side and t.get("why") != "shut":
        return f"offer:{o['id']}:{told}", f"{other} önerdi: {_said(term_lines(v.get('agree'), o['terms']))}. " + ("Hâlâ cevabını bekliyor." if told else "Kabul ediyor musun?")
    if told and (t.get("who") in (side, "both") or told > 1):
        tail = {"reply": " Yine ses çıkmazsa işi bırakmış sayılır." if v["own"] else " Cevap vermezsen işi bırakmış sayılırsın.",
                "confirm": " Cevap gelmezse iş onaylayanın sözüyle kapanır."}.get(t["why"], " Ses çıkmazsa iş sonuçsuz kapanır.") if told > 1 else ""
        return f"turn:{t['why']}:{t['since']}:{told}", deal_say(v) + tail
    if a and a["side"] != side and not o and a.get("claim"):
        return f"answer:{a['id']}", f"{other} “{a['claim']}” sözüne katılmadı. {deal_say(v)}"
    if a and a["side"] != side and not o and t.get("why") in ("day", "wait", "reply", "write"):
        return f"answer:{a['id']}", f"{other} önerini {'kabul etti' if a['yes'] else 'kabul etmedi'}. {deal_say(v)}"
    return None


def owner_line(v: dict) -> str | None:
    """Ilan sahibine surerken durum cumlesi."""
    if v["status"] != "open":
        return None
    low = v.get("best") == "low"
    if not v["bids"]:
        return f"Teklifler {tl(v['start'])} {'tavanından aşağı inecek' if low else 'ile açılacak'}. İlk teklifi bekliyorum."
    return f"{v['bids']} teklif geldi. {'En düşük' if low else 'En yüksek'}: {tl(v['top'])}."


def next_line(v: dict) -> str | None:
    """Kazananla olmadiktan sonra ilan sahibine durum cumlesi (145)."""
    if o := v.get("offer"):
        return f"Sıradaki teklifin sahibine soruldu: {tl(o['amount'])}. Cevabını bekliyorum."
    if v["status"] != "dropped" or not v["own"]:
        return None
    if v.get("fail"):
        return f"Kazananla olmadı: {fail_line(v)} " + (f"Sıradaki en iyi teklif {tl(v['next_top'])}; istersen ona soralım." if v.get("next_left") else "Sırada başka teklif yok, yeniden yayınlayabilirsin.")
    return f"Kazananla olmadı. Sıradaki en iyi teklif {tl(v['next_top'])}; istersen ona soralım." if v.get("next_left") else "Kazananla olmadı, sırada başka teklif yok. Yeniden yayınlayabilirsin."


def facts(v: dict) -> dict:
    """Isin ekranini kuran modele giden durum (live.py): tutar ve bitis buradan gelir, model tahmin etmez."""
    low = v.get("best") == "low"
    return {"yontem": "en düşük teklif kazanır" if low else "en yüksek teklif kazanır", "teklif_sayisi": v["bids"],
            "tavan" if low else "baslangic": tl(v["start"]), **({"en_dusuk" if low else "en_yuksek": tl(v["top"])} if v.get("top") else {}), "biter": until(v)}


def screen_say(v: dict) -> str:
    """Isin ekraninda vekilin cumlesi: kac teklif, en iyisi, ne zaman biter, sonra ne olur."""
    return f"{owner_line(v)} Bitiş: {until(v)}. O zaman kazananla burada yazışırsınız."


# ---------------------------------------------------------------------------
# Haber: karsi tarafin yaptigi ya da surenin bitmesiyle degisen durum, iki tarafa da bir kez soylenir
# ---------------------------------------------------------------------------
def notice(v: dict) -> tuple[str, str] | None:
    """(durumun anahtari, cumle). Is siradakine gectiyse (145) ayni durum yeni haberdir: anahtara kacinci tur oldugu eklenir."""
    n = _notice(v)
    return (f"{n[0]}:{v['round']}", n[1]) if n and v.get("round") and v["status"] != "open" else n


def _notice(v: dict) -> tuple[str, str] | None:
    """(durumun anahtari, cumle). Her zaman su anki durumdan kurulur: eski haber gorunmez. Kisinin kendi yaptigi haber degildir."""
    st, w, low = v["status"], words(v), v.get("best") == "low"
    name = "Ters ihalen" if low else "Açık artırman"
    top = tl(v.get("top") or 0)
    steps = (v.get("steps") or {}).get("steps") or []
    cur = next((s for s in steps if s["id"] == v["steps"].get("current")), None)
    if st == "won" and (n := _deal_notice(v)):
        return n
    if v["own"]:
        if st == "open":
            return (f"bid:{v['bids']}", f"{owner_line(v)} Bitiş: {until(v)}.") if v["bids"] else None
        who = (v.get("winner") or {}).get("name") or "Kazanan"
        if st == "won" and cur and cur["provider"] and not cur["requester"]:
            return f"step:{cur['id']}", f"{who} “{cur['label']}” adımını onayladı. Senin onayın bekleniyor."
        if st == "won" and v.get("nudged"):
            return "nudge", f"{who} hâlâ yazmanı bekliyor. {until(v, 'answer_by')} saatine kadar yazmazsan iş kapanır ve bu, sonraki ilanlarında görünür."
        if v.get("silent"):
            return "silent", "Kazanana yazmadın; iş kapandı. Teklif verenlerin ücreti geri döndü." + (" " + deposit(v)["say"]
                              if (v.get("deposit") or {}).get("end") == "shared" else "") + " İstersen yeniden yayınlayabilirsin."
        if st == "won" and v.get("denied"):
            return "denied", f"{who} ona ulaşmadığını söyledi. İşinden yaz; görüşmezseniz bu, sonraki ilanlarında görünür."
        if st == "dropped" and v.get("offer"):
            return None                           # kendi sordurdu; cevap gelince duyar
        if st == "dropped" and v.get("fail"):
            return "fail", f"{who} ile iş tamamlanmadı: {fail_line(v)} " + (f"Sıradaki en iyi teklif {tl(v['next_top'])}; istersen ona soralım." if v.get("next_left") else "İstersen yeniden yayınlayabilirsin.")
        if st == "dropped" and v.get("next_left"):
            return "dropped", f"{'Kazanan cevap vermedi' if v.get('lapsed') == 'reply' else 'Bu kişiyle olmadı' if v.get('round', 0) > 1 else 'Kazanan vazgeçti'}. Sıradaki en iyi teklif {tl(v['next_top'])}; istersen ona soralım."
        if st == "dropped" and v.get("round", 0) > 1:
            return "none_left", "Sıradaki teklif verenlerle de olmadı. İstersen yeniden yayınlayabilirsin."
        if v.get("lapsed") and st in ("dropped", "sold"):
            return f"lapsed:{v['lapsed']}", {"reply": "Kazanan yazdığına cevap vermedi, sırada başka teklif yok. İstersen yeniden yayınlayabilirsin.",
                                             "confirm": "Karşı taraf cevap vermedi; iş, tamamlandığını bildiren tarafın sözüyle kapandı."}.get(v["lapsed"], "Sonucu iki taraf da bildirmedi, iş kapandı.")
        return {"won": ("won", f"{name} bitti: {who} {top} ile kazandı. " + (f"{until(v, 'answer_by')} saatine kadar işinden ona yaz." if v.get("answer_by") else "İşinden ona yazabilirsin.")),
                "sold": ("sold", f"{who} son adımı da onayladı. İş tamamlandı."),
                "unsold": ("unsold", f"{name} bitti, teklif gelmedi."),
                "dropped": ("dropped", "Kazanan vazgeçti, iş tamamlanmadı. İstersen yeniden yayınlayabilirsin.")}.get(st)
    if not v.get("mine"):
        return None
    if st == "open":
        return None if v.get("leading") else (f"outbid:{v['top']}", f"{bidder_line(v)} Yeniden teklif verebilirsin. Bitiş: {until(v)}.")
    if st == "cancelled":
        return "cancelled", bidder_line(v)
    if v.get("silent"):
        return "silent", bidder_line(v)
    if (v.get("offer") or {}).get("mine"):
        return "offer", bidder_line(v)
    if v.get("can_deny"):
        return "talked", (f"{w['Owner']} seninle görüştüğünü söyledi. Sana ulaşmadıysa bildir." if not v.get("walked") else
                          f"{w['Owner']} işin seninle tamamlanmadığını söyledi. Doğru değilse 3 gün içinde bildir; yoksa sonraki tekliflerinde ilan sahiplerine görünür.")
    if v.get("quit"):
        return "quit", bidder_line(v)
    if v.get("fail") and st != "won" and not (v.get("won") and st == "sold"):
        return "fail", bidder_line(v)
    if v.get("walked") == "bidder" and not v.get("won"):
        return None                               # kendisi birakti; sonrasi onu ilgilendirmez
    if not v.get("won"):
        return "lost", f"{'Ters ihale' if low else 'Açık artırma'} bitti. {bidder_line(v)}"
    if st == "won" and cur and cur["requester"] and not cur["provider"]:
        return f"step:{cur['id']}", f"{w['Owner']} “{cur['label']}” adımını onayladı. Senin onayın bekleniyor."
    return st, bidder_line(v)


async def _seen(conn: AsyncConnection, owner_id: UUID) -> dict[str, str]:
    cur = await conn.execute("""SELECT DISTINCT ON (payload ->> 'listing_id') payload ->> 'listing_id' AS l, payload ->> 'key' AS k FROM core.events
                                 WHERE owner_id = %s AND kind = 'bid_news_seen' ORDER BY payload ->> 'listing_id', created_at DESC, id DESC""", (owner_id,))
    return {r["l"]: r["k"] for r in await cur.fetchall()}


async def news(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Teklif topladigim ve teklif verdigim ilanlarda henuz gormedigim degisiklikler. open: suren bir teklif var mi."""
    cur = await conn.execute("""SELECT id, constraints FROM core.intents WHERE owner_id = %s AND constraints ? 'bid' AND constraints ? 'listing_id'
                                   AND updated_at > now() - make_interval(days => %s) ORDER BY updated_at DESC LIMIT 20""", (owner_id, NEWS_DAYS + 14))
    found = [(f"/is/{r['id']}", v) for r in await cur.fetchall() if (v := await for_job(conn, r)) and v["own"]]
    found += [(f"/is/{v['listing_id']}", v) for v in await mine(conn)]
    if not found:
        return {"news": [], "open": False}
    old, seen = datetime.now(timezone.utc) - timedelta(days=NEWS_DAYS), await _seen(conn, owner_id)
    return {"open": any(v["status"] in ("open", "won") for _, v in found),
            "news": [{"listing_id": v["listing_id"], "title": v["title"], "say": n[1], "key": n[0], "href": href} for href, v in found
                     if datetime.fromisoformat(v["ends_at"]) > old and (n := notice(v)) and seen.get(v["listing_id"]) != n[0]][:NEWS_MAX]}


async def mark(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, v: dict | None = None) -> None:
    """Kisi su anki durumu gordu (sayfasini acti, "Tamam" dedi ya da degisikligi kendisi yapti): ayni durum bir daha haber olmaz."""
    v = v or await view(conn, listing_id)
    n = notice(v) if v else None
    if n and (await _seen(conn, owner_id)).get(str(listing_id)) != n[0]:
        await conn.execute("""INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
                              VALUES (%s, 'user', 'app', 'internal', 'bid_news_seen', %s)""", (owner_id, Jsonb({"listing_id": str(listing_id), "key": n[0]})))


def terms(v: dict) -> list[str]:
    """Teklif vermeden once gorulen kosullar."""
    low = v.get("best") == "low"
    out = [f"Süre bitince en düşük teklifi veren işi alır. Teklifler {tl(v['step'])} ya da daha fazla düşer." if low
           else f"Süre bitince en yüksek teklifi veren alır. Teklifler {tl(v['step'])} ya da daha fazla artar.",
           "Teklifini geri çekemezsin; başkası geçince teklifin düşer."]
    if v.get("extend"):
        out.append(f"Son {v['extend']} dakikada teklif gelirse süre {v['extend']} dakikaya uzar.")
    out.append(f"{'Alıcı' if low else 'Satıcı'} adını görmeden teklifini, saatini ve burada tamamladığın iş sayısını görür.")
    out.append("Kazanırsan kısaltılmış adını (“Mehmet K.”; yayında tek sayfan varsa onun adını), tutarını ve şartını öteki teklif verenler de görür.")
    out.append("Kazanıp vazgeçersen ya da işi tamamlamazsan bunu sonraki tekliflerinde ilan sahipleri görür.")
    out.append("Numaran kimseye gösterilmez. Kazanırsan karşı tarafla burada yazışırsın; gün, tutar ve şart değişikliği iki tarafın onayıyla olur.")
    out.append("Yazışma işin kaydıdır: yalnız ikiniz görürsünüz, şikâyet olursa biz de bakarız. Yazılana hiç cevap vermezsen işi bırakmış sayılırsın.")
    out.append("Kazananla olmazsa sırası gelen teklif verene sorulur; kabul edip etmemek sana kalır, yeniden ücret alınmaz.")
    if fee_line := shares.line(v.get("share"), "provider"):
        out.append(fee_line)
    out.append("Kazanırsan tutar sonradan sıradaki teklifin gerisine düşürülemez." if not low else "Kazanırsan tutar sonradan sıradaki teklifin üstüne çıkarılamaz.")
    keep = "o para bizden geçmez" if fee_line else "biz o paradan pay almayız"
    return [*out, f"Kazanırsan tam adını yalnız alıcı görür. Ödemeyi sana o yapar; {keep}." if low
            else f"Kazanırsan tam adını yalnız satıcı görür. Ödemeyi ona yaparsın; {keep}."]


# ---------------------------------------------------------------------------
# Teklif ve teslim
# ---------------------------------------------------------------------------
_SAID = {
    "teklif: numara farkli": ("Doğruladığın numarayı yaz. Numaran kimseye gösterilmez.", 422),
    "teklif: bilgiler gecersiz": ("Adını ve numaranı kontrol et.", 422),
    "teklif: bitti": ("Teklif süresi bitti.", 409),
    "teklif: kendi ilanin": ("Kendi ilanına teklif veremezsin.", 403),
    "teklif: en yuksek senin": ("Öndeki teklif zaten senin.", 409),
    "teklif: daha dusuk olmaz": ("Daha düşük teklif verilemez.", 409),
    "teklif: ucret": ("Bu ilanda teklif ücreti var. Sayfayı yenile, tutarı görüp onayla.", 402),
    "teklif: ilan bulunamadi": ("Bu ilan artık yayında değil.", 404),
    "teklif: sira gecti": ("Bu teklif artık geçerli değil: süresi doldu ya da ilan sahibi beklemeyi bıraktı.", 409),
    "ucret: once ayrilir": ("Önce konuşmadan işlem ücretini ayır, sonra onayla.", 402),
    "teklif: siradaki yok": ("Sırada başka teklif kalmadı. İstersen yeniden yayınlayabilirsin.", 409),
    "teklif: depozito kalir": ("Teklif geldi; depozito artık iş bitene kadar ayrılı kalır.", 409),
    "teklif: tutar gecersiz": ("Tutar geçerli değil.", 422),
    "adim: is bu asamada degil": ("Bu iş artık bu adımda değil. Sayfayı yenile.", 409),
    "adim: sirasi degil": ("Önce önceki adım tamamlanmalı.", 409),
    "teklif: kisi sayisi": ("Seçenekler değişti. Sayfayı yenileyip kaç kişilik ayıracağını yeniden seç.", 409),
    "adim: bu taraf onaylamaz": ("Bu adımı ilan sahibi onaylar.", 403),
    "adim: onaylanan eslesme reddedilemez": ("Onayladığın alışverişten buradan vazgeçilmez; ilan sahibiyle konuş.", 409),
}


def db_error(e: errors.Error) -> FlowError:
    msg = (e.diag.message_primary or "").strip()
    if e.sqlstate == "N3B01":
        return FlowError(f"Şu an en {'çok' if msg == 'teklif: yuksek' else 'az'} {tl(int(e.diag.message_detail or 0))} yazabilirsin.", 409)
    if msg == "teklif: numarani dogrula":
        err = FlowError("Teklif vermek için numaranı bir kez doğrula.", 403)
        err.__cause__ = PhoneRequired(msg)
        return err
    if msg in _SAID:
        return FlowError(*_SAID[msg])
    if str(e.sqlstate or "").startswith("N3K"):      # ucret: kredi defterinin kendi cumleleri
        from app.credit import _err
        return _err(e)
    raise e


class BidIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_id: UUID
    amount: int = Field(ge=1, le=MAX_TRY)
    contact: dict
    phone_hash: str
    note: str | None = Field(default=None, min_length=1, max_length=300)
    fee_kurus: int | None = Field(default=None, ge=1)


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_id: UUID
    step: str = Field(pattern=r"^[a-z][a-z0-9_]{1,29}$")
    decision: str = Field(pattern=r"^(confirm|decline)$")


@register("place_bid", Level.L3, BidIn, "sureli ilana teklif: geri cekilmez, sure bitince en iyi teklif kazanir (acik onay)")
async def _place(ctx: ToolContext, a: BidIn) -> str:
    try:
        async with ctx.conn.transaction():
            cur = await ctx.conn.execute("SELECT core.bid_place(%s, %s, %s, %s, %s, %s, %s) AS r",
                                         (a.listing_id, a.amount, Jsonb(a.contact), bytes.fromhex(a.phone_hash), TERMS_VERSION, a.note, a.fee_kurus))
            return str((await cur.fetchone())["r"])
    except errors.UndefinedFunction as e:
        raise FlowError("Teklif toplama henüz kurulmadı.", 503) from e
    except errors.UniqueViolation as e:
        raise FlowError("Aynı anda aynı teklif geldi. Yeniden dene.", 409) from e
    except errors.Error as e:
        raise db_error(e) from e


@register("bid_step", Level.L3, StepIn, "kazananin teslim adimini onaylamasi ya da vazgecmesi (acik onay)")
async def _step(ctx: ToolContext, a: StepIn) -> None:
    try:
        async with ctx.conn.transaction():
            await ctx.conn.execute("SELECT core.bidding_step(%s, %s, %s)", (a.listing_id, a.step, a.decision))
    except errors.Error as e:
        raise db_error(e) from e


class NextIn(BaseModel):
    listing_id: UUID
    on: bool


class OfferIn(BaseModel):
    listing_id: UUID
    yes: bool


@register("bid_next", Level.L2, NextIn, "kazananla olmayinca siradaki teklif sahibine sordurmak ya da sormayi birakmak")
async def _next(ctx: ToolContext, a: NextIn) -> None:
    await _call(ctx, "SELECT core.bid_next_ask(%s, %s)", (a.listing_id, a.on))


@register("bid_offer", Level.L3, OfferIn, "sirasi gelen teklif sahibinin isi kabul etmesi ya da istememesi (acik onay)")
async def _offer(ctx: ToolContext, a: OfferIn) -> None:
    await _call(ctx, "SELECT core.bid_offer_answer(%s, %s)", (a.listing_id, a.yes))


async def _call(ctx: ToolContext, sql: str, args: tuple) -> None:
    try:
        async with ctx.conn.transaction():
            await ctx.conn.execute(sql, args)
    except errors.UndefinedFunction as e:
        raise FlowError("Bu adım henüz kurulmadı.", 503) from e
    except errors.Error as e:
        raise db_error(e) from e


class DepositIn(BaseModel):
    listing_id: UUID
    on: bool
    kurus: int | None = Field(default=None, ge=1)
    places: int | None = Field(default=None, ge=1, le=100)


@register("bid_deposit", Level.L3, DepositIn, "ilan sahibinin depozito ayirmasi ya da ilk teklif gelmeden vazgecmesi (acik onay)")
async def _deposit(ctx: ToolContext, a: DepositIn) -> None:
    await _call(ctx, "SELECT core.bid_deposit_set(%s, %s, %s, %s)", (a.listing_id, a.on, a.kurus, a.places))


async def _run(conn: AsyncConnection, owner_id: UUID, verified: bool, tool: str, args: dict) -> None:
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, user_confirmed=True, actor="user")
    try:
        await run_tool(ctx, tool, args)
    except PhoneRequired as e:
        raise FlowError("Devam etmek için numaranı bir kez doğrula.", 403) from e
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e


async def place(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, amount: int, name: str, phone_e164: str,
                note: str | None = None, fee_kurus: int | None = None) -> dict:
    """Teklif ver. fee_kurus: kisinin gorup onayladigi teklif ucreti. Kimlik denetimi ve tutar kurali veritabanindadir; donus guncel durum."""
    from app.cards.schema import _check_text
    from app.rooms import scan
    from app.tools.dilim1 import phone_hmac

    if not verified:      # numara dogrulanmadan karsilastirilmaz: pencere acilir, istek yinelenir
        raise FlowError("Teklif vermek için numaranı bir kez doğrula.", 403) from PhoneRequired("telefon")
    who = " ".join(name.split())[:60]
    try:
        _check_text(who)
    except ValueError as e:
        raise FlowError("Adına bağlantı yazılamaz.", 422) from e
    note = " ".join((note or "").split())[:300] or None
    if note and set(scan(note)) & {"phone", "email", "iban", "link"}:      # kazanmadan iletisim acilmaz
        raise FlowError("Şartına numara, e-posta, IBAN ya da bağlantı yazılamaz. Kazanırsan burada yazışırsınız.", 422)
    await _run(conn, owner_id, verified, "place_bid", {
        "listing_id": listing_id, "amount": amount, "contact": {"name": who, "phone": phone_e164}, "phone_hash": phone_hmac(phone_e164).hex(),
        "note": note, "fee_kurus": fee_kurus})
    return await public(conn, listing_id)


async def confirm(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, step: str, decision: str) -> dict:
    await _run(conn, owner_id, verified, "bid_step", {"listing_id": listing_id, "step": step, "decision": decision})
    await mark(conn, owner_id, listing_id)
    return await public(conn, listing_id)


async def deposit_set(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, on: bool, kurus: int | None, places: int | None = None, *, verified: bool) -> dict:
    """Ilan sahibi kac kisilik depozito ayirir ya da ilk teklif gelmeden vazgecer. kurus: gorup onayladigi kisi basi tutar."""
    await _run(conn, owner_id, verified, "bid_deposit", {"listing_id": listing_id, "on": on, "kurus": kurus, "places": places})
    return await public(conn, listing_id)


async def next_ask(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, on: bool, *, verified: bool) -> dict:
    """Ilan sahibi: siradaki en iyi teklifin sahibine sor ya da sormayi birak (145)."""
    await _run(conn, owner_id, verified, "bid_next", {"listing_id": listing_id, "on": on})
    await mark(conn, owner_id, listing_id)
    return await public(conn, listing_id)


async def offer_answer(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, yes: bool, *, verified: bool) -> dict:
    """Sirasi gelen teklif sahibi: kabul ya da istemiyorum."""
    await _run(conn, owner_id, verified, "bid_offer", {"listing_id": listing_id, "yes": yes})
    await mark(conn, owner_id, listing_id)
    return await public(conn, listing_id)


async def talked(conn: AsyncConnection, owner_id: UUID, listing_id: UUID, called: bool = True) -> dict:
    """Ilan sahibi ya da kazanan "gorustuk" dedi: is cevapsizliktan kapanmaz. Kazanan called=False ile "beni aramadi" der."""
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.bidding_talked(%s, %s)", (listing_id, called))
    except errors.UndefinedFunction as e:
        raise FlowError("Bu adım henüz kurulmadı.", 503) from e
    except errors.Error as e:
        raise db_error(e) from e
    await mark(conn, owner_id, listing_id)
    return await public(conn, listing_id)


async def _credit(conn: AsyncConnection) -> int:
    return (await (await conn.execute("SELECT (core.credit_balance() ->> 'available_kurus')::int AS n")).fetchone())["n"] or 0


async def fee(conn: AsyncConnection, listing_id: UUID) -> dict | None:
    """Teklif verirken odenecek ucret (core.bid_fee), ekrandaki cumlesiyle; ucret yoksa None."""
    try:
        async with conn.transaction():
            f = (await (await conn.execute("SELECT core.bid_fee(%s) AS f", (listing_id,))).fetchone())["f"]
            if f["state"] not in ("due", "free"):
                return None
            have = await _credit(conn)
    except (errors.UndefinedFunction, errors.UndefinedTable, errors.InvalidAuthorizationSpecification):
        return None
    amount = _kurus(f["amount_kurus"])
    if f["state"] == "free":
        return {"state": "free", "amount": amount, "say": f"Teklif ücreti {amount}, bu teklifte alınmaz: ilk {f['first']} ilan ücretsiz, {f['left']} hakkın var."}
    return {"state": "due", "amount": amount, "amount_kurus": f["amount_kurus"], "enough": have >= f["amount_kurus"], "available": _kurus(have),
            "say": f"Teklif ücreti {amount}. Bu ilanda bir kez alınır, yeniden teklif vermek ücretsizdir. İlan kaldırılırsa ya da ilan sahibi kazanana yazmazsa krediye döner. Kazananla işi yarıda bırakırsa da döner."}


async def public(conn: AsyncConnection, listing_id: UUID, viewer: UUID | None = None) -> dict:
    """Ilan sayfasindaki teklif bolumu: durum, kosullar, bakanin kendi yeri. viewer: sayfasi acik olan taraf, durumu gordu."""
    v = await view(conn, listing_id)
    if v is None:
        raise FlowError("Bu ilan artık yayında değil.", 404)
    if viewer and (v["own"] or v.get("mine")):
        await mark(conn, viewer, listing_id, v)
    return await shown(conn, listing_id, v)


async def shown(conn: AsyncConnection, listing_id: UUID, v: dict) -> dict:
    """Ilan sayfasindaki teklif bolumu; teklif verebilecek kisiye ucretiyle, ilan sahibine depozito onerisiyle."""
    if v.get("deposit_offer"):
        v = {**v, "deposit_have": await _credit(conn)}
    return face(v) | ({"fee": f} if v["status"] == "open" and not v["own"] and (f := await fee(conn, listing_id)) else {})


def face(v: dict) -> dict:
    d = deposit(v, v.get("deposit_have"))
    v = with_talk(v)
    return {"best": "high", **{k: x for k, x in v.items() if k not in ("winner", "deposit", "deposit_offer", "deposit_have")}, "terms": terms(v),
            **({"deposit": d} if d else {}),
            **({"line": bidder_line(v)} if v.get("mine") else {})}
