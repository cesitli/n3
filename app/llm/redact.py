"""Veri minimizasyonu (Anayasa 8.3): kimlik ve iletisim bilgisi model baglamina konmaz."""
import re
from urllib.parse import urlsplit

from app.config import get_settings

_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[e-posta]"),
    (re.compile(r"(?:\+?90[\s-]?)?\(?0?5\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}"), "[telefon]"),
    (re.compile(r"\b[1-9]\d{10}\b"), "[kimlik-no]"),               # TCKN benzeri 11 hane
    (re.compile(r"\bTR\d{2}(?:\s?\d{4}){5}\s?\d{2}\b", re.I), "[iban]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[kart-no]"),
]


# Baglantinin icindeki anahtar (bayi baglantisi, paylasim jetonu, parola): adi anahtar diyen deger, UUID ya da harf ve
# rakam karisik uzun parca. Sitenin adi ve yolun geri kalani durur (13.19 g).
_LINK = re.compile(r"https?://[^\s<>\"']+", re.I)
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_NAMED = re.compile(r"([?&;#][^=&\s]*(?:key|token|secret|pass|pwd|[sş]ifre|parola|anahtar|auth|sign)[^=&\s]*=)[^&\s#]+", re.I)
_OPAQUE = re.compile(rf"(?<=[/=]){_UUID}(?![\w-])|(?<=[/=])(?=[a-z_]*\d)(?=[\d_]*[a-z])\w{{16,}}(?![\w-])", re.I)
_LOGIN = re.compile(r"(?<=//)[^/\s@]+:[^/\s@]+@")


def _link(m: re.Match) -> str:
    u = m.group()
    own = urlsplit(get_settings().public_base_url).hostname
    try:
        if own and urlsplit(u).hostname == own:      # kendi sayfamizin adresindeki kimlik gizli degildir
            return u
    except ValueError:
        pass
    return _OPAQUE.sub("[gizli]", _NAMED.sub(r"\1[gizli]", _LOGIN.sub("[gizli]@", u)))


def keyed(url: str) -> bool:
    """Baglanti anahtar tasiyor mu."""
    return _LINK.sub(_link, url) != url


def redact(text: str) -> str:
    text = _LINK.sub(_link, text)
    for rx, repl in _PATTERNS:
        text = rx.sub(repl, text)
    return text


# Ozel nitelikli veri isareti (Anayasa 8.1-8.2). Kaba bir ilk suzgectir, tam degildir:
# eslesirse metin dis modele GONDERILMEZ, yedek kartla devam edilir. "ilaçlama" (bocek ilaclama) bir is alanidir,
# ilac degildir; "ilaçları" yine hassastir.
_SENSITIVE = re.compile(
    r"\b(sağlık|saglik|hastal|teşhis|teshis|ilaç(?!lam|lat|lan)|ilac(?!lam|lat|lan)|tedavi|ameliyat|psikolo|psikiyat|engelli"
    r"|hamile|gebelik|hiv|kanser|siyasi|parti üye|sendika|dini inan|mezhep|cinsel|sabıka|sabika)",
    re.IGNORECASE,
)


def has_sensitive(text: str) -> bool:
    return bool(_SENSITIVE.search(text))
