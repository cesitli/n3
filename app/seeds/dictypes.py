"""Resmi sozluklerden is turu: db/seed/rules/dictionary_types.json -> db/seed/dictionary_types.json (111 yukler).

Meslek kollari (027, esnaf_meslek) ve urun siniflari (049, TUIK CPA) sistemde duruyordu ama is turu degildi; kullanici
bu islerin cogunu baslatamiyordu. Kural: katalogda karsiligi olmayan her kayit bir tur olur. Karsilik, kaydin ana
sozcugunun katalogdaki bir turun kokune ya da adina esit olmasidir ("Marangozluk" -> marangoz turu zaten var); o kayit
atlanir ve dosyada "covered" altinda hangi ture dustugu yazar. Ozel nitelikli alan (saglik vb., KVKK md.6 ve 9) ve
ayarlardaki "skip" kodlari tur olmaz.

Yeni turler (attributes.pages = "content"): giris sayfasi acilir, ama Google'a ve site haritasina yalniz o turden
gercek icerik (isletme, ilan, talep, rehber) gelince girer; ana ekranin tur listelerinde kalabalik yapmaz, yazinca
bulunur (adi ve kokleri). Koklerin onceligi tohum turlerden dusuktur (guess_rank).

  python -m app.seeds.dictypes          # dosyayi yeniden uretir (sozluk ya da ayar degisince)
"""
from __future__ import annotations

import json
import re

from app.agent.split import sensitive_category
from app.places.tr import fold
from app.seeds import ROOT, rules

OUT = ROOT / "db" / "seed" / "dictionary_types.json"
KEY_MAX = 39


_VAGUE = re.compile(r"^(?:başka yerde sınıflandırılmamış\s+)?(?:diğer\s+)?", re.IGNORECASE)


def _clean(label: str) -> str:
    """Sayfa basligina girecek ad: parantez ici, noktali virgulden sonrasi ve "Başka yerde sınıflandırılmamış diğer"
    atilir. "Merkezi ısıtma için radyatörler; kızgın su ..." -> "Merkezi ısıtma için radyatörler"."""
    s = re.sub(r"\s*\([^)]*\)?", "", label).replace("…", "").split(";")[0].strip(" ,;.")
    s = re.sub(r"\s{2,}", " ", _VAGUE.sub("", s, count=1)).strip()
    return s[:1].replace("i", "İ").upper() + s[1:] if s else s


def _short(label: str, room: int, single: bool = False) -> str | None:
    """Sayfa basligina sigan ad ya da None. Uzun adin ilk virgulden onceki kismi, kendi basina bir ad ise (
    "Kol saatleri", "Elektrik makineleri imalatı, kurulumu, onarımı" -> "Elektrik makineleri imalatı"). "ve" ile
    kesilmez: "Elektrik dağıtım ve kontrol cihazları" "Elektrik dağıtım" olmaz. Sigmayan ad tur olmaz (yaniltici kisa
    ad uydurulmaz)."""
    if len(label) <= room:
        return label
    first = label.split(",")[0].strip()
    return first if len(first) <= room and _whole(first, single) else None


_HALF = re.compile(r"(?:l[ae]r[iu]n|n[iu]n|m[iu]s)$")   # tamlamanin ilk yarisi ya da sifat: "Makinelerin", "Damıtılmış"


def _whole(part: str, single: bool = False) -> bool:
    """Kesilmis parca kendi basina bir ad mi: en az iki sozcuk ve yarim tamlama yok ("Gıda, içecek ve tütün işleme
    makineleri" -> "Gıda" degil; "Makinelerin onarım ve bakım hizmetleri" -> "Makinelerin onarım" degil)."""
    words = re.findall(r"[a-z]+", fold(part))
    return bool(words) and (single or len(words) >= 2) and not _HALF.search(words[-1])


def _stem(word: str, suffixes: list[str]) -> str:
    for s in suffixes:
        if word.endswith(s) and len(word) - len(s) >= 4:
            return word[: -len(s)]
    return word


def _tokens(label: str, cfg: dict) -> list[tuple[int, str]]:
    """Anlamli sozcuklerin kokleri ve adda kacinci sozcuk olduklari."""
    stop = set(cfg["stop"])
    words = re.findall(r"[a-z0-9]+", fold(label))
    return [(i, _stem(w, cfg["suffixes"])) for i, w in enumerate(words) if w not in stop and len(w) >= 4 and not w.isdigit()]


def _search_words(toks: list[tuple[int, str]], used: set[str]) -> list[str]:
    """Talep metninde turu bulan kok: adda yan yana iki anlamli sozcuk varsa ikisi birlikte ("prefabrik yapi"), yoksa tek
    uzun kok ("manav"). Katalogda baska turun koku olan alinmaz; tek ve kisa kok (her cumlede gecer) alinmaz."""
    if len(toks) >= 2 and toks[1][0] == toks[0][0] + 1 and toks[0][1] != toks[1][1]:
        w = f"{toks[0][1]} {toks[1][1]}"
    elif toks and len(toks[0][1]) >= 5:
        w = toks[0][1]
    else:
        return []
    return [] if w in used else [w]


