"""Turkce metin yardimcilari ve il plaka tablosu (posta kodunun ilk iki hanesi = plaka)."""
from __future__ import annotations

import re

_FOLD = str.maketrans("çğıöşüâîûÇĞİÖŞÜÂÎÛ", "cgiosuaiucgiosuaiu")


def fold(s: str | None) -> str:
    """Karsilastirma anahtari: kucuk harf, Turkce harfler ASCII, noktalama bosluk."""
    s = (s or "").replace("İ", "i").replace("I", "ı").lower().translate(_FOLD)
    return " ".join(re.sub(r"[^0-9a-z]+", " ", s).split())


def words(s: str | None) -> list[str]:
    return fold(s).split()


def tr_lower(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower()


def tr_title(s: str | None) -> str:
    """'İLKADIM' -> 'İlkadım', 'terme' -> 'Terme', '19 mayıs' -> '19 Mayıs'."""
    out = []
    for w in " ".join((s or "").split()).split(" "):
        w = tr_lower(w)
        if w:
            first = {"i": "İ", "ı": "I"}.get(w[0], w[0].upper())
            out.append(first + w[1:])
    return " ".join(out)


_HARD = "fstkçşhp"   # sert unsuz: -ta/-te


def _last_vowel(s: str) -> str:
    return next((c for c in reversed(tr_lower(s)) if c in "aıoueiöüâîû"), "e")


def locative(name: str) -> str:
    """Ozel adin bulunma hali: "Samsun'da", "Gaziantep'te", "İzmir'de"."""
    last = tr_lower(name.strip())[-1:]
    return f"{name}'{'t' if last in _HARD else 'd'}{'a' if _last_vowel(name) in 'aıouâû' else 'e'}"


def question(word: str) -> str:
    """Soru eki: "kuaför" -> "mü", "temizlik firması" -> "mı"."""
    return {"a": "mı", "ı": "mı", "â": "mı", "o": "mu", "u": "mu", "û": "mu", "ö": "mü", "ü": "mü"}.get(_last_vowel(word), "mi")


def capital(s: str) -> str:
    """Listede tek basina duran ad: yalniz ilk harf buyuk ("ilaçlama" -> "İlaçlama", "boyacı" -> "Boyacı")."""
    return {"i": "İ", "ı": "I"}.get(s[:1], s[:1].upper()) + s[1:]


def heading(s: str) -> str:
    """Baslik yazimi: her sozcugun ilk harfi buyuk, gerisi yazildigi gibi ("camcı / PVC" -> "Camcı / PVC")."""
    return " ".join(w if w in ("ve", "ya", "da", "ile") else capital(w)
                    for w in s.split())


IL = {
    1: "Adana", 2: "Adıyaman", 3: "Afyonkarahisar", 4: "Ağrı", 5: "Amasya", 6: "Ankara", 7: "Antalya",
    8: "Artvin", 9: "Aydın", 10: "Balıkesir", 11: "Bilecik", 12: "Bingöl", 13: "Bitlis", 14: "Bolu",
    15: "Burdur", 16: "Bursa", 17: "Çanakkale", 18: "Çankırı", 19: "Çorum", 20: "Denizli", 21: "Diyarbakır",
    22: "Edirne", 23: "Elazığ", 24: "Erzincan", 25: "Erzurum", 26: "Eskişehir", 27: "Gaziantep", 28: "Giresun",
    29: "Gümüşhane", 30: "Hakkari", 31: "Hatay", 32: "Isparta", 33: "Mersin", 34: "İstanbul", 35: "İzmir",
    36: "Kars", 37: "Kastamonu", 38: "Kayseri", 39: "Kırklareli", 40: "Kırşehir", 41: "Kocaeli", 42: "Konya",
    43: "Kütahya", 44: "Malatya", 45: "Manisa", 46: "Kahramanmaraş", 47: "Mardin", 48: "Muğla", 49: "Muş",
    50: "Nevşehir", 51: "Niğde", 52: "Ordu", 53: "Rize", 54: "Sakarya", 55: "Samsun", 56: "Siirt", 57: "Sinop",
    58: "Sivas", 59: "Tekirdağ", 60: "Tokat", 61: "Trabzon", 62: "Tunceli", 63: "Şanlıurfa", 64: "Uşak",
    65: "Van", 66: "Yozgat", 67: "Zonguldak", 68: "Aksaray", 69: "Bayburt", 70: "Karaman", 71: "Kırıkkale",
    72: "Batman", 73: "Şırnak", 74: "Bartın", 75: "Ardahan", 76: "Iğdır", 77: "Yalova", 78: "Karabük",
    79: "Kilis", 80: "Osmaniye", 81: "Düzce",
}
IL_BY_FOLD = {fold(v): v for v in IL.values()} | {"icel": "Mersin", "maras": "Kahramanmaraş",
                                                  "urfa": "Şanlıurfa", "afyon": "Afyonkarahisar",
                                                  "antep": "Gaziantep", "istanbul": "İstanbul"}


def il_from(postcode: str | None, region: str | None, locality: str | None) -> str | None:
    """Ili posta kodundan (ilk iki hane = plaka), yoksa 'TR-55' bolge kodundan, yoksa yerlesim adindan bulur."""
    pc = re.sub(r"\D", "", postcode or "")
    if len(pc) == 5 and 1 <= int(pc[:2]) <= 81:
        return IL[int(pc[:2])]
    m = re.fullmatch(r"TR-(\d{2})", (region or "").strip().upper())
    if m and 1 <= int(m.group(1)) <= 81:
        return IL[int(m.group(1))]
    return IL_BY_FOLD.get(fold(region)) or IL_BY_FOLD.get(fold(locality))


def phone_e164(raw: str | None) -> str | None:
    """Turkiye numarasini +90XXXXXXXXXX bicimine getirir; degilse None."""
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("0090"):
        d = d[4:]
    elif d.startswith("90") and len(d) == 12:
        d = d[2:]
    elif d.startswith("0") and len(d) == 11:
        d = d[1:]
    if re.fullmatch(r"[2-58]\d{9}", d):
        return "+90" + d
    return None


def is_mobile(e164: str | None) -> bool:
    return bool(e164 and re.fullmatch(r"\+905\d{9}", e164))
