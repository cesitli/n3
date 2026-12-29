"""Kural katmani sozlukleri (Anayasa 1.2, 16.1 katman 0): sektor ve konu listeleri kodda degil, veri dosyasinda.

  db/seed/local_cards.json  ozel nitelikli konu sozcukleri (saglik, siyasi gorev, dernek) ve riza verilmis
                            hassas iste modelsiz kurulan yerel kartlar (app/agent/split.py, local_cards.py)
  db/seed/chat_hints.json   isletme rolu ipucu, sayfa kaleminin hizmet oldugunu gosteren
                            genel sozcukler (is yolunu bulan kokler islem sozlugundedir: app/actions.py, guess)
  db/seed/question_guard.json  modelin onerdigi sorulardan hic sorulmayacaklar (kisisel bilgi) ve sablona yalniz
                            yonetici onayiyla girebilecekler (tutar, hukuk); app/agent/templates.py
  db/seed/text_guard.json   modelin yazdigi ilan metninde kaynaksiz gecemeyecek iddialar; app/agent/listing_text.py

Dosyalar acilista bir kez okunur ve denetlenir. Bozuksa uygulama acilmaz: sessizce bos kalan bir hassas konu
listesi saglik metnini modele kacirabilir. Yeni konu, kart ya da ipucu icin kod degismez; dosya degisir.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

SEED_DIR = Path(__file__).resolve().parent.parent / "db" / "seed"
_MAX_WORDS = 200


def _words(v, where: str) -> tuple[str, ...]:
    if not isinstance(v, list) or not 1 <= len(v) <= _MAX_WORDS:
        raise ValueError(f"{where}: words 1-{_MAX_WORDS} ogeli liste olmali")
    out = tuple(" ".join(str(w).split()) for w in v)
    if any(not 2 <= len(w) <= 40 for w in out):
        raise ValueError(f"{where}: her sozcuk 2-40 karakter olmali")
    return out


def lower_tr(text: str) -> str:
    """Turkce kucuk harf: I -> ı, İ -> i. (Python'un IGNORECASE'i ı ile i'yi ayni sayar: "dış" "diş" olurdu.)"""
    return (text or "").replace("I", "ı").replace("İ", "i").lower()


@dataclass(frozen=True)
class Words:
    """Kelime basindan kok eslesmesi, Turkce buyuk/kucuk harfle: "diş" -> "dişçi", "Dişleri"; "dış" degil.
    skip: kokle baslayan ama baska anlama gelen sozcukler ("ilaçlama" ilac degil, "dişli" dis degil); eslesme
    ayni yerde bir skip koku de basliyorsa sayilmaz."""
    rx: re.Pattern
    skip: re.Pattern | None = None

    def search(self, text: str) -> str | None:
        t = lower_tr(text)
        for m in self.rx.finditer(t):
            if not (self.skip and self.skip.match(t, m.start())):
                return m.group(1)
        return None


def _alt(words: tuple[str, ...]) -> str:
    return "|".join(re.escape(lower_tr(w)) for w in sorted(words, key=len, reverse=True))


def words_rx(words: tuple[str, ...], skip: tuple[str, ...] = ()) -> Words:
    return Words(re.compile(r"\b(" + _alt(words) + ")"), re.compile(r"(?:" + _alt(skip) + ")") if skip else None)


def _load(name: str) -> dict:
    data = json.loads((SEED_DIR / name).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"{name}: nesne bekleniyor")
    return data


def seed_json(name: str) -> dict:
    """Baska modullerin okudugu tohum dosyasi (or. places/ask.py)."""
    return _load(name)


# ---------------------------------------------------------------------------
# Hassas konular ve yerel kartlar
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Sensitive:
    category: str
    rx: Words
    role: str | None = None   # model yokken onerilen rol adi
    practice: re.Pattern | None = None   # bu konuda calisan isletme / meslek adlari ve musterisine verdigi ad
    animals: Words | None = None         # bu konu bir hayvani anlatiyorsa kisisel veri degildir ...
    person: Words | None = None          # ... meger ki cumlede bir insan da gecsin

    def rest(self, text: str) -> str:
        """Isletme, meslek ve musteri adlari (ekleriyle) cikarilinca kalan metin."""
        return self.practice.sub(" ", lower_tr(text)) if self.practice else text


def _component(c, shared: dict, where: str) -> dict:
    if isinstance(c, str):
        if c not in shared:
            raise ValueError(f"{where}: bilinmeyen ortak bilesen {c}")
        return dict(shared[c])
    if not isinstance(c, dict):
        raise TypeError(f"{where}: bilesen nesne ya da ortak bilesen adi olmali")
    if "select" in c:
        opts = c.get("options")
        if not isinstance(opts, list) or not opts:
            raise ValueError(f"{where}: secimde secenek yok")
        return {"type": "single_select", "id": str(c["select"]), "label": str(c["label"]),
                "required": bool(c.get("required", True)), "allow_other": bool(c.get("allow_other", True)),
                "options": [{"id": f"o{i}", "label": str(o)} for i, o in enumerate(opts)]}
    return dict(c)


def _card(c: dict, shared: dict, where: str) -> dict:
    if not isinstance(c, dict) or not str(c.get("title") or "").strip():
        raise ValueError(f"{where}: kartin basligi yok")
    comps = c.get("components")
    if not isinstance(comps, list) or not comps:
        raise ValueError(f"{where}: kartin bileseni yok")
    return {"title": str(c["title"]), "components": [_component(x, shared, where) for x in comps]}


@dataclass(frozen=True)
class LocalCards:
    reply: str
    sensitive: tuple[Sensitive, ...]
    cards: tuple[tuple[Words, dict], ...]
    fallback: dict


def load_local(name: str = "local_cards.json") -> LocalCards:
    d = _load(name)
    shared = d.get("shared") or {}
    sens = []
    for i, s in enumerate(d.get("sensitive") or []):
        cat = str(s.get("category") or "")
        if not re.fullmatch(r"[a-z][a-z_]{1,29}", cat):
            raise ValueError(f"{name}: sensitive[{i}] kategori adi gecersiz")
        skip = _words(s["skip"], f"{name}: {cat} skip") if s.get("skip") else ()
        own = [w for k in ("practice", "clients") if s.get(k) for w in _words(s[k], f"{name}: {cat} {k}")]
        sens.append(Sensitive(cat, words_rx(_words(s.get("words"), f"{name}: {cat}"), skip), s.get("role") or None,
                              re.compile(r"\b(?:" + _alt(tuple(own)) + r")\w*") if own else None,
                              words_rx(_words(s["animals"], f"{name}: {cat} animals")) if s.get("animals") else None,
                              words_rx(_words(s["person"], f"{name}: {cat} person"), tuple(s.get("person_skip") or ())) if s.get("person") else None))
    if not sens:
        raise ValueError(f"{name}: hassas konu listesi bos olamaz")
    cards = tuple((words_rx(_words(c.get("words"), f"{name}: cards[{i}]")), _card(c, shared, f"{name}: cards[{i}]"))
                  for i, c in enumerate(d.get("cards") or []))
    return LocalCards(reply=str(d.get("reply") or "").strip(), sensitive=tuple(sens), cards=cards,
                      fallback=_card(d.get("fallback"), shared, f"{name}: fallback"))


# ---------------------------------------------------------------------------
# Sohbet ipuclari
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ChatHints:
    business_role: str
    business_rx: Words
    service_words: tuple[str, ...]                   # bir seye yapilan is ("bakım", "montaj"): kalem urun degil hizmettir


def load_hints(name: str = "chat_hints.json") -> ChatHints:
    d = _load(name)
    br = d.get("business_role") or {}
    if not str(br.get("label") or "").strip():
        raise ValueError(f"{name}: business_role.label zorunlu")
    return ChatHints(business_role=str(br["label"]),
                     business_rx=words_rx(_words(br.get("words"), f"{name}: business_role")),
                     service_words=_words(d.get("service_words"), f"{name}: service_words"))


@dataclass(frozen=True)
class QuestionGuard:
    never: Words
    hold: tuple[tuple[str, Words], ...]


def load_guard(name: str = "question_guard.json") -> QuestionGuard:
    d = _load(name)
    hold = d.get("hold")
    if not isinstance(hold, dict) or set(hold) != {"money", "legal"}:
        raise ValueError(f"{name}: hold money ve legal listeleri zorunlu")
    return QuestionGuard(never=words_rx(_words(d.get("never"), f"{name}: never")),
                         hold=tuple((k, _loose(_words(v, f"{name}: {k}"))) for k, v in hold.items()))


def _loose(words: tuple[str, ...]) -> Words:
    """Rakama ya da isarete bitisik yazilan birim de bulunur: "500TL", "₺500"."""
    return Words(re.compile(r"(?<![^\W\d_])(" + _alt(words) + ")"))


@dataclass(frozen=True)
class TextGuard:
    claims: Words                      # sahibinin bilgisinde gecmiyorsa yazilamaz
    plain: tuple[str, ...]             # bilgi tasimayan sozcukler (katlanmamis)
    numbers: dict[str, int]


def load_text_guard(name: str = "text_guard.json") -> TextGuard:
    d = _load(name)
    nums = d.get("numbers")
    if not isinstance(nums, dict) or not nums or any(type(v) is not int for v in nums.values()):
        raise ValueError(f"{name}: numbers {{sozcuk: sayi}} olmali")
    return TextGuard(claims=words_rx(_words(d.get("claims"), f"{name}: claims")),
                     plain=_words(d.get("plain"), f"{name}: plain"), numbers={lower_tr(k): v for k, v in nums.items()})


GUARD = load_guard()
TEXT = load_text_guard()
LOCAL = load_local()
HINTS = load_hints()
