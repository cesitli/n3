"""Niyet turune gore yol (cekirdek kurar, model degil).

Model niyet turunu ONERIR; ozet/onay metni, karsi tarafa gidecek mesaj ve saglayici kartinin
sorulari cekirdekten gelir (Anayasa 1.1 ve 5.3: onay ekrani eylemin gercek parametrelerini cekirdekten alir).

Hangi yollar oldugu (ve il + ilce isteyip istemedikleri, tur baglanip baglanmadigi) islem sozlugundedir
(kind='action', 031, app/actions.py); metinleri katalogdadir (kind='journey', app/catalog.py). Ikisi de veri:
yeni yol ya da metin degisikligi kod degisikligi istemez. Kodda yalniz yol olmayan kontrol turleri kalir.
"""
from __future__ import annotations

from app import actions
from app.catalog import Journey, current

__all__ = ["ANSWER", "CHAT_ONLY", "OFFER_BOOKING", "ROUTES", "Journey", "is_local", "journey_for", "kind_label",
           "kind_labels", "kinds", "routes"]

# Tohumdaki talep yollari (tip ipuclari icin). Calisirken etkin yollar: routes().
ROUTES: tuple[str, ...] = actions.SEED_ROUTES
DEFAULT_ROUTE = "get_service"
# answer: soruya cevap (bilgi, karsilastirma, hesap, kisa metin, site ya da kayit sorusu; answers.py). Cevap sonuctur.
ANSWER = "answer"
# Talep olusturmayan niyetler: sohbet yaniti verilir, niyet kaydi acilmaz.
CHAT_ONLY = {"smalltalk", ANSWER}
# offer_booking: isletme sahibi randevu VERIR (arz). Talep yolu yoktur; cekirdek randevu sayfasi kurar (booking.py).
OFFER_BOOKING = "offer_booking"
# Yol olmayan kontrol turleri: model bunlari da secebilir.
# new_action: istek sozlukteki hicbir isleme uymuyor; model islemi kendisi tanimlar (061, actionbuild.py).
NEW_ACTION = "new_action"
_CONTROL = CHAT_ONLY | {"unclear", OFFER_BOOKING, "manage", NEW_ACTION}
# Yolu olmayan isler icin sabit adlar; yollarin adlari katalogdadir (journey.label).
_OTHER_LABELS = {OFFER_BOOKING: "Sayfa", "unknown": "Genel"}


def routes() -> tuple[str, ...]:
    """Etkin talep yollari. Model yalniz bunlardan birini secer, yeni yol uretemez."""
    return actions.routes()


def kinds() -> set[str]:
    """Modelin secebilecegi tum niyet turleri."""
    return set(routes()) | _CONTROL


def is_local(kind: str | None) -> bool:
    """Yerinde yapilan is: ozetten once il + ilce zorunlu."""
    return actions.is_local(kind)


def journey_for(kind: str | None) -> Journey:
    j = current().journeys
    return j.get(kind or "") or j.get(actions.journey_key(kind) or "") or j[DEFAULT_ROUTE]


def kind_labels() -> dict[str, str]:
    """Kullaniciya gorunen is turu adlari (sabit kume; "Satış"/"Satmak" gibi ikilikler olusmaz).
    Metni katalogda olmayan yeni yol, sozlukteki adini kullanir."""
    j = current().journeys
    names = actions.labels()
    return {**{k: (j[k].label if k in j else names.get(k, k)) for k in routes()}, **_OTHER_LABELS}


def kind_label(kind: str | None) -> str:
    x = actions.get(kind) if kind not in routes() else None   # onerilen islem (061): sozlukteki adi
    return kind_labels().get(kind or "") or (x.label if x else _OTHER_LABELS["unknown"])
