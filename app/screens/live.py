"""Canli ekran: isin o anki ekranini model kurar, cekirdek denetler.

Sabit sayfa yok. Her is icin model; isin durumuna, rolune, sohbetine ve gercek verilere (teklifler, teklif
baglantilari, yayindaki kayit, ilgilenenler, platform onerileri) bakip bir ekran tanimi onerir:
- nerede: sohbetin icinde (inline), yanda (side) ya da genis sahnede (full),
- hangi parcalarla ve hangi sirayla (parca dagarcigi asagida; dagarcik disi parca cizilmez).

Cekirdegin kurallari (model onerir, cekirdek karar verir):
- Kisi ve teklif parcalari yalniz baglamdaki kayitlara atifla (ref) gelir; ad, tutar, durum veriden doldurulur.
  Model bir kisi ya da teklif uyduramaz.
- Para tutari yalniz baglamda gecen tutarlardan olabilir (esnafin teklifi). Digerleri "teklif bekleniyor" olur.
- Dugmeler hicbir seyi kendisi yapmaz: ya vekile bir cumle soyler (sohbetle ayni yol, baglayici adimlar orada
  onaya baglidir) ya da site ici bir sayfaya gider.
- Ozel nitelikli bilgi tasiyan is modele hic gonderilmez; ekran kural tabanli kurulur.
- Ayni durum icin ekran bir kez kurulur (parmak izi); durum degismedikce model yeniden cagrilmaz.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Annotated, Any, Literal, Union
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from app import actions
from app.agent import bidding
from app.agent.flow import FlowError
from app.agent.jobs import UNDECIDED_NOTE, job_detail
from app.agent.match import match_view
from app.agent.outputs import job_outputs
from app.agent.timeline import job_timeline
from app.cards.core_cards import recommend_quote
from app.cards.schema import _check_text
from app.llm.client import BudgetExceeded, call_json, get_provider
from app.llm.redact import redact
from app.places.tr import fold
from app.tools.dilim1 import intent_urgent

log = logging.getLogger(__name__)
PROMPT_VERSION = "live-4"
MAX_INLINE = 3
MAX_STAGE = 6

S = Annotated[str, Field(min_length=1, max_length=120)]
M = Annotated[str, Field(min_length=1, max_length=400)]
Ref = Annotated[str, Field(pattern=r"^[a-z][0-9]{1,2}$")]
Href = Annotated[str, Field(pattern=r"^/[A-Za-z0-9/_\-?=&%.]*$", max_length=200)]


class _X(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    @field_validator("*", mode="after")
    @classmethod
    def _plain(cls, v: Any) -> Any:
        if isinstance(v, str):
            _check_text(v)   # baglanti, HTML, betik yok
        return v


class Choices(_X):
    """Dokunulacak secenekler; secim vekile cumle olarak gider ("Baslik: a, b")."""
    type: Literal["choices"]
    title: S
    options: Annotated[list[S], Field(min_length=2, max_length=8)]
    multi: bool = False


class Compare(_X):
    """Teklif karsilastirmasi. Satirlar cekirdekten: ad, tutar (esnafin), kaynak, durum."""
    type: Literal["compare"]
    title: S | None = None
    refs: Annotated[list[Ref], Field(min_length=1, max_length=6)]
    highlight: Ref | None = None
    note: M | None = None


class People(_X):
    """Kisiler / kayitlar (oneriler, ilgilenenler, teklif bekleyenler). Kartlar cekirdekten."""
    type: Literal["people"]
    title: S | None = None
    refs: Annotated[list[Ref], Field(min_length=1, max_length=6)]


class Step(_X):
    label: S
    state: Literal["done", "now", "next"] = "next"


class Steps(_X):
    type: Literal["steps"]
    title: S | None = None
    items: Annotated[list[Step], Field(min_length=1, max_length=8)]


class When(_X):
    when: Annotated[str, Field(min_length=1, max_length=40)]
    text: S


class Timeline(_X):
    type: Literal["timeline"]
    title: S | None = None
    items: Annotated[list[When], Field(min_length=1, max_length=8)]


class Fact(_X):
    k: S
    v: M


class Facts(_X):
    type: Literal["facts"]
    title: S | None = None
    rows: Annotated[list[Fact], Field(min_length=1, max_length=10)]


class Stat(_X):
    value: Annotated[str, Field(min_length=1, max_length=24)]
    label: S


class Stats(_X):
    type: Literal["stats"]
    items: Annotated[list[Stat], Field(min_length=1, max_length=4)]


class Meter(_X):
    type: Literal["meter"]
    label: S
    value: Annotated[int, Field(ge=0, le=100)]
    note: S | None = None


class Check(_X):
    text: S
    done: bool = False


class Checklist(_X):
    type: Literal["checklist"]
    title: S | None = None
    items: Annotated[list[Check], Field(min_length=1, max_length=10)]


class Column(_X):
    title: S
    items: Annotated[list[S], Field(max_length=8)] = []


class Board(_X):
    type: Literal["board"]
    title: S | None = None
    columns: Annotated[list[Column], Field(min_length=2, max_length=4)]


class Listing(_X):
    """Kullanicinin kendi kaydinin onizlemesi (gorunur olursa tam olarak ne gorunur). Icerik cekirdekten."""
    type: Literal["listing"]
    title: S | None = None


class Note(_X):
    type: Literal["note"]
    text: M
    tone: Literal["info", "warn", "ok"] = "info"


class Button(_X):
    label: S
    say: M | None = None      # vekile soylenecek cumle (sohbetle ayni yol)
    href: Href | None = None  # site ici sayfa
    do: Literal["edit"] | None = None   # ekranda acilan form: isin bilgilerini duzenleme (edit.py)
    primary: bool = False


class Actions(_X):
    type: Literal["actions"]
    buttons: Annotated[list[Button], Field(min_length=1, max_length=4)]


Block = Annotated[Union[Choices, Compare, People, Steps, Timeline, Facts, Stats, Meter, Checklist, Board,
                        Listing, Note, Actions], Field(discriminator="type")]
_BLOCK = TypeAdapter(Block)
BLOCK_TYPES = ("choices", "compare", "people", "steps", "timeline", "facts", "stats", "meter", "checklist",
               "board", "listing", "note", "actions")

SYSTEM = """Sen cesitliilanlar.com'da kullanicinin vekilisin. Bu cagrida tek isin: kullanicinin su anki isi icin
EKRANI kurmak. Sabit sayfa yok; ekrani her seferinde isin o anki durumuna gore sen tasarlarsin.

