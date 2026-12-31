"""Sohbetle gezinme (Sozlesmeler 1.9): "islerim", "hesabim", "rollerim", "ilanlarim" denince ilgili bloklar
sohbetin icine konur; menude aramaya gerek kalmaz.

Hedefler kodda degil, sozlukte durur (db/seed/destinations.json); sitenin herkese acik sayfalari (Hakkımızda, İletişim,
Fiyatlar ...) sayfa listesinden (legal.PAGES) kendiliginden hedef olur ve icerigiyle cevaplanir (answers.py). Kisa ve acik istek kural katmaninda eslesir,
model cagrilmaz (once ucuz yol); belirsizse model listeden "git" secer, cekirdek ekrani kurar.
Kisi islerini de sohbetten bulur ("yayındaki işlerim", "boya işimi bul"): ayri bir arama kutusu yoktur (find_jobs).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection

SEED_PATH = Path(__file__).resolve().parent.parent.parent / "db" / "seed" / "destinations.json"
_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")
FIND_WORDS = 8   # daha uzun cumle is bulma istegi sayilmaz, modele kalir
SHOWN = 20
OWN = ("jobs", "goods")      # kisinin kendi kayitlari: durumuyla ya da adiyla da sorulur
_SUFFIX = 3   # "islerime", "ilanlarimi": sozcugun sonuna gelebilecek en uzun ek


def _fold(text: str) -> str:
    t = text.replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


folded = _fold


def plain_words(text: str) -> list[str]:
    """Cumlenin dolgu ve fiil disindaki sozcukleri (katlanmis)."""
    f = _book()["find"]
    return [w for w in _fold(text).split() if w not in f["_filler"] and w not in f["_verbs"]]


@lru_cache(maxsize=1)
def _book() -> dict:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    for d in data["destinations"]:
        d["_words"] = sorted({_fold(w) for w in d.get("words") or []}, key=len, reverse=True)
    data["_filler"] = {_fold(w) for w in data.get("filler") or []}
    data["_leave"] = {_fold(w) for w in data["leave"]}
    data["_quit"] = {k: {_fold(w) for w in v} for k, v in data["quit"].items()}
    data["_reopen"] = {k: {_fold(w) for w in v} for k, v in data["reopen"].items()}
    f = data["find"]
    f["_verbs"], f["_filler"] = {_fold(w) for w in f["verbs"]}, {_fold(w) for w in f["filler"]} | data["_filler"]
    keys = {d["key"]: d for d in data["destinations"]}
    nouns = {w: d for d in data["destinations"] if d.get("source") in OWN for w in d["_words"] if " " not in w}
    nouns.update({_fold(w): keys[k] for w, k in f["one"].items()})
    f["_nouns"] = sorted(nouns.items(), key=lambda x: -len(x[0]))
    # Uzun soz once: "teklif bekleyen" icinde "bekleyen" de gecer
    f["_states"] = sorted(((_fold(w).split(), s) for s in f["states"] for w in s["words"]), key=lambda x: -len(x[0]))
    f["_alone"] = {_fold(w): s for s in f["states"] for w in s["alone"]}
    return data


def destinations() -> list[dict]:
    return _book()["destinations"]


def by_key(key: str | None) -> dict | None:
    return next((d for d in destinations() if d["key"] == key), None)


def for_model() -> list[dict]:
    """Modele giden liste: anahtar, ad ve (yazildiysa) orada ne yapildigi."""
    return [{"key": d["key"], "ad": d["label"], **({"ne": d["about"]} if d.get("about") else {})} for d in destinations()]


@lru_cache(maxsize=1)
def _pages() -> dict[str, str]:
    """Sitenin herkese acik sayfalari: sayfanin adi, basligi ve adresi -> anahtari. Yeni sayfa kendiliginden girer."""
    from app import legal

    return {_fold(w): k for k, p in legal.PAGES.items() for w in (p["title"], p["short"], k)}


def page_of(text: str) -> str | None:
    """Yalniz bir site sayfasinin adini yazan kisa istek ("hakkımızda", "iletişim sayfası"): sayfanin anahtari."""
    said = _fold(text)
    rest = " ".join(w for w in said.split() if w not in _book()["_filler"])
    return _pages().get(said) or _pages().get(rest)


def leaves(text: str) -> bool:
    """Acik pencereyi kapatma sozu ("pencereyi kapat", "pencereyi kapatır mısın"): bir is istegi degildir."""
    b = _book()
    t = " ".join(w for w in _fold(text).split() if w not in b["_filler"])
    return any(t == w or t.startswith(w) and len(t) - len(w) <= _SUFFIX for w in b["_leave"])


def parts() -> dict[str, str]:
    """Yayindaki bir kaydin sayfasinda acilabilen bolumler ve ne ise yaradiklari (onrecord.py)."""
    return _book()["parts"]


def quits(text: str) -> bool:
    """Icinde oldugu isi birakma sozu, baska bir sey soylemeden ("iptal", "bu işi kapat", "tamam vazgeçtim"). Anlami acik
    oldugu icin model beklenmez; icinde baska bir istek olan cumleyi model okur."""
    q = _book()["_quit"]
    words = _fold(text).split()
    return any(" ".join(w for w in words if w not in q["around"]) == s for s in q["say"])


def reopens(text: str) -> bool:
    """Kapattigi son pencereyi geri istedi ("son pencereyi aç", "az önceki sayfayı geri getir"). Baska bir sozcuk varsa model okur."""
    b = _book()["_reopen"]
    words = _fold(text).split()
    stem = lambda w: w in b["which"] or w in ("onceki", "oncekini")  # noqa: E731
    return bool(words) and all(w in b["what"] | b["do"] | b["around"] or stem(w) for w in words) \
        and any(w in b["what"] for w in words) and any(w in b["do"] for w in words) and any(stem(w) for w in words)


def shuts(text: str) -> bool:
    """Yalniz "kapat": isi mi pencereyi mi dedigi soylenmedi. Yayinda olan iste pencere kapanir, yayin durur (jobs.on_view)."""
    q = _book()["_quit"]
    words = _fold(text).split()
    return not q["job"].intersection(words) and " ".join(w for w in words if w not in q["around"]) in q["window"]


def instead(text: str) -> str:
    """Isi birakip ayni cumlede baska bir sey istedi ("iptal, tıraş olmak istiyorum"): yeni istek. Yoksa bos."""
    head, _, rest = text.replace(".", ",", 1).partition(",") if "," not in text else text.partition(",")
    return rest.strip() if len(rest.split()) > 1 and quits(head) else ""


def agrees(text: str) -> bool:
    """"Kapatayım mı?" sorusuna evet."""
    return _fold(text) in _book()["_quit"]["yes"]


def match(text: str) -> dict | None:
    """Kisa ve acik gezinme istegi ("islerim", "hesabimi goster", "ilanlarima bak"). Dolgu sozcukleri atilir;
    kalan metin bir hedef sozcugune (sonunda kisa bir ekle) denkse o hedef. Baska bir sey varsa (or. "bal stogum
    bitti") eslesmez; karar modele kalir."""
    words = [w for w in _fold(text).split() if w not in _book()["_filler"]]
    if not words or len(words) > 3:
        return None
    rest = " ".join(words)
    for d in destinations():
        for w in d["_words"]:
            if rest == w or (rest.startswith(w) and len(rest) - len(w) <= _SUFFIX and " " not in rest[len(w):]):
                return d
    return None


def here(path: str | None) -> dict | None:
    """Kisinin baktigi ekran (adresinden): vekil "burada", "bunu ekle" gibi sozu o ekrana gore anlar. Ad ve anlati
    sozlukten gelir; tarayicidan gelen adres yalniz aranir, modele gitmez."""
    book = _book()
    hits = [d for d in (*book["destinations"], *book["screens"]) if path and (h := (d.get("href") or "").partition("?")[0]) != "/"
            and h and (path == h or path.startswith(h + "/"))]
    d = max(hits, key=lambda x: len(x["href"]), default=None)
    return d and {"ad": d["label"], **({"ne": d["about"]} if d.get("about") else {})}


def stay(scr: dict | None, path: str | None) -> dict | None:
    """Kisi zaten o ekrandaysa "oraya git" dugmesi konmaz: istedigi sohbette, ayni yerde acilir."""
    if not scr or not path:
        return scr
    blocks = [b for b in scr.get("blocks") or [] if not (b.get("type") == "action" and b.get("href") == path)]
    return {**scr, "blocks": blocks} if any(b.get("type") != "header" for b in blocks) else None


_SUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d{1,6})(?:,\d{1,2})?\s*(?:tl|lira|₺|kredi)", re.I)


