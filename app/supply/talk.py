"""Katalog isinin sohbeti (13.19): satici ne satacagini yazar ("telefon kılıflarını ekle", "kârı %40 yap").

Cumle once yerelde, dosyadaki kategori adlariyla eslenir; anlasilmayan modele sorulur (yalniz cumle ve kategori adlari
gider; urun, alis fiyati ve baglanti gitmez). Buradan hicbir sey kaydedilmez ve yayina girmez: uyanlar kartta isaretlenir,
satici gorup onaylar. Cumle katalogla ilgili degilse None doner, sohbet her zamanki yoluyla surer.
"""
from __future__ import annotations

import json
import re
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app import supply
from app.agent import chitchat, navigate, prompts
from app.agent.flow import FlowError
from app.llm.client import call_json
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold
from app.supply import feed
from app.supply.rule import Costs, Rule

ASKED = 700                 # modele giden kategori sayisi (urunu cok olan once)
_TAIL = re.compile(r"(?:l[ae]r(?:i(?:n?i|n)?|in|d?[ae])?|s?ini|unu|n[iu]n|[iu]n|[nsy]?[iu])$")
_PRICE = (("percent", re.compile(r"\byuzde\s*(\d{1,3})(?!\d)")), ("add_try", re.compile(r"(\d{1,5})\s*(?:tl|lira)\s+(?:sabit\s+)?(?:ekle|ilave)")),
          ("min_stock", re.compile(r"sto\w+\s+(\d{1,4})\b")))

# "komisyon %3,5", "kargo gideri 70 TL": kar orani sanilmasin; giderler kartta ayri durur
_COST = (("fee", re.compile(r"\bkomisyon\w*\s+(?:orani\s+)?(?:yuzde\s*)?(\d{1,2}(?:v\d{1,2})?)(?!\d)")),
         ("ship", re.compile(r"\bkargo\w*\s+(?:gider|masraf|maliyet)\w*\s+(\d{1,5})(?!\d)(?:\s*(?:tl|lira)\b)?")))


def _stem(w: str) -> str:
    """kılıflarını, Kılıflar, kılıfı -> kilif. Iki yana da ayni islem uygulanir; anlamli kok olmasi gerekmez."""
    while len(w) > 3 and (m := _TAIL.search(w)) and m.start() >= 3:
        w = w[:m.start()]
    return w[:-1] + "k" if w.endswith("g") else w


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(t))


def _match(term: list[str], cats: dict[str, set[str]]) -> list[str]:
    want = {_stem(w) for w in term}
    return [c for c, have in cats.items() if want <= have]


def local(text: str, names: list[str]) -> tuple[dict, list[str]] | None:
    """Giderler once ayrilir, kalan cumle secim ya da fiyattir."""
    t, costs = fold(re.sub(r"(\d)[.,](\d{1,2})(?!\d)", r"\1v\2", text.replace("%", " yüzde "))), {}      # 3,5: sadelestirme virgulu siler
    for k, rx in _COST:
        if m := rx.search(t):
            costs[k] = float(m.group(1).replace("v", "."))
            t = t[:m.start()] + " " + t[m.end():]
    if not costs:
        return _local(text, names)
    got = _local(t, names)
    if got is None or not (got[0]["on"] or got[0]["off"] or got[0]["rule"]):
        got = {"on": [], "off": [], "only": False, "rule": {}}, []
    return {**got[0], "costs": costs}, got[1]