Girdi: isin durumu (asama, rol, bilinenler), son sohbet, ve gercek kayitlar. Kayitlarin her birinin bir ref'i var
(q1 = gelen teklif, l1 = teklif baglantisi, s1 = platform onerisi, i1 = ilgilenen).
"onerim": cekirdegin acik kuralla sectigi teklif ref'i (acil iste en erken, degilse en uygun tutar). Teklif
onerirsen yalniz onu oner; baska teklifi one cikarma.

Cikti yalniz su JSON:
{"layout": "inline"|"side"|"full",
 "say": "kullaniciya tek kisa cumle (ne gordugunu ve siradakini soyle)",
 "inline": [blok, ...],            // sohbetin icinde, en fazla 3 blok
 "stage": {"title": "...", "sub": "...", "blocks": [blok, ...]} | null,   // yan ya da genis sahne, en fazla 6 blok
 "next": ["kullanicinin soyleyebilecegi kisa cumle", ...]}   // en fazla 3

Yerlesimi sen sec:
- inline: tek bir karar ya da kisa bilgi; sahne gereksiz.
- side: karsilastirma, liste, kisiler; sohbet yaninda acik kalsin.
- full: cok parcali, yogun is (isletme yonetimi, cok teklif, takvim+pano gibi).

Bloklar (yalniz bunlar):
choices {title, options[2-8], multi}        - secim vekile cumle olarak gider
compare {title?, refs[q..], note?} - yalniz q ref'leri; satirlari ve oneriyi ("onerim") cekirdek doldurur
people {title?, refs[s.. i.. l..]}         - kisi/kayit kartlari; icerigi cekirdek doldurur
steps {title?, items[{label, state: done|now|next}]}
timeline {title?, items[{when, text}]}
facts {title?, rows[{k, v}]}
stats {items[{value, label}]}               - yalniz sayilar (adet), para degil
meter {label, value 0-100, note?}
checklist {title?, items[{text, done}]}
board {title?, columns[{title, items[]}]}
listing {title?}                            - kullanicinin kendi kaydinin onizlemesi (yayindaysa ya da yayinlanabilirse)
note {text, tone: info|warn|ok}
actions {buttons[{label, say? | href? | do?, primary?}]} - say: vekile soylenecek cumle; href: yalniz baglamdaki site ici
  adres; do: yalniz "edit", kullanicinin verdigi bilgileri degistirdigi formu acar (yalniz is.duzenlenebilir = true ise)