def credit_part(dest: dict, text: str) -> dict:
    """Kredi istegi hangi bolumu acar ("faturam nerede", "100 lira yükle") ve kac liralik. Tutar yalniz kisinin yazdigidir;
    paketi ve fiyati cekirdek denetler."""
    said = f" {_fold(text)}"
    part = next((p["open"] for p in dest.get("parts") or [] if any(f" {_fold(w)}" in said for w in p["words"])), None)
    m = _SUM.search(text) if part in (None, "topup") else None
    kurus = int(m[1].replace(".", "")) * 100 if m else None
    return {"open": "topup" if kurus else part, **({"amount_kurus": kurus} if kurus else {})}


@dataclass(frozen=True)
class Asked:
    """Kisinin kendi islerini sorusu: hangi listede (dest), hangi durumda (state), adinda ne gecen (words)."""
    dest: dict
    state: dict | None
    words: tuple[str, ...]


def asked_jobs(text: str) -> Asked | None:
    """ "yayındaki işlerim", "beni bekleyenler", "boya işimi bul". Durum ya da acik bir bulma sozu yoksa ("boya işim var")
    None: o bir is olabilir. Ada gore arama yalniz kisinin kendi isi denince yapilir ("işimi", "ilanlarım");
    "satılık ev ilanları" herkesin ilanlaridir."""
    book, words = _book()["find"], _fold(text).split()
    if not words or len(words) > FIND_WORDS:
        return None
    if (state := book["_alone"].get(" ".join(w for w in words if w not in book["_filler"]))) is not None:
        return Asked(by_key("isler"), state, ())
    noun = next(((i, base, d) for base, d in book["_nouns"] for i, w in enumerate(words)
                 if w.startswith(base) and len(w) - len(base) <= _SUFFIX), None)
    if noun is None:
        return None
    at, base, dest = noun
    own, verb = base.endswith("m"), any(w in book["_verbs"] for w in words)     # birinci kisi iyeligi: islerim, ilanim
    rest, state = words[:at] + [""] + words[at + 1:], None                      # bosluk: iki yandaki sozler birlesmez
    for phrase, s in book["_states"]:
        n = len(phrase)
        if (i := next((i for i in range(len(rest) - n + 1) if rest[i:i + n] == phrase), None)) is not None:
            rest, state = rest[:i] + rest[i + n:], s
            break
    rest = [w for w in rest if w and w not in book["_filler"]]
    if not (own or (dest["key"] == "isler" and not rest)) or not (state or (rest and (verb or dest["source"] == "goods"))):
        return None
    return Asked(dest, state, tuple(rest))


