"""Niyet turune gore yol (cekirdek kurar, model degil).

Model niyet turunu ONERIR; ozet/onay metni, karsi tarafa gidecek mesaj ve saglayici kartinin
sorulari cekirdekten gelir (Anayasa 1.1 ve 5.3: onay ekrani eylemin gercek parametrelerini cekirdekten alir).

Yollarin KENDISI (hangi akis var) koddadir: ROUTES. Metinleri ise veritabanindadir (kind='journey'
platform dugumleri, bkz. app/catalog.py); metin degisikligi kod degisikligi istemez.
"""
from __future__ import annotations

from app.catalog import Journey, current

__all__ = ["CHAT_ONLY", "KINDS", "LOCAL_KINDS", "OFFER_BOOKING", "ROUTES", "Journey", "journey_for",
           "kind_label", "kind_labels"]

# Talep yollari (akislar). Model yalniz bunlardan birini secer, yeni yol uretemez.
ROUTES: tuple[str, ...] = ("get_service", "sell_asset", "create_listing", "buy", "rent", "booking")
DEFAULT_ROUTE = "get_service"
# Talep olusturmayan niyetler: sohbet yaniti verilir, niyet kaydi acilmaz.
CHAT_ONLY = {"smalltalk"}
# offer_booking: isletme sahibi randevu VERIR (arz). Talep yolu yoktur; cekirdek randevu sayfasi kurar (booking.py).
OFFER_BOOKING = "offer_booking"
KINDS = set(ROUTES) | CHAT_ONLY | {"unclear", OFFER_BOOKING, "manage"}
# Yolu olmayan isler icin sabit adlar; yollarin adlari katalogdadir (journey.label).
_OTHER_LABELS = {OFFER_BOOKING: "İşletme sayfası", "unknown": "Genel"}
# Yerinde yapilan isler: ozetten once il + ilce zorunlu
LOCAL_KINDS = {"get_service", "booking"}


def journey_for(kind: str | None) -> Journey:
    j = current().journeys
    return j.get(kind or "") or j[DEFAULT_ROUTE]


def kind_labels() -> dict[str, str]:
    """Kullaniciya gorunen is turu adlari (sabit kume; "Satış"/"Satmak" gibi ikilikler olusmaz)."""
    return {**{k: journey_for(k).label for k in ROUTES}, **_OTHER_LABELS}


def kind_label(kind: str | None) -> str:
    return kind_labels().get(kind or "", _OTHER_LABELS["unknown"])
