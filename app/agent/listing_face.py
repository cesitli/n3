"""Ilanin yuzu: satilan sey bir urunse kayit urun ilani gibi gorunur (Anayasa 13.16).

Hangi turun urun oldugu, adinin hangi alanlardan kuruldugu, alicinin neyi sececegi (beden, renk) turun kaydindadir
(catalog `listing`, 097) ve ustlerden miras gelir. Burada hicbir sektor, tur ya da islem adi yazmaz; tanimi olmayan
turun ilani ve butun talepler genel duzeninde kalir.

- Ad: sahibinin yazdigi; yoksa ad alanlari + sectigi urun adi ya da isin nesnesi ("Kadın" + "Tişört" -> "Kadın tişört").
- Fiyat: yalniz sahibinin yazdigi tutar. Yoksa yok yazar, tahmin edilmez.
Isin `constraints.product` alani: {"own": "..."} | {"noun": "Tişört"}.
"""
from __future__ import annotations

from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app import actions, catalog, seo
from app.agent.flow import FlowError, answer_row
from app.cards.schema import CardAnswer, _check_text
from app.cards.validate import AnswerInvalid, validate_answers
from app.lexicon import lower_tr
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold

NAME_MIN, NAME_MAX = 3, 80


def spec(r: dict) -> dict | None:
    """Bu isin ilani urun yuzuyle mi gorunur: turun tanimi varsa ve sahibi satan/sunan taraftaysa."""
    from app.agent.match import side_of

    c = r["constraints"] or {}
    s = catalog.listing_for(c.get("type"))
    if not s.get("face") or side_of(r["kind"], (c.get("matrix") or {}).get("action")) != "supply":
        return None
    return s


def _answers(r: dict) -> dict[str, dict]:
    return {a["id"]: a for a in (r["constraints"] or {}).get("answers") or [] if a.get("shared")}


def _state(r: dict) -> dict:
    p = (r["constraints"] or {}).get("product")
    return p if isinstance(p, dict) else {}


def _object(r: dict) -> str:
    return " ".join(str(((r["constraints"] or {}).get("matrix") or {}).get("object") or "").split())[:60]


def _names(obj: str, noun: str) -> bool:
    """Isin nesnesi bu urunu zaten soyluyor mu ("erkek gömleği" ~ "Gömlek")."""
    n = fold(noun)
    stem = n[:-1] if len(n) > 3 else n
    return any(w.startswith(stem) for w in fold(obj).split()) if " " not in n else stem in fold(obj)


def option_ids(r: dict) -> set[str]:
    return set((spec(r) or {}).get("options", ()))


def noun_open(r: dict, s: dict) -> bool:
    """Urunun ne oldugu belli degil: nesne genel bir ad ("giyim") ve sahibi secmedi, yazmadi."""
    return bool(s.get("nouns")) and not _state(r) and not any(_names(_object(r), n) for n in s["nouns"])


def name(r: dict) -> str | None:
    """Urunun adi; urun yuzu yoksa ya da ad kuracak bilgi yoksa None (genel baslik kurali)."""
    from app.agent.match import _cap

    if not (s := spec(r)):
        return None
    st = _state(r)
    if st.get("own"):
        return st["own"]
    noun = st.get("noun") or _object(r)
    if not noun:
        return None
    got = _answers(r)
    pre = [str(got[i]["value"]) for i in s.get("name", ()) if i in got and not isinstance(got[i].get("raw"), list)
           and fold(str(got[i]["value"])) not in fold(noun)]
    if pre:
        return " ".join([*pre, lower_tr(noun) if st.get("noun") else noun])
    return _cap(noun) if st.get("noun") else None      # nesneden baska bir sey bilinmiyor: "Satılık bisiklet"