def _named(word: str, job: dict) -> bool:
    """Soz isin adinda ya da rolunde geciyor mu?"""
    return named(word, f"{job['title']} {job.get('role') or ''}")


def named(word: str, text: str) -> bool:
    """Katlanmis soz metnin bir sozcugu mu ("boya" - "Evimi boyatmak", "temizliği" - "Temizlik")?"""
    for t in _fold(text).split():
        if len(word) < 3 or len(t) < 3:
            if word == t:
                return True
        elif t.startswith(word) or word.startswith(t) and len(word) - len(t) <= _SUFFIX:
            return True
        elif len(word) > 6 and t.startswith(word[:-2]):     # yumusama ve ek: "temizligi" - "temizlik"
            return True
    return False


def job_items(jobs: list[dict], op: str | None = None) -> list[dict]:
    """job: satira dokununca isin durumu ve yapilabilecekler ayni yerde acilir (control.py), baska sayfaya gidilmez. op: orada onayi sorulacak islem."""
    return [{"href": "/is/" + j["intent_id"], "job": j["intent_id"], **({"op": op} if op else {}), "label": j["title"][:120],
             "sub": " · ".join(x for x in (j.get("role"), j.get("status")) if x)[:200] or None} for j in jobs[:SHOWN]]


async def find_jobs(conn: AsyncConnection, owner_id: UUID, text: str) -> tuple[dict, str, dict | None] | None:
    """Kisinin sordugu isleri: (hedef, yanit, ekran). Adiyla sordugu is bulunamazsa None: karar modelindir (belki baska
    sozle anlatiyor, belki yeni bir is istiyor)."""
    from app.agent.jobs import job_groups, list_jobs
    from app.screens.compose import chat_screen

    if (a := asked_jobs(text)) is None:
        return None
    if a.dest["source"] == "goods":      # "termos ürünlerim", "yayındaki ürünlerim"; adi uyan urun yoksa karar modelindir
        from app.agent import goods

        if a.state is not None and a.state.get("is") != "live":
            return None
        hit = await goods.mine(conn, owner_id, a.words, text if a.words else "")
        return hit and (a.dest, hit[0] or a.dest["empty"], chat_screen(hit[1]) if hit[1] else None)

    async def look(archived: bool) -> list[dict]:
        jobs = await list_jobs(conn, owner_id, limit=200, archived=archived)
        return [j for j in jobs if (not a.dest.get("filter") or j.get(a.dest["filter"]))
                and (a.state is None or not a.state.get("is") or a.state["is"] in job_groups(j))
                and all(_named(w, j) for w in a.words)]

    jobs = await look(bool(a.dest.get("archived")))
    if not jobs and a.words and a.state is None and not a.dest.get("archived"):
        jobs = await look(True)          # adiyla sorulan is Arsivde olabilir
    if not jobs:
        if a.words or a.state is None:
            return None
        return a.dest, a.state["empty"], None
    said = a.state["say"].format(n=len(jobs)) if a.state and not a.words else (
        "Bu işi buldum." if len(jobs) == 1 else f"Buna uyan {len(jobs)} işin var.")
    return a.dest, said, chat_screen([{"type": "links", "id": "nav_jobs", "items": job_items(jobs)}])


