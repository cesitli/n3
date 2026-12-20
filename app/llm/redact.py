"""Veri minimizasyonu (Anayasa 8.3): kimlik ve iletisim bilgisi model baglamina konmaz."""
import re

_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[e-posta]"),
    (re.compile(r"(?:\+?90[\s-]?)?\(?0?5\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}"), "[telefon]"),
    (re.compile(r"\b[1-9]\d{10}\b"), "[kimlik-no]"),               # TCKN benzeri 11 hane
    (re.compile(r"\bTR\d{2}(?:\s?\d{4}){5}\s?\d{2}\b", re.I), "[iban]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[kart-no]"),
]


def redact(text: str) -> str:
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