Kurallar:
- Fiyat, ucret, tutar UYDURMA. Tutar yalniz baglamdaki tekliflerde gecer; yoksa "teklif bekleniyor" yaz.
- teklif_toplama varsa is sureli teklif topluyor: teklif sayisini, en iyi tutari ve bitisi oradan yaz. Kullanici teklif
  secmez ve kabul etmez, kazanani sure belirler; "kabul et", "birini sec" deme. Teklif geldiyse ilan da degismez.
- Kisi, isletme, teklif UYDURMA; yalniz baglamdaki ref'leri kullan. Bos liste icin blok koyma.
- Dugmenin metni ile yaptigi ayni olsun: kendi_kaydi.url yalniz kaydi GOSTERIR ("Kaydı aç"); duzenleme icin do = "edit".
- Bir dugme hicbir seyi kendi yapmaz; baglayici adim (teklif kabul, yayinlama, numara paylasma) vekil
  tarafinda ayrica onaylanir. Dugme metni bunu vaat etmesin ("Kabul edildi" degil, "Bunu kabul etmek istiyorum").
- Ayni ekrani tekrar etme: is ilerledikce ekran degissin (yeni teklif geldiyse karsilastirma, bekliyorsa akis).
- Turkce, kisa, sade. Teknik terim, ic ad, kimlik numarasi yazma.
"""


class Stage(_X):
    title: S
    sub: S | None = None
    blocks: list[dict] = []


class _Out(_X):
    layout: Literal["inline", "side", "full"] = "inline"
    say: M | None = None
    inline: list[dict] = []
    stage: Stage | None = None
    next: list[S] = []


# ---------------------------------------------------------------------------
# Baglam: yalniz gercek kayitlar, iletisim bilgisi yok
# ---------------------------------------------------------------------------
def _clip(v: Any, n: int = 160) -> str:
    return redact(str(v))[:n]


async def job_context(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    d = await job_detail(conn, owner_id, intent_id)
    outs = await job_outputs(conn, owner_id, intent_id)
    tl = await job_timeline(conn, owner_id, intent_id)
    try:
        # Planlama isinde eslesme, gorunurluk ve ilan onizlemesi yok ("... aranıyor" gibi ticari kayit kurulmaz)
        # Turu henuz belli olmayan iste de yok: niyet secilmeden ticari/usta varsayimi uretilmez
        mv = {} if actions.solo(d.get("route")) or d.get("undecided") else await match_view(conn, owner_id, intent_id)
    except FlowError:
        mv = {}
    refs: dict[str, dict] = {}
    q = l = i = s = 0
    ranks: dict[str, dict] = {}
    for o in outs:
        if o["kind"] == "quote":
            q += 1
            if o.get("rank"):
                ranks[f"q{q}"] = {**o["rank"], "provider": o["title"].removeprefix("Teklif · ")}
            refs[f"q{q}"] = {"kind": "quote", "name": o["title"].removeprefix("Teklif · "), "amount": o.get("amount"),
                             "source": o.get("source"), "status": o.get("status"), "at": o.get("at")}
        elif o["kind"] == "link":
            l += 1
            refs[f"l{l}"] = {"kind": "link", "name": o["title"].removeprefix("Teklif bağlantısı · "),
                             "status": o.get("sub") or o.get("status"), "tone": o.get("tone")}
        elif o["kind"] == "interest":
            i += 1
            refs[f"i{i}"] = {"kind": "interest", "name": o["title"].removeprefix("İlgilenen · "), "status": "İlgilendi",
                             "tone": "new"}
    for x in (mv.get("suggestions") or [])[:6]:
        s += 1
        refs[f"s{s}"] = {"kind": "suggestion", "name": x.get("title") or "Bir kayıt", "role": x.get("role_label"),
                         "status": "Sunuyor" if x.get("side") == "supply" else "Arıyor",
                         "href": f"/is/{x['listing_id']}", "fit": bool(x.get("match"))}
    vis = mv.get("visibility") or {}
    sensitive = bool(vis.get("blocked")) and "özel nitelikli" in (vis.get("blocked") or "")
    listing = None
    if vis.get("preview") and not vis.get("closed") and (vis.get("on") or d.get("phase") != "fulfil"):   # karsi taraf secildi: gorunurluk konusu kapandi
        p = vis["preview"]
        listing = {"title": p.get("title"), "side": p.get("side"), "role": p.get("role_label"),
                   "fields": [{"label": f["label"], "value": f["value"]} for f in p.get("fields") or []][:8],
                   "on": bool(vis.get("on")), "url": f"/is/{vis['listing_id']}" if vis.get("listing_id") else None,
                   "blocked": vis.get("blocked")}
    chat = [{"kim": {"me": "kullanici", "ai": "vekil", "trace": "iz"}.get(x["who"], x["who"]), "metin": _clip(x["text"])}
            for x in tl[-12:]]
    return {
        "is": {"baslik": d.get("title"), "durum": d.get("status"), "asama": d.get("phase"), "rol": d.get("role"),
               "yol": d.get("route"), "ilerleme": d.get("progress"),
               "plan": [{"adim": p["label"], "durum": p["status"]} for p in d.get("plan") or []],
               "bilinenler": [{"k": k["label"], "v": _clip(k["value"])} for k in d.get("known") or []],
               "bekleyen_soru": bool(d.get("card")), "duzenlenebilir": bool(d.get("editable"))},
        "sohbet": chat,
        "kayitlar": refs,
        # Vekilin onerisi cekirdegin acik kuralidir (Sozlesmeler compare_quotes); model secmez, yalniz soyleyebilir.
        "onerim": await _recommended(conn, owner_id, intent_id, ranks),
        "kendi_kaydi": listing,
        **({"teklif_toplama": bidding.facts(d["bidding"])} if d.get("bidding") else {}),
        "_bidding": d.get("bidding"),
        "_sensitive": sensitive,
        "_undecided": bool(d.get("undecided")),
    }


async def _recommended(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, ranks: dict[str, dict]) -> str | None:
    if not ranks:
        return None
    by_id = {r["id"]: ref for ref, r in ranks.items()}
    _, rec, _ = recommend_quote(list(ranks.values()), urgent=await intent_urgent(conn, owner_id, intent_id))
    return by_id.get(rec)


def fingerprint(ctx: dict) -> str:
    """Durumun parmak izi: ayni durumda ekran yeniden kurulmaz."""
    keep = {"v": PROMPT_VERSION, "is": ctx["is"], "son": ctx["sohbet"][-4:], "kayitlar": {k: {kk: vv for kk, vv in v.items() if kk != "at"}
                                                                    for k, v in ctx["kayitlar"].items()},
            "kendi": ctx["kendi_kaydi"], "onerim": ctx.get("onerim"), "teklif": ctx.get("teklif_toplama")}
    return hashlib.sha256(json.dumps(keep, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:20]


# ---------------------------------------------------------------------------
# Denetim: model onerir, cekirdek karar verir
# ---------------------------------------------------------------------------
_MONEY = re.compile(r"(\d[\d.,]*)\s*(?:₺|TL\b|tl\b|lira\b|Lira\b)|₺\s*(\d[\d.,]*)")


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s.split(",")[0]) if "," in s and "." in s else re.sub(r"\D", "", s)


def _money_guard(text: str, allowed: set[str]) -> str:
    """Kaynagi olmayan tutari tasiyan cumle duser; ortasindan tutar silinip anlamsiz cumle birakilmaz."""
    def made_up(part: str) -> bool:
        return any(_digits(m.group(1) or m.group(2) or "") not in allowed for m in _MONEY.finditer(part))
    if not made_up(text):
        return text
    if _MONEY.fullmatch(text.strip()):
        return "teklif bekleniyor"
    return " ".join(p for p in re.split(r"(?<=[.;!?])\s+", text) if not made_up(p)) or "Teklif bekleniyor."


def _walk(v: Any, allowed: set[str]) -> Any:
    if isinstance(v, str):
        return _money_guard(v, allowed)
    if isinstance(v, list):
        return [_walk(x, allowed) for x in v]
    if isinstance(v, dict):
        return {k: _walk(x, allowed) for k, x in v.items()}
    return v


_EDIT = re.compile(r"\bduzenle(?!n)")   # "Talebi düzenle", "Bilgileri düzenlemek istiyorum"; "düzenleniyor" degil


def _hrefs(ctx: dict) -> set[str]:
    out = {r["href"] for r in ctx["kayitlar"].values() if r.get("href")}
    if (k := ctx.get("kendi_kaydi")) and k.get("url"):
        out.add(k["url"])
    return out | {"/", "/panelim"}


def _button(x: dict, ctx: dict) -> dict | None:
    """Dugmenin yaptigi, yazdigiyla ayni olmali: "düzenle" yazan dugme duzenleme formunu acar, kullanicinin kendi
    kaydina giden dugme kaydi acar. Hedefi olmayan dugme duser."""
    edit = bool(ctx["is"].get("duzenlenebilir"))
    if x.get("do") or _EDIT.search(fold(x["label"])):
        if edit:
            return {"label": x["label"], "do": "edit", "primary": x.get("primary", False)}
        x = {k: v for k, v in x.items() if k != "do"}
    if x.get("href") not in _hrefs(ctx):
        x = {k: v for k, v in x.items() if k != "href"}
    elif x["href"] == (ctx.get("kendi_kaydi") or {}).get("url"):
        x = {**x, "label": "Kaydı aç"}
    return x if x.get("say") or x.get("href") else None


def _resolve(b: dict, ctx: dict) -> dict | None:
    """Atifli bloklari veriyle doldurur; baglamda olmayan ref duser."""
    refs = ctx["kayitlar"]
    if b["type"] == "compare":
        rows = [{"ref": r, **{k: refs[r].get(k) for k in ("name", "amount", "source", "status")}}
                for r in b["refs"] if r in refs and refs[r]["kind"] == "quote"]
        if not rows:
            return None
        b["rows"] = rows
        # "Önerim" yalniz cekirdegin onerisidir; modelin isaretledigi yok sayilir (iki yerde iki oneri olmaz)
        rec = ctx.get("onerim")
        b["highlight"] = rec if rec in {r["ref"] for r in rows} else None
    elif b["type"] == "people":
        items = [{"ref": r, **{k: refs[r].get(k) for k in ("kind", "name", "role", "status", "href", "tone", "fit")
                               if refs[r].get(k) is not None}}
                 for r in b["refs"] if r in refs and refs[r]["kind"] != "quote"]
        if not items:
            return None
        b["items"] = items
    elif b["type"] == "listing":
        k = ctx.get("kendi_kaydi")
        if not k or not k.get("title"):
            return None
        b["data"] = {x: k.get(x) for x in ("title", "side", "role", "fields", "on", "url", "blocked")}
    elif b["type"] == "actions":
        btns = [x for raw in b["buttons"] if (x := _button(raw, ctx))]
        if not btns:
            return None
        b["buttons"] = btns
    return b


def _blocks(raw: list, ctx: dict, limit: int) -> list[dict]:
    out = []
    for b in raw[: limit + 3]:
        if not isinstance(b, dict):
            continue
        try:
            v = _BLOCK.validate_python(b).model_dump(exclude_none=True)
        except ValidationError as e:
            log.info("canli ekran blogu dustu (%s): %s", b.get("type"), str(e.errors()[:1])[:200])
            continue
        v = _resolve(v, ctx)
        if v is not None:
            out.append(v)
        if len(out) >= limit:
            break
    return out


def _allowed_amounts(ctx: dict) -> set[str]:
    """Ekranda gecebilecek tutarlar: esnafin teklifi ve kullanicinin kendi beyani (fiyat beklentisi gibi)."""
    out = {_digits(r["amount"]) for r in ctx["kayitlar"].values() if r.get("amount")}
    for k in ctx["is"].get("bilinenler") or []:
        out |= {_digits(n) for n in re.findall(r"\d[\d.,]*", str(k.get("v")))}
    for f in (ctx.get("kendi_kaydi") or {}).get("fields") or []:
        out |= {_digits(n) for n in re.findall(r"\d[\d.,]*", str(f.get("value")))}
    for v in (ctx.get("teklif_toplama") or {}).values():
        out |= {_digits(m.group(1) or m.group(2)) for m in _MONEY.finditer(str(v))}
    return out - {""}


_DECIDE = re.compile(r"\bkabul|\bbirini sec|\bteklif\w* sec")      # kazanani sure belirlerken kisiye secim onerilmez


def _bidding_rules(out: dict, ctx: dict) -> dict:
    """Sureli teklif toplanirken (140) cumle cekirdegindir; yapilamayacak is (teklif secmek, teklif gelmis ilani degistirmek) onerilmez."""
    v = ctx.get("_bidding")
    if not v:
        return out
    no = lambda t: bool(_DECIDE.search(fold(t)) or v["bids"] and _EDIT.search(fold(t)))      # noqa: E731

    def clean(blocks: list[dict]) -> list[dict]:
        kept = [{**b, "buttons": [x for x in b["buttons"] if not no(x["label"]) and not no(x.get("say") or "")]} if b["type"] == "actions" else b for b in blocks]
        return [b for b in kept if b["type"] != "actions" or b["buttons"]]
    stage = out["stage"] and {**out["stage"], "blocks": clean(out["stage"]["blocks"])}
    return {**out, "say": bidding.screen_say(v), "next": [x for x in out["next"] if not no(x)], "inline": [b for b in clean(out["inline"]) if b["type"] != "note"],
            "stage": stage if stage and stage["blocks"] else None}


def finalize(data: dict, ctx: dict, *, by: str) -> dict | None:
    """Ham oneriyi (model ya da kural) dogrular, atiflari veriyle doldurur, tutarlari denetler."""
    try:
        out = _Out.model_validate(_walk(data, _allowed_amounts(ctx)))
    except ValidationError:
        return None
    inline = _blocks(out.inline, ctx, MAX_INLINE)
    stage = None
    if out.stage is not None:
        sb = _blocks(out.stage.blocks, ctx, MAX_STAGE)
        if sb:
            stage = {"title": out.stage.title, "sub": out.stage.sub, "blocks": sb}
    layout = out.layout if stage else "inline"
    if not inline and not stage and not ctx.get("_bidding"):
        return None
    return _bidding_rules({"layout": layout, "say": out.say, "inline": inline, "stage": stage, "next": out.next[:3], "by": by}, ctx)


# ---------------------------------------------------------------------------
# Kural tabanli yedek: model yokken, hata verdiginde ya da is ozel nitelikliyken
# ---------------------------------------------------------------------------
def rules_screen(ctx: dict) -> dict:
    refs = ctx["kayitlar"]
    job = ctx["is"]
    qs = [k for k, v in refs.items() if v["kind"] == "quote"]
    ls = [k for k, v in refs.items() if v["kind"] == "link"]
    ins = [k for k, v in refs.items() if v["kind"] == "interest"]
    ss = [k for k, v in refs.items() if v["kind"] == "suggestion"]
    steps = [{"label": p["adim"], "state": p["durum"] if p["durum"] in ("done", "now", "next") else "next"}
             for p in job["plan"]]
    inline: list[dict] = []
    blocks: list[dict] = []
    if qs:
        blocks.append({"type": "compare", "title": f"{len(qs)} teklif geldi", "refs": qs,
                       "note": "Tutarları esnaflar kendisi yazdı."})
    if ls:
        blocks.append({"type": "people", "title": "Teklif istenenler", "refs": ls})
    if ins:
        blocks.append({"type": "people", "title": "Kaydına ilgi gösterenler", "refs": ins})
    if ss:
        blocks.append({"type": "people", "title": "Platformda uygun olabilecekler", "refs": ss})
    if ctx.get("kendi_kaydi"):
        blocks.append({"type": "listing", "title": "Görünür olursa böyle görünür"
                       if not ctx["kendi_kaydi"].get("on") else "Yayındaki kaydın"})
    stat = [{"value": str(len(qs)), "label": "teklif"}, {"value": str(len(ls)), "label": "kişiye soruldu"},
            {"value": str(len(ins)), "label": "ilgilenen"}]
    if any(int(x["value"]) for x in stat):
        blocks.insert(0, {"type": "stats", "items": stat})
    if steps:
        blocks.append({"type": "steps", "title": "Plan", "items": steps})
    if job["bilinenler"]:
        inline.append({"type": "facts", "title": "Bildiklerim", "rows": job["bilinenler"][:6]})
    if qs and job.get("asama") != "fulfil":   # secim yapildiysa yeniden secmeye cagirmaz
        inline.append({"type": "actions", "buttons": [
            {"label": "En uygun teklifi birlikte seçelim", "say": "Teklifleri karşılaştır, hangisini seçmeliyim?",
             "primary": True}]})
    big = len(blocks) >= 4
    stage = {"title": job["baslik"] or "Bu iş", "sub": job["durum"], "blocks": blocks} if blocks else None
    return {"layout": "full" if big else "side" if stage else "inline",
            "say": None, "inline": inline, "stage": stage, "next": []}


def undecided_screen(ctx: dict) -> dict:
    """Turu belli olmayan is: Pano'da yalniz bekleme notu; kullanici ne yapmak istedigini secince dolar."""
    job = ctx["is"]
    return {"layout": "side", "say": None, "inline": [],
            "stage": {"title": job["baslik"] or "Bu iş", "sub": job["durum"],
                      "blocks": [{"type": "note", "text": UNDECIDED_NOTE, "tone": "info"}]},
            "next": [], "by": "rules"}