async def my_jobs(conn: AsyncConnection, owner_id: UUID, text: str) -> tuple[dict, str, dict | None] | None:
    """Bir isin sohbetinden sorulan isler: find_jobs ve duz liste ("işlerim", "ilanlarımı göster"). Iyelik eki sart:
    "ilanlar" ya da "arşiv" o isin sorusuna verilmis cevap olabilir."""
    if (hit := await find_jobs(conn, owner_id, text)) is not None:
        return hit
    dest = match(text)
    if dest is None or dest.get("source") not in OWN or not any(
            w.startswith(b) and b.endswith("m") for w in _fold(text).split() for b in dest["_words"]):
        return None
    if dest["source"] == "goods":
        said, scr = await shown_goods(conn, owner_id, dest)
        return dest, said, scr
    scr = await screen(conn, owner_id, None, False, dest)
    return dest, f"{dest['label']} burada.", scr


async def _read(conn: AsyncConnection, owner_id: UUID, act: str) -> list[dict]:
    """Isletme aracinin bugunku hali, sayfasina gitmeden: ayni okuma eylemi ("Stokta ne kaldı?") calisir. Isletme sayfasi yoksa bos."""
    from app.assistant import actions

    pages = await actions.owner_pages(conn, owner_id)
    if not pages:
        return []
    o = await actions.handle(conn, owner_id, pages, [{"action": act, "args": {}}])
    return [{"type": "text", "id": "nav_said", "text": o.reply}, *o.blocks]


async def shown_goods(conn: AsyncConnection, owner_id: UUID, dest: dict, text: str = "") -> tuple[str, dict | None]:
    """ "ürünlerim": kac urunun satista oldugu, katalogun ve urunler."""
    from app.agent import goods
    from app.screens.compose import chat_screen

    said, blocks = await goods.mine(conn, owner_id, text=text) or ("", [])
    return said or dest["empty"], chat_screen(blocks) if blocks else None


async def screen(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, verified: bool,
                 dest: dict, text: str = "") -> dict | None:
    """Hedefin bloklarini sohbete konacak ekran olarak kurar. Gosterilecek bir sey yoksa (or. modul kapali,
    randevu yok) None: istek modele birakilir. text: kisinin serbest cumlesi (modelin sectigi hedefte neyi sordugu)."""
    from app.screens.compose import chat_screen

    head = {"type": "header", "id": "nav_head", "text": dest["label"]}
    src = dest.get("source")
    if src == "jobs":
        from app.agent.jobs import list_jobs

        jobs = await list_jobs(conn, owner_id, limit=20, archived=bool(dest.get("archived")))
        if f := dest.get("filter"):
            jobs = [j for j in jobs if j.get(f)]
        if not jobs:
            return chat_screen([head, {"type": "text", "id": "nav_empty", "text": dest.get("empty") or dest["label"]}])
        return chat_screen([head, {"type": "links", "id": "nav_jobs", "items": job_items(jobs)}])

    if src == "goods":
        said, scr = await shown_goods(conn, owner_id, dest, text)
        return chat_screen([head, {"type": "text", "id": "nav_said", "text": said}, *(scr or {}).get("blocks", [])])

    if src == "credit":      # sayfaya gitmeden: bakiye, yukleme, hareketler ve faturalar sohbetin icinde
        return chat_screen([head, {"type": "credit", "id": "nav_credit", "data": credit_part(dest, text)}])

    if src == "license":     # meslek belgesi (138): numara forma yazilir, modele gitmez
        from app import licenses

        t = licenses.named_in(text)
        return chat_screen([head, {"type": "license", "id": "nav_license", "data": {"trade": t} if t else {}}])

    from app.agent.panel import panel

    p = await panel(conn, owner_id, role_edge_id, verified)
    if src == "page":
        if (need := dest.get("needs")) and not p.get(need):
            return None
        said = await _read(conn, owner_id, dest["act"]) if dest.get("act") else []
        if any(b.get("href") == dest["href"] for b in said):
            return chat_screen([head, *said])
        return chat_screen([head, *said, {"type": "action", "id": "nav_go", "label": dest["label"], "href": dest["href"]}])
    scr = p.get("screen") or {}
    if tab := dest.get("tab"):
        ids = next((t.get("blocks") or [] for t in scr.get("tabs") or [] if t.get("id") == tab), [])
    else:
        ids = dest.get("blocks") or []
    blocks = [b for b in scr.get("blocks") or [] if b.get("id") in ids]
    if not blocks:
        return None
    return chat_screen([head, *blocks, {"type": "action", "id": "nav_panel", "label": "Panelim'de aç", "href": "/panelim"}])
