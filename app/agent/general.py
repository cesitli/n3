"""Ozel nitelikli bir konuda genel bilgi sorusu mu, kisisel cumle mi (Anayasa 8.1, 13.12)?

"Dernek nasıl kurulur", "gebelikte ne yenir" kimsenin sagligini ya da uyeligini soylemez: kisisel veri degildir, cevaplanir.
"Kanser tedavim ne kadar sürer", "eşim hamile ne yemeli" birinin bilgisidir: riza ister, rizasiz modele gitmez.
Karar kuraldir, model cagrilmaz (metin zaten bu karardan once modele gidemez). Emin olunamayan cumle rizaya gider.
Sozcukler kodda degil db/seed/general_question.json'dadir.
"""
from __future__ import annotations

import re
from functools import lru_cache

from app.lexicon import seed_json
from app.places.tr import fold

MAX_LEN = 160        # uzun anlati genel soru sayilmaz

# Birinci sahis: iyelik ("ilacım", "hastalığımdan", "derneğimiz") ve eylem ("kullanıyorum", "yapmalıyız", "alsam")
_MINE = re.compile(r"^\w*[aeiou](?:m(?:i|u|in|un|a|e|da|de|dan|den|la|le|daki|deki|dir)?|m[iu]z(?:[iuae]|[iu]n|d[ae]n?|l[ae])?)$|^\w+[yr][iu]z$")
# Olmus ya da olmakta olan bir sey, birinin durumunu anlatir ("ameliyat oldu", "kanser olmuş", "ağrıyor")
_TOLD = re.compile(r"^\w{2,}(?:[dt][iu]|m[iu]s)(?:m|k|n|n[iu]z|l[ae]r|t[iu]r)?$|^\w+[iu]yor\w*$")
_AGE = re.compile(r"\b\d+ (?:yas|aylik|haftalik|gunluk)\w*")
_YES_NO = re.compile(r"\w+(?:[aeiu]r|m[ae]z|[iu]c[iu]|l[iu]|sal|mal|gerek\w*|yasak|zorunlu|serbest) m[iu]\b")
_CASE = r"(?:n?[iu]n|[yn]?[iuae]|d[ae]n?|t[ae]n?|y?l[ae]|l[iu]k)?"


@lru_cache(maxsize=1)
def _book() -> dict:
    d = seed_json("general_question.json")
    return {"ask": re.compile(r"\b(?:" + "|".join(d["ask"]) + r")\b"),
            "tell": re.compile(r"\b(?:" + "|".join(d["tell"]) + r")\b"),
            "follow": re.compile(r"^(?:" + "|".join(d["follow"]) + r")\b"),
            "refers": re.compile(r"\b(?:" + "|".join(d["refers"]) + r")"),
            "personal": re.compile(r"\b(?:" + "|".join(d["personal"]) + r")\b"),
            "names": re.compile(r"^(?:" + "|".join(d["names"]) + rf"){_CASE}$"),
            "people": tuple(d["people"]), "not_mine": tuple(d["not_mine"]), "not_past": tuple(d["not_past"])}


def _named(text: str) -> bool:
    """Cumle icinde buyuk harfle baslayan sozcuk (yer adi degilse) bir kisiyi ya da kurumu anar."""
    from app.places.areas import cities

    places = {fold(c) for c in cities()} | {"turkiye", "turk", "turkce"}
    words = re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", text)
    caps = [w for w in words[1:] if w[0].isupper() and not w.split("'")[0].split("’")[0].isupper()]
    if len(words) > 2 and len(caps) == len(words) - 1:
        return False      # her sozcugu buyuk yaziyor: ozel ad ayirt edilemez, ad listesi bakar
    return any(fold(re.split(r"['’]", w)[0]) not in places for w in caps)


def about_someone(text: str) -> bool:
    """Cumle belli bir kisiyi (yazanin kendisi, yakini, adi gecen biri) anlatiyor mu? Kuskuda evet."""
    b = _book()
    low = fold(re.sub(r"['’]\w+", "", text))
    if len(text) > MAX_LEN or b["personal"].search(low) or _AGE.search(low) or _named(text):
        return True
    for w in re.findall(r"\w+", low):
        if b["names"].match(w) or w.startswith(b["people"]):
            return True
        if _MINE.match(w) and not w.startswith(b["not_mine"]):
            return True
        if _TOLD.match(w) and not w.startswith(b["not_past"]):
            return True
    return False


def told_by_me(word: str) -> bool:
    """Sozcuk birinci sahis mi ("tedavim", "hastalandım")?"""
    return bool(_MINE.match(fold(word)))


def points_back(text: str) -> bool:
    """Kisisel soz onceki konuya mi baglaniyor ("bende bunların hepsi var", "annemde de var")?"""
    return bool(_book()["refers"].search(fold(text))) and about_someone(text)


def _asks(low: str) -> bool:
    b = _book()
    return bool(b["ask"].search(low) or b["tell"].search(low) or _YES_NO.search(low))


def general_question(text: str) -> bool:
    """Yalniz bilgi isteyen, kimseyi anlatmayan soru."""
    return _asks(fold(text)) and not about_someone(text)


def follows_up(text: str) -> bool:
    """Onceki genel sorunun devami ("peki kaç gün sürer", "devam et"); yeni bir istek ya da kisisel soz degil."""
    low = fold(text)
    return (_asks(low) or bool(_book()["follow"].search(low))) and not about_someone(text)


__all__ = ["about_someone", "follows_up", "general_question", "points_back", "told_by_me"]