def product(r: dict, fields: list[dict]) -> dict | None:
    """Kaydin urun yuzu (yayindaki kayda da bu yazilir). fields: gorunecek butun bilgiler (match.preview)."""
    from app.agent.match import listing_title

    if not (s := spec(r)):
        return None
    got = _answers(r)
    # "Satılık" / "Kiralık": genel baslik kuralinin ilk sozcugu, islemden gelir
    act = listing_title(r["kind"], {**((r["constraints"] or {}).get("matrix") or {}), "object": "x"}, "x").split()[0]
    label = s["face_label"]
    act = act if fold(act) != "x" else None
    out: dict = {"tag": f"{act} {lower_tr(label)}" if act else label, **({"act": act} if act else {})}
    money = got.get((actions.money_question(r["kind"]) or {}).get("id"))
    if money:
        raw = money.get("raw")
        out["price"] = {"value": str(money["value"])[:60],
                        **({"amount": raw} if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0 else {})}
    options = []
    for i in s.get("options", ()):
        a = got.get(i)
        comp = (a or {}).get("comp") or {}
        by = {o.get("id"): o.get("label") for o in comp.get("options") or []}
        raw = (a or {}).get("raw")
        vals = [redact(str(by.get(v) or v))[:40] for v in raw] if isinstance(raw, list) else []
        if vals:
            options.append({"id": i, "label": str(a["label"])[:40], "values": vals[:12]})
    if options:
        out["options"] = options
    cond = s.get("condition") or {}
    if (a := got.get(cond.get("field"))) and (v := cond["schema"].get(fold(str(a["value"])))):
        out["condition"] = v
    used = {o["label"] for o in options} | ({str(money["label"])[:80]} if money else set())
    out["facts"] = [f for f in fields if f["label"] not in used]
    return out


def owner_view(r: dict) -> dict | None:
    """Yayin adiminda sahibine: eksik olan ad ve fiyat."""
    if not (s := spec(r)):
        return None
    q = actions.money_question(r["kind"])
    got = _answers(r).get(q["id"]) if q else None
    return {"nouns": list(s.get("nouns", ())) if noun_open(r, s) else [],
            **({"price": {"label": q.get("short") or q["label"], "amount": got.get("raw") if got else None}} if q else {})}


# ---------------------------------------------------------------------------
# Eylemler
# ---------------------------------------------------------------------------
def check_name(text: str) -> str:
    """Sahibinin yazdigi urun adi: herkese gorunur; iletisim, baglanti ve ozel nitelikli bilgi girmez."""
    t = " ".join(str(text or "").split())
    if not NAME_MIN <= len(t) <= NAME_MAX:
        raise FlowError(f"Ürün adı {NAME_MIN}-{NAME_MAX} karakter olmalı.", 422)
    if redact(t) != t or seo.LINKISH.search(t):
        raise FlowError("Ürün adında telefon, e-posta ya da bağlantı olamaz.", 422)
    if has_sensitive(t):
        raise FlowError("Ürün adında sağlık, siyasi görev gibi özel nitelikli bilgi olamaz.", 422)
    try:
        _check_text(t)
    except ValueError as e:
        raise FlowError("Ürün adında bağlantı ya da kod olamaz.", 422) from e
    return t


async def edit(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, noun: str | None = None, own: str | None = None,
               price: float | None = None) -> dict:
    """Ad ya da fiyat, yayin adiminin icinde. Yayindaysa ilan da degisir; ucret ve sure ayni kalir."""
    from app.agent import listing_text, match
    from app.agent.edit import _card, _refresh_links
    from app.agent.listing_card import money_component

    r = await match._intent(conn, owner_id, intent_id)
    if why := match._blocked(r):
        raise FlowError(why, 409)
    if not (s := spec(r)):
        raise FlowError("Bu işte ürün ilanı yok.", 409)
    c, put = r["constraints"], {}
    if own is not None:
        put["product"] = {"own": check_name(own)}
    elif noun is not None:
        if noun not in s.get("nouns", ()):
            raise FlowError("Bu seçenek artık yok. Sayfayı yenile.", 409)
        put["product"] = {"noun": noun}
    if price is not None:
        q = actions.money_question(r["kind"])
        if not q:
            raise FlowError("Bu işte fiyat sorulmuyor.", 409)
        comp = money_component(q)
        try:
            card = _card(intent_id, r["role_name"] or "personal", [comp], {}, more=False)
            got = validate_answers(card, CardAnswer.model_validate({"card_id": card.card_id, "answers": {comp.id: {"value": price}}}))
        except (AnswerInvalid, ValidationError) as e:
            raise FlowError("Fiyat geçerli değil.", 422) from e
        put["answers"] = [*(a for a in c.get("answers") or [] if a["id"] != comp.id), answer_row(comp, got[comp.id])]
    if not put:
        raise FlowError("Değişecek bir şey yok.", 422)
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb(put), intent_id, owner_id))
    r["constraints"] = {**c, **put}
    await match._event(conn, owner_id, intent_id, "product_edited", {"what": sorted(put)})
    if "answers" in put:
        await _refresh_links(conn, owner_id, r, put["answers"])
    await match.refresh_listing(conn, owner_id, intent_id)
    return {"preview": match.preview(r), "product": owner_view(r), "text": await listing_text.view(conn, r)}