def _local(text: str, names: list[str]) -> tuple[dict, list[str]] | None:
    """Sozlukle anlasilan cumle -> (secim, bulunamayan sozler). Hic istek sozcugu ya da uyan kategori yoksa None."""
    w = {k: set(v) for k, v in feed.words()["talk"].items()}
    cats = {c: {_stem(x) for x in _words(c)} for c in names}
    t, rule = fold(text.replace("%", " yüzde ")), {}
    for k, rx in _PRICE:
        if m := rx.search(t):
            rule[k] = int(m.group(1))
            t = t[:m.start(1)] + " " + t[m.end(1):]      # kalan sayi kategorinindir: "iPhone 13 kılıfı %40"
    if rule:                                  # fiyat cumlesi; yaninda baska bir sey de istendiyse modele sorulur
        known, raw = set().union(*w.values()), {fold(x): x for x in re.findall(r"[^\W_]+", text)}
        all_ = any(x in w["all"] for x in raw)
        parts = [[x for x in re.findall(r"[^\W_]+", p) if x not in known] for p in re.split(r",|\bve\b|\bile\b", t)]
        hits = {" ".join(raw.get(x, x) for x in p): _match(p, cats) for p in parts if p}      # "telefon kılıfı %40": oran o kategorinin
        lost = [p for p, x in hits.items() if not x]
        on = [] if lost else list(dict.fromkeys(c for x in hits.values() for c in x))
        return {"on": on, "off": [], "only": False, "rule": rule, "reset": all_ and not hits}, lost      # "hepsine %35": secim degismez
    on, off, lost, only, acted = [], [], [], False, False
    terms: list[list[str]] = [[]]

    def close(to: list[str]) -> None:
        for x in filter(None, terms):
            hit = names if x == ["*"] else _match([fold(y) for y in x], cats)
            to.extend(hit)
            if not hit:
                lost.append(" ".join(x))
        terms[:] = [[]]
    for raw in re.findall(r"[^\W_]+|,", text):
        x = fold(raw) or raw
        if x in w["off"] or x in w["on"]:
            acted = True
            close(off if x in w["off"] else on)
        elif x in w["only"]:
            only = acted = True
        elif x in ("ve", "ile", ","):
            terms.append([])
        elif x in w["soft"]:                  # tek basina istek saymaz: "evimi boyatmak istiyorum" baska bir istir
            continue
        elif x in w["all"]:
            if not terms[-1]:
                terms[-1] = ["*"]
        elif x not in w["skip"]:
            terms[-1] = [y for y in terms[-1] if y != "*"] + [raw]
    close(on)
    if not (on or off) and not acted or not (on or off or lost):
        return None
    on, off = list(dict.fromkeys(on)), list(dict.fromkeys(off))
    return {"on": [c for c in on if c not in set(off)], "off": off, "only": only and bool(on), "rule": {}}, lost


async def _model(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str, names: list[str]) -> tuple[bool, dict | None]:
    """Donus: (model cevap verdi mi, secim). Cevap verip ilgisiz dediyse cumle baska bir istir."""
    ask = names[:ASKED]
    data, _ = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="catalog", prompt_version=prompts.CATALOG_VERSION,
                              system=prompts.CATALOG_SYSTEM, user=json.dumps({"mesaj": text, "kategoriler": [f"{i}: {c}" for i, c in enumerate(ask)]}, ensure_ascii=False))
    if not data or data.get("ilgili") is not True:
        return bool(data), None
    pick = lambda k: list(dict.fromkeys(ask[i] for i in data.get(k) or [] if type(i) is int and 0 <= i < len(ask))) if isinstance(data.get(k), list) else []  # noqa: E731
    on, off = pick("ekle"), pick("cikar")
    said = set(re.findall(r"\d+", text))      # sayiyi model uydurmaz: cumlede gecmeli
    rule = {k: data[j] for k, j in (("percent", "kar_yuzde"), ("add_try", "sabit_tl"), ("min_stock", "en_az_stok")) if type(data.get(j)) is int and str(data[j]) in said}
    return True, {"on": [c for c in on if c not in set(off)], "off": off, "only": data.get("yalniz") is True and bool(on), "rule": rule} if on or off or rule else None


def _list(names: list[str]) -> str:
    """Uc ornek ad ve kalanin sayisi; sayi karttakiyle aynidir (ayni adla biten kategoriler ayri sayilir)."""
    show = list(dict.fromkeys(n.rsplit(" > ", 1)[-1] for n in names))[:3]
    return ", ".join(show) + (f" ve {len(names) - len(show)} kategori daha" if len(names) > len(show) else "")