def _key(label: str, taken: set[str]) -> str:
    words = re.findall(r"[a-z0-9]+", fold(label.split(",")[0]))
    out = ""
    for w in words:
        if len(out) + len(w) + (1 if out else 0) > KEY_MAX:
            break
        out = f"{out}_{w}" if out else w
    out = out or "tur"
    if not out[0].isalpha():
        out = "t_" + out
    base, n = out[: KEY_MAX - 3], 2
    while out in taken:
        out, n = f"{base}_{n}", n + 1
    taken.add(out)
    return out


def _base(word: str) -> str:
    """Karsilastirma icin meslek eki atilir: "emlakci" -> "emlak", "fotografci" -> "fotograf"."""
    return re.sub(r"(?<=.{4})(?:c[iu]|ç[ıiuü])$", "", word)


def _labels(catalog: list[dict]) -> dict[str, str]:
    """Katalogdaki tur adlari (katlanmis, meslek eki atilmis) -> tur anahtari. Yalniz ad: kokler ("firin" beyaz esya
    turunde de gecer) karsilik saymak icin fazla genis."""
    out: dict[str, str] = {}
    for t in catalog:
        for part in re.split(r"\s*/\s*", fold(t.get("label", ""))):
            if part:
                out.setdefault(part, t["key"])
                out.setdefault(_base(part), t["key"])
    return out


def _words(catalog: list[dict]) -> set[str]:
    return {fold(w).strip() for t in catalog
            for w in [*t.get("words", []), *t.get("business_words", []), *t.get("item_words", [])] if w}


def _skipped(code: str, skip: list[str]) -> bool:
    return any(code.startswith(s) for s in skip)


def build() -> dict:
    cfg = rules("dictionary_types")
    catalog = json.loads((ROOT / "db" / "seed" / "catalog.json").read_text(encoding="utf-8"))["type"]
    known = {t["key"] for t in catalog}
    names = _labels(catalog)
    used = _words(catalog) | set(names)
    taken = set(known)
    types, covered, left_out = [], [], []
    seen: set[str] = set()
    for src in cfg["sources"]:
        data = json.loads((ROOT / src["file"]).read_text(encoding="utf-8"))[src["list"]]
        for r in data:
            code = r.get("code") or ""
            if "level" in src and (r.get("level") != src["level"]
                                   or not src["code_from"] <= code[:2] <= src["code_to"]):
                continue
            official = _clean(r["label"])
            label = _short(official, cfg["label_max"], bool(src.get("cut_single")))
            why = ("sayfa basligina sigmayan ad" if label is None else
                   "ayarlarda disarida" if _skipped(code, src.get("skip", [])) else
                   "ozel nitelikli" if sensitive_category(official) else
                   "ilan konusu olamaz" if set(re.findall(r"[a-z]+", fold(official))) & set(cfg["skip_words"]) else None)
            if why:
                left_out.append({"scheme": src["scheme"], "code": code, "label": official, "why": why})
                continue
            toks = _tokens(label, cfg)
            # Karsilik: adin tamami katalogdaki bir turun adi, ya da tek sozcuklu ad ("Marangozluk") o ad.
            # "Oto boyacılık" iki sozcuktur: ev boyacisi turune dusmez.
            raw = [w for w in re.findall(r"[a-z0-9]+", fold(label)) if w not in cfg["connectors"]]
            hit = next((names[w] for w in [fold(label), *([t for _, t in toks] if len(raw) == 1 else [])] if w in names), None)
            if hit:
                covered.append({"scheme": src["scheme"], "code": code, "label": label, "type": hit})
                continue
            parent = src.get("parent") or next((src["parents_by_group"][p] for p in r.get("parents", [])
                                                if p in src.get("parents_by_group", {})), None)
            if parent and parent not in known:
                raise SystemExit(f"ust tur katalogda yok: {parent}")
            a = {"label": label, **({"official_label": official} if official != label else {}), "tier": "seed", "pages": "content", "guess_rank": cfg["guess_rank"],
                 "origin": {"by": "dictionary", "scheme": src["scheme"], "code": code},
                 "words": _search_words(toks, used | seen)}
            seen.update(a["words"])
            if parent:
                a["parents"] = [parent]
            if src.get("routes"):
                a["routes"] = src["routes"]
            types.append({"key": _key(label, taken), "attributes": a})
    return {"_note": "app/seeds/dictypes.py uretir; elle duzenlenmez. 111 yukler.",
            "types": types, "covered": covered, "left_out": left_out}


def main() -> None:
    d = build()
    OUT.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(d['types'])} tur, {len(d['covered'])} katalogda var, {len(d['left_out'])} disarida -> {OUT}")


if __name__ == "__main__":
    main()
