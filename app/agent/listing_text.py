"""Ilan, talep ve sayfa metni: model onerir, cekirdek denetler, sahibi onaylar (Anayasa 13.15).

- Modele yalniz karsi tarafin zaten gorecegi bilgiler gider ("karsi tarafa gider" isaretli cevaplar, islem, il/ilce);
  tutar, serbest metin, ilk cumle, resim ve kimlik gitmez.
- Model her cumlenin hangi bilgiden geldigini soyler. Cekirdek cumleyi o bilgiyle karsilastirir (check_line): kaynagi
  olmayan sayi, ad ya da iddia tasiyan cumle atilir. Kurulacak cumle kalmazsa oneri yoktur, uydurulmaz.
- Onaylanan metin cumle cumle kaynagiyla saklanir: sahibi sonra bir bilgiyi degistirirse o bilgiye dayanan cumle
  yayindan kendiliginden cikar (current).
- Eksik bilgi sorulari yalniz tanimli sorulardan gelir (turun alanlari, tur x islem sablonu); model yalniz siralar.

Isin `constraints.text` alani: {"sig", "lines": [{"t", "from"}], "seen": {id: deger}, "ask": [id], "passed": [id], "v",
"by", "ok", "off"};
`prev`: "yeniden yaz" istenince, yeni oneri onaylanana kadar gecerli kalan onceki onayli hal.
Burada hicbir sektor, tur ya da islem adi yazmaz.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app import actions, catalog, seo
from app.agent import listing_card, listing_face, prompts, templates
from app.agent.flow import FlowError, answer_row
from app.cards.schema import CardAnswer
from app.cards.validate import AnswerInvalid, validate_answers
from app.lexicon import TEXT, lower_tr
from app.llm.client import BudgetExceeded, call_json
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold

log = logging.getLogger("n3.text")

MAX_LINES, LINE_MAX, LINE_MIN = 6, 220, 8
OWN_MIN, OWN_MAX = 10, 600
MIN_FACTS = 2            # tek bilgiden metin kurulmaz: listeyi tekrar etmekten oteye gecmez
MAX_GAPS = 3             # ayni anda gorunen; yanitlandikca ya da gecildikce tanimli sorulardan siradaki gelir
MAX_NEW_WORDS = 0        # cumlede kaynagi olmayan anlamli sozcuk: "asansörlü" tek sozcukle de uydurmadir
GAP_KINDS = ("single_select", "multi_select", "number")   # dokunarak ya da sayiyla; serbest metin paylasilmaz (NOT_SHARED)
TITLE, PLACE = "baslik", "yer"

_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"(?<!['’])\b[^\W\d_]+(?:['’][^\W\d_]+)?")     # "26'dır" ekinin kendisi sozcuk degildir
_SOFT = str.maketrans("gbd", "kpt")
_PLAIN = tuple(fold(w) for w in TEXT.plain)


# ---------------------------------------------------------------------------
# Bilgiler
# ---------------------------------------------------------------------------
def facts(r: dict) -> list[dict]:
    """Metnin dayanabilecegi bilgiler: yalniz yayinda zaten gorunecek olanlar. Tutar metne girmez (yaninda yazar)."""
    from app.agent.match import MAX_FIELDS, _area, _title

    c = r["constraints"] or {}
    m = c.get("matrix") or {}
    money = (actions.money_question(r["kind"]) or {}).get("id")
    out = [{"id": TITLE, "soru": "Konu", "cevap": " · ".join(dict.fromkeys(
        x for x in (_title(r), *(redact(str(m[k]))[:80] for k in (("need",) if c.get("product") else ("object", "need")) if m.get(k))) if x))}]
    if listing_face.name(r) and (act := listing_face.act_of(r)):      # urun adinda islem yazmaz: "Kadın tişört" · Satılık
        out.append({"id": "islem", "soru": "İşlem", "cevap": act})
    if a := _area(c):
        out.append({"id": PLACE, "soru": "Yer", "cevap": ", ".join(v for v in (a.get("district"), a["city"]) if v)})
    for a in c.get("answers") or []:
        if not a.get("shared") or a.get("id") == money or a.get("type") in ("location", "range") or a["id"] in (TITLE, PLACE):
            continue
        out.append({"id": a["id"], "soru": str(a["label"])[:80], "cevap": redact(str(a["value"]))[:200]})
    return out[:MAX_FIELDS + 3]      # ilanda gorunen her bilgi + konu, islem, yer


def _sig(fs: list[dict]) -> str:
    return hashlib.sha256(json.dumps(fs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def side(r: dict) -> str:
    from app.agent.match import side_of

    return "ilan" if side_of(r["kind"], ((r["constraints"] or {}).get("matrix") or {}).get("action")) == "supply" else "talep"


# ---------------------------------------------------------------------------
# Denetim
# ---------------------------------------------------------------------------
def _nums(text: str) -> set[str]:
    """Metindeki sayilar; binlik ayraci atilir. Yaziyla sayi da sayidir ("iki oda" -> 2)."""
    out = {re.sub(r"[.](?=\d{3}(?:\D|$))", "", n) for n in _NUM.findall(text)}
    return out | {str(TEXT.numbers[w]) for w in re.findall(r"[^\W\d_]+", lower_tr(text)) if w in TEXT.numbers}


def _backed(word: str, known: list[str]) -> bool:
    """Sozcuk bilgideki bir sozcugun cekimi ya da baglayici mi: ilk 4 harf ayni ("renk" -> "renge" yumusamasi dahil);
    kisa kokte ("ev", "kat") yalniz kisa ek kabul edilir."""
    w = word.translate(_SOFT)
    return any(w == k or w.startswith(k[:4]) and (len(k) >= 4 or len(w) - len(k) <= (4 if len(k) == 3 else 3))
               for k in (x.translate(_SOFT) for x in known) if len(k) >= 2) \
        or any(word.startswith(k) or k.startswith(word) for k in _PLAIN)


def check_line(text: str, sources: list[str], fs: dict[str, dict]) -> str | None:
    """Cumlenin yayina uygun hali; kaynaksiz bilgi tasiyorsa ya da yayinda yer alamayacak bir sey varsa None."""
    t = " ".join(str(text or "").split())
    if not LINE_MIN <= len(t) <= LINE_MAX or not sources or any(s not in fs for s in sources):
        return None
    try:
        seo.check_text(t, low=LINE_MIN, high=LINE_MAX, what="Cümle")   # iletisim, baglanti, fiyat, ozel nitelikli
    except ValueError:
        return None
    if "!" in t:
        return None
    # Konu ve yer her cumlede gecebilir; geri kalan yalniz cumlenin kendi kaynagindan
    src = " \n ".join(f"{fs[s]['soru']} {fs[s]['cevap']}" for s in dict.fromkeys([*sources, *(k for k in (TITLE, PLACE) if k in fs)]))
    if _nums(t) - _nums(src):
        return None
    low = lower_tr(t)
    for m in TEXT.claims.rx.finditer(low):
        if not re.search(r"\b" + re.escape(m.group(1)), lower_tr(src)):
            return None
    known, new = fold(src).split(), 0
    for i, m in enumerate(_WORD.finditer(t)):
        raw = re.split(r"['’]", m.group())[0]
        w = fold(raw)
        if len(w) < 3 or lower_tr(raw) in TEXT.numbers or _backed(w, known):
            continue
        if i and raw[0].isupper():      # bilgide olmayan ozel ad (marka, yer, kisi)
            return None
        new += 1
        log.debug("kaynaksiz sozcuk: %s", w)
    return t if new <= MAX_NEW_WORDS else None


def clean(data: dict | None, fs: list[dict]) -> list[dict]:
    """Modelin cevabindan denetimi gecen cumleler."""
    by = {f["id"]: f for f in fs}
    out: list[dict] = []
    rows = (data or {}).get("cumleler")
    for x in rows if isinstance(rows, list) else []:
        if not isinstance(x, dict) or len(out) == MAX_LINES:
            continue
        src = [s for s in x.get("kaynak") or [] if isinstance(s, str)] if isinstance(x.get("kaynak"), list) else []
        t = check_line(x.get("metin") if isinstance(x.get("metin"), str) else "", src, by)
        if t is None:
            log.info("ilan metni: kaynaksiz ya da uygunsuz cumle atildi")
        elif all(t != y["t"] for y in out):
            out.append({"t": t, "from": list(dict.fromkeys(src))})
    return out


def check_own(text: str) -> str:
    """Sahibinin yazdigi metin: kendi beyanidir (fiyat da yazabilir); iletisim, baglanti ve ozel nitelikli bilgi girmez."""
    from app.cards.schema import _check_text

    t = " ".join(str(text or "").split())
    if not OWN_MIN <= len(t) <= OWN_MAX:
        raise FlowError(f"Metin {OWN_MIN}-{OWN_MAX} karakter olmalı.", 422)
    if redact(t) != t or seo.LINKISH.search(t):
        raise FlowError("Metinde telefon, e-posta ya da bağlantı olamaz. İlgilenenler sana buradan ulaşır.", 422)
    if has_sensitive(t):
        raise FlowError("Metinde sağlık, siyasi görev gibi özel nitelikli bilgi olamaz.", 422)
    try:
        _check_text(t)
    except ValueError as e:
        raise FlowError("Metinde bağlantı ya da kod olamaz.", 422) from e
    return t


# ---------------------------------------------------------------------------
# Eksik bilgi sorulari
# ---------------------------------------------------------------------------
async def _candidates(conn: AsyncConnection, r: dict) -> list:
    """Tanimli ama bos kalmis sorular: once hic gosterilmeyen ve dokunarak secilenler. Kural tanimin kendisinden gelir, model soru yazmaz."""
    from app.agent import options

    c = r["constraints"] or {}
    kind, type_key = r["kind"], c.get("type")
    answers = c.get("answers") or []
    items = await templates.load(conn, kind, type_key)
    skip = templates.skip(items)
    known = {k["id"]: k["degerler"] for k in await options.known(conn, c)}
    comps = [x.component(known.get(x.id)) for x in items if x.source != "catalog" and x.status != "archived" and not x.rare]
    t = catalog.get(type_key)
    if t and kind in t.routes:
        comps = [*(listing_card.field_component(f) for f in listing_card.open_fields(type_key, answers)), *comps]
    money = (actions.money_question(kind) or {}).get("id")
    out, ids = [], set()
    for x in comps:
        if x is None or x.type not in GAP_KINDS or x.id in ids or x.id in skip or x.id == money \
                or getattr(x, "decides", False) or listing_card._asked(x.id, x.label, answers) \
                or templates.forbidden(x) or templates.hold(x):
            continue
        ids.add(x.id)
        out.append(x)
    shown = {s["id"] for s in c.get("shown") or []}
    return sorted(out, key=lambda x: (x.id in shown, x.type == "number"))[:12]


def _state(r: dict) -> dict:
    s = (r["constraints"] or {}).get("text")
    return s if isinstance(s, dict) else {}


def _fresh(s: dict) -> bool:
    """Oneri bugunku kuralla mi yazildi; onaylanmamis eski oneri kendiliginden yenilenir."""
    return s.get("by") == "user" or s.get("v") == prompts.LISTING_TEXT_VERSION


def _live_lines(s: dict, fs: list[dict]) -> list[str]:
    """Kaynagi bugun de ayni olan cumleler."""
    now, seen = {f["id"]: f["cevap"] for f in fs}, s.get("seen") or {}
    return [x["t"] for x in s.get("lines") or [] if all(i in now and now[i] == seen.get(i) for i in x["from"])]


def current(r: dict) -> str | None:
    """Yayina girecek metin: yalniz sahibinin onayladigi."""
    s = _state(r)
    if not s.get("ok") and isinstance(s.get("prev"), dict):    # yeni oneri onaylanana kadar onceki onayli metin kalir
        s = s["prev"]
    if not s.get("ok") or s.get("off"):
        return None
    if s.get("by") == "user":
        return s.get("own") or None
    return " ".join(_live_lines(s, facts(r))) or None


async def view(conn: AsyncConnection, r: dict) -> dict:
    """Yayin adimindaki metin kutusu. want: tarayici oneriyi istesin (yayin ekrani modeli beklemez)."""
    s, fs = _state(r), facts(r)
    ok, off = bool(s.get("ok")), bool(s.get("off"))
    own = s.get("by") == "user"
    lines = _live_lines(s, fs) if not own else []
    text = s.get("own") if own else " ".join(lines) or None
    same = s.get("sig") == _sig(fs)
    enough = len(fs) > MIN_FACTS       # konu her zaman vardir; en az iki de cevap ya da yer
    out = {**({"lines": lines} if lines else {}), "state": "off" if off else "on" if ok and text else "draft" if text else "none", "text": text, "by": s.get("by"),
           "want": enough and not off and not ok and not (same and _fresh(s)), "gaps": []}
    if ok and not same and not off:
        dropped = not own and len(lines) < len(s.get("lines") or [])
        out["note"] = ("Bilgilerini değiştirdin; eski bilgiye dayanan cümleyi metinden çıkardım." if dropped
                       else "Metinden sonra bilgilerini değiştirdin; metne bir göz at.")
        out["redo"] = enough
    if not ok and not off and "ask" in s:
        out["gaps"] = [x.model_dump(mode="json", by_alias=True, exclude_none=True) for x in await _gaps(conn, r, s)]
    from app.agent.match import search_view

    return {**out, "search": search_view(r)}


async def _gaps(conn: AsyncConnection, r: dict, s: dict) -> list:
    """Metni zenginlestirecek sorular: once modelin one aldiklari, sonra tanimli sorulardan siradakiler; gecilen gelmez."""
    ask, passed = s.get("ask") or [], set(s.get("passed") or [])
    left = [x for x in await _candidates(conn, r) if x.id not in passed]
    return sorted(left, key=lambda x: ask.index(x.id) if x.id in ask else len(ask))[:MAX_GAPS]


# ---------------------------------------------------------------------------
# Eylemler
# ---------------------------------------------------------------------------
async def _save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, s: dict) -> None:
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb({"text": s}), intent_id, owner_id))


async def _open(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent import match

    r = await match._intent(conn, owner_id, intent_id)
    if actions.is_setup(r["kind"]) or actions.is_plan(r["kind"]) or actions.is_record(r["kind"]):
        raise FlowError("Bu işte yayınlanan bir ilan ya da talep yok.", 409)
    if why := match._blocked(r):
        raise FlowError(why, 409)
    return r


async def ask_model(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, what: str, title: str, fs: list[dict],
                    gaps: list, have: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """(denetimi gecen cumleler, sorulacak eksikler). Model yoksa ya da hak dolduysa bos: metin uydurulmaz.
    have: metinde duran cumleler; yalniz yeni bilginin cumlesi istenir."""
    ctx = {"tur": what, "baslik": title, "bilgiler": fs, "eksikler": [{"id": x.id, "soru": x.label} for x in gaps],
           **({"mevcut": have} if have else {})}
    body = json.dumps(ctx, ensure_ascii=False)
    if has_sensitive(body):
        return [], []
    try:
        data, _ = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="listing_text",
                                  prompt_version=prompts.LISTING_TEXT_VERSION, system=prompts.LISTING_TEXT_SYSTEM, user=body)
    except BudgetExceeded:
        data = None
    want = (data or {}).get("sor")
    ids = {x.id for x in gaps}
    return clean(data, fs), [i for i in dict.fromkeys(x for x in want if isinstance(x, str)) if i in ids] \
        if isinstance(want, list) else []


def _unused(lines: list[dict], fs: list[dict]) -> list[dict]:
    used = {i for x in lines for i in x["from"]}
    return [f for f in fs if f["id"] not in used and f["id"] != TITLE]


async def suggest(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, again: bool = False) -> dict:
    """Metin onerisi. Ayni bilgilerle ikinci kez model cagrilmaz; sahibinin onayladigi metne kendiliginden dokunulmaz."""
    r = await _open(conn, owner_id, intent_id)
    s, fs = _state(r), facts(r)
    sig = _sig(fs)
    if not again and (s.get("sig") == sig and _fresh(s) or s.get("ok") or s.get("off")) or len(fs) <= MIN_FACTS:
        return await view(conn, r)
    first = "ask" not in s            # siralamayi model bir kez yapar
    gaps = await _candidates(conn, r) if first else []
    lines, ask = await ask_model(conn, owner_id, intent_id, side(r), fs[0]["cevap"], fs, gaps)
    # Metne girmeyen bilgi kaldiysa (model atladi ya da cumlesi denetimden gecmedi) yalniz onlar icin bir kez daha sorulur
    left = _unused(lines, fs)
    if lines and left:
        more, _ = await ask_model(conn, owner_id, intent_id, side(r), fs[0]["cevap"], [fs[0], *left], [], [x["t"] for x in lines])
        lines = [*lines, *(x for x in more if all(x["t"] != y["t"] for y in lines))][:MAX_LINES]
    # Yeni metin eskisinden az sey anlatiyorsa (model cevap vermedi) onceki gecerli cumleler kalir
    old = [x for x in s.get("lines") or [] if x["t"] in set(_live_lines(s, fs))]
    if not again and (s.get("seen") or {}).get(TITLE) == fs[0]["cevap"] and len(_unused(old, fs)) < len(_unused(lines, fs)):
        lines = old
    r = await _open(conn, owner_id, intent_id)      # model cevap verirken is degismis olabilir
    s = _state(r)
    if s.get("ok") and not again:
        return await view(conn, r)
    if again and not lines:           # yeni oneri cikmadi: onayli metin oldugu gibi kalir
        raise FlowError("Şu an yeni bir metin çıkaramadım. İstersen kendin düzelt.", 409)
    if first:
        num = {x.id for x in gaps if x.type == "number"}
        ask = sorted(ask[:MAX_GAPS], key=lambda i: i in num)      # once dokunarak secilen
    new = {"sig": sig, "v": prompts.LISTING_TEXT_VERSION, "lines": lines, "seen": {f["id"]: f["cevap"] for f in fs}, "by": "model", "ok": False, "off": False,
           "ask": ask if first else s.get("ask") or [], **({"passed": s["passed"]} if s.get("passed") else {}),
           **({"prev": _bare(s)} if s.get("ok") else {})}
    await _put(conn, owner_id, intent_id, r, new, "text_suggested", {"lines": len(lines), "ask": len(new["ask"])})
    return await view(conn, r)


def _bare(s: dict) -> dict:
    return {k: v for k, v in s.items() if k != "prev"}


async def _put(conn, owner_id: UUID, intent_id: UUID, r: dict, s: dict, event: str, data: dict) -> None:
    from app.agent.match import _event

    await _save(conn, owner_id, intent_id, s)
    r["constraints"] = {**(r["constraints"] or {}), "text": s}
    await _event(conn, owner_id, intent_id, event, data)


async def _publish(conn, owner_id: UUID, intent_id: UUID) -> None:
    from app.agent.match import refresh_listing

    await refresh_listing(conn, owner_id, intent_id)


async def use(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> dict:
    """Sahibi oneriyi oldugu gibi onayladi. Onaylanan, ekranda gordugu metnin aynisi olmali."""
    r = await _open(conn, owner_id, intent_id)
    s = _state(r)
    if s.get("by") != "model" or not text or " ".join(_live_lines(s, facts(r))) != text:
        raise FlowError("Metin bu arada değişti. Yenisine bakıp tekrar onayla.", 409)
    await _put(conn, owner_id, intent_id, r, {**_bare(s), "ok": True, "off": False}, "text_approved", {"by": "model"})
    await _publish(conn, owner_id, intent_id)
    return await view(conn, r)


async def write(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> dict:
    """Sahibinin kendi yazdigi ya da duzelttigi metin."""
    r = await _open(conn, owner_id, intent_id)
    t = check_own(text)
    s = {**_bare(_state(r)), "by": "user", "own": t, "lines": [], "ok": True, "off": False, "sig": _sig(facts(r))}
    await _put(conn, owner_id, intent_id, r, s, "text_approved", {"by": "user"})
    await _publish(conn, owner_id, intent_id)
    return await view(conn, r)


async def turn_off(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, off: bool) -> dict:
    """Metin olmasin / yeniden oner. Kapatinca yayindaki metin de kalkar."""
    r = await _open(conn, owner_id, intent_id)
    s = {k: v for k, v in _state(r).items() if k in ("ask", "passed")} | {"off": off}
    await _put(conn, owner_id, intent_id, r, s, "text_off" if off else "text_reopened", {})
    await _publish(conn, owner_id, intent_id)
    return await view(conn, r)


async def set_place(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, city: str, district: str | None) -> dict:
    """Ilanin il/ilcesi yayin adiminda: sayfada, metinde ve aramada gorunur (mahalle ve adres degil)."""
    from app.agent.match import _area, preview

    r = await _open(conn, owner_id, intent_id)
    place = _area({"place": {"city": city, "district": district}})
    if not place:
        raise FlowError("İl listeden seçilmeli.", 422)
    put = {"place": {**place, "by": "user"}}
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb(put), intent_id, owner_id))
    r["constraints"] = {**r["constraints"], **put}
    await _publish(conn, owner_id, intent_id)
    return {**await view(conn, r), "preview": preview(r)}


async def answer(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, field: str, value: Any) -> dict:
    """Eksik bir bilgi yanitlandi (value None: gecildi). Cevap isin cevaplarina, ayni denetimle yazilir."""
    from app.agent.edit import _card, _refresh_links

    r = await _open(conn, owner_id, intent_id)
    s = _state(r)
    comp = next((x for x in await _candidates(conn, r) if x.id == field and field not in (s.get("passed") or [])), None)
    if comp is None:
        raise FlowError("Bu soru artık yok. Sayfayı yenile.", 409)
    s = {**s, "ask": [i for i in s.get("ask") or [] if i != field]}
    if value is None:
        s["passed"] = [*(s.get("passed") or []), field][-40:]
    c = r["constraints"]
    if value is not None:
        try:
            card = _card(intent_id, r["role_name"] or "personal", [comp], {}, more=False)
            got = validate_answers(card, CardAnswer.model_validate({"card_id": card.card_id, "answers": {comp.id: {"value": value}}}))
        except (AnswerInvalid, ValidationError) as e:
            raise FlowError("Bu cevap geçerli değil.", 422) from e
        c = {**c, "answers": [*(c.get("answers") or []), answer_row(comp, got[comp.id])]}
        await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                           (Jsonb({"answers": c["answers"]}), intent_id, owner_id))
        r["constraints"] = c
        await templates.observe(conn, c, r["kind"], [comp], got)
    await _put(conn, owner_id, intent_id, r, s, "text_gap", {"field": field, "answered": value is not None})
    if value is not None:
        await _publish(conn, owner_id, intent_id)
        await _refresh_links(conn, owner_id, r, r["constraints"]["answers"])
    from app.agent.match import preview

    return {**await view(conn, r), "preview": preview(r)}