def _reply(p: dict, count: dict[str, int], lost: list[str], kept: bool = False) -> str:
    n = lambda xs: f"{sum(count[x] for x in xs):,}".replace(",", ".")  # noqa: E731
    out = []
    if p["on"]:
        out.append(f"{'Yalnız bunları işaretledim' if p['only'] else 'İşaretledim'}: {_list(p['on'])} ({n(p['on'])} ürün).")
    if p["off"]:
        out.append(f"Çıkardım: {_list(p['off'])} ({n(p['off'])} ürün).")
    if p["percents"]:
        out.append(f"Bunlarda kâr yüzde {next(iter(p['percents'].values()))} oldu, öbür kategorilerin oranı değişmedi.")
    says = {"percent": "Bütün ürünlerde kâr yüzde {} oldu." if p["reset"] or not kept else "Kâr yüzde {} oldu; ayrı oran verdiğin kategoriler kendi oranında kaldı.", "add_try": "Her ürüne {} TL sabit ekleme yazdım.", "min_stock": "Stoğu {} adetten az olanı satmam."}
    out += [says[k].format(v) for k, v in p["rule"].items()]
    if (c := p["costs"].get("fee")) is not None:
        out.append(f"Komisyonu yüzde {c:g} yazdım.".replace(".", ",", 1) if c % 1 else f"Komisyonu yüzde {c:g} yazdım.")
    if (c := p["costs"].get("ship")) is not None:
        out.append(f"Sipariş başına kargo giderini {c} TL yazdım.")
    if lost:
        out.append("Dosyada şunlara uyan kategori yok: " + ", ".join(lost[:3]) + ".")
    if p["on"] or p["off"] or p["rule"] or p["costs"]:
        out.append("Kartta görüp onaylayınca yayına girer.")
    return " ".join(out)


async def hear(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, message: str) -> dict | None:
    if chitchat.crisis(message) or not await supply.installed(conn):
        return None
    try:
        f = await supply.row(conn, owner_id, intent_id)
    except FlowError:                         # katalog isi degil
        return None
    if f["state"] in ("empty", "reading"):
        return None
    text = redact(message.strip())[:1000]
    count = (await supply._facts(conn, f))[1]
    names = [c for c, _ in count.most_common(supply.MAX_CATS)]
    got = local(text, names)
    if got is None and (a := navigate.asked_jobs(text)) and a.dest["source"] == "goods":      # "termos ürünlerim": secim degil, listesini soruyor
        return None
    if got is None or got[1]:                 # sozlukte ya da kategori adlarinda olmayan soz
        # Ozel nitelikli olabilecek soz modele buradan gitmez; ilgisizse sohbetin riza yolu isler (8.2)
        said, p = (False, None) if has_sensitive(text) else await _model(conn, owner_id, intent_id, text, names)
        if p is None and (said or got is None or "?" in text):
            return None
        if p is None and got[1]:              # "fayton %20": bilinmeyen kategorinin orani butun urunlere yazilmaz
            got[0]["rule"].pop("percent", None)
        got = (p, []) if p else got
    p, lost = got
    p["rule"], p["costs"] = _allowed(p["rule"], Rule), _allowed({k: int(v) if k == "ship" else v for k, v in (p.get("costs") or {}).items()}, Costs)
    # Kategori adiyla soylenen oran yalniz onlarindir; "hepsi" ya da adsiz soylenen genel orandir
    p |= {"percents": {}, "reset": bool(p.get("reset")) and "percent" in p["rule"]}
    if "percent" in p["rule"] and p["on"]:
        if len(p["on"]) < len(names):
            p["percents"] = dict.fromkeys(p["on"], p["rule"].pop("percent"))
        else:
            p["reset"] = True
    reply = _reply(p, count, lost, bool(f["config"].get("percents")))
    if not reply:
        return None
    for actor, way, kind, t in (("user", "inbound", "chat_message", text), ("agent", "outbound", "chat_reply", reply)):
        await conn.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                              VALUES (%s, %s, %s, 'chat', %s, %s, %s)""", (owner_id, intent_id, actor, way, kind, Jsonb({"text": t})))
    return {"reply": reply, "suggestions": [], "pick": p}


def _allowed(rule: dict, model: type[Rule] | type[Costs]) -> dict:
    """Sinir disi sayi yazilmaz; sinirlar kuralin kendisindedir."""
    out = {}
    for k, v in rule.items():
        try:
            out[k] = getattr(model.model_validate({k: v}), k)
        except ValueError:
            continue
    return out
