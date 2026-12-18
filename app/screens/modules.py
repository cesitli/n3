"""Moduller: her is alani (randevu, kiralama, siparis, mesaj, yorumlar...) kendi bloklarini uretir.

Bir modul yeni bir yetenek demektir; ekrana eklemek icin tarayiciya kod yazilmaz, modul burada kaydolur ve
katalogdaki bloklardan birini (ya da birkacini) uretir. Ileride CRM, IK, stok gibi moduller de ayni sekilde
kaydolur (bkz. N3 dinamik arayuz ve modul plani).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

# listing: match.public_listing ciktisi. Donus: blok sozlukleri (blocks.py semasinda).
PublicBlocks = Callable[[dict], list[dict]]


@dataclass(frozen=True)
class Module:
    key: str                 # yetenek adi (attributes.capabilities icindeki)
    label: str               # insan icin ad (panel, yonetim)
    public: PublicBlocks     # kaydin herkese acik sayfasinda urettigi bloklar
    interactive: bool = True  # musteriye bir sey yaptiran blok mu (ilki "primary" vurgulanir)


def _booking(x: dict) -> list[dict]:
    b = x.get("booking")
    return [{"type": "booking", "id": "booking", "title": "Randevu al", "data": b}] if b else []


def _rental(x: dict) -> list[dict]:
    r = x.get("rental")
    return [{"type": "rental", "id": "rental", "title": "Kirala", "data": r}] if r else []


def _order(x: dict) -> list[dict]:
    o = x.get("order")
    return [{"type": "order", "id": "order", "title": "Sipariş ver", "data": o}] if o else []


def _quote(x: dict) -> list[dict]:
    return [{"type": "message", "id": "message", "title": "Mesaj bırak ya da teklif iste",
             "help": "Ne istediğini kısaca yaz, numaranı yalnız bu sayfanın sahibine bırak. Sahibi sana döner."}]


REGISTRY: dict[str, Module] = {m.key: m for m in (
    Module("booking", "Randevu", _booking),
    Module("rental", "Kiralama", _rental),
    Module("order", "Sipariş", _order),
    Module("quote", "Mesaj / teklif", _quote),
)}


def get(key: str) -> Module | None:
    return REGISTRY.get(key)