# ---------------------------------------------------------------------------
# Giris noktasi
# ---------------------------------------------------------------------------
async def _cached(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, fp: str) -> dict | None:
    cur = await conn.execute(
        """SELECT payload FROM core.events WHERE owner_id = %s AND intent_id = %s AND kind = 'screen_composed'
            ORDER BY created_at DESC LIMIT 1""", (owner_id, intent_id))
    r = await cur.fetchone()
    p = (r or {}).get("payload") or {}
    return p.get("screen") if p.get("fp") == fp else None


async def compose(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, fresh: bool = False) -> dict:
    ctx = await job_context(conn, owner_id, intent_id)
    fp = fingerprint(ctx)
    if not fresh and (hit := await _cached(conn, owner_id, intent_id, fp)):
        return {**hit, "fp": fp, "cached": True}
    screen = None
    sensitive = ctx.pop("_sensitive")
    if ctx.pop("_undecided"):
        # Niyet netlesmedi: onizleme ve plan yok, model cagrilmaz; yalniz sade bekleme notu
        screen = finalize(undecided_screen(ctx), ctx, by="rules")
    elif not sensitive and get_provider().tier > 0:
        try:
            data, _err = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="screen",
                                         prompt_version=PROMPT_VERSION, system=SYSTEM,
                                         user=json.dumps({k: v for k, v in ctx.items() if k != "_bidding"}, ensure_ascii=False, default=str))
        except BudgetExceeded:
            data = None   # ekran istege bagli: tavan dolunca kural tabanli ekran, kullaniciya hata yok
        if data is not None:
            screen = finalize(data, ctx, by="model")
    if screen is None:
        screen = finalize(rules_screen(ctx), ctx, by="rules") or {
            "layout": "inline", "say": None, "inline": [], "stage": None, "next": [], "by": "rules"}
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','app','internal','screen_composed',%s)""",
        (owner_id, intent_id, Jsonb({"fp": fp, "screen": screen})))
    return {**screen, "fp": fp, "cached": False}
