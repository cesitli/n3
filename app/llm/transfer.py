"""Ozel nitelikli verinin modele gonderilip gonderilemeyecegi (KVKK md.6 ve 9, v1.2).

Iki sart birlikte aranir:
1. Kullanicinin o is icin verdigi acik riza (KVKK md.6) -> is kaydinda `consent_model`.
2. Saglayici yurt disindaysa KVKK md.9 kapsaminda bir aktarim dayanagi -> N3_LLM_TRANSFER_BASIS.
   Duzenli (arizi olmayan) aktarimda acik riza tek basina dayanak degildir; standart sozlesme
   (imzadan sonra 5 is gunu icinde Kurul'a bildirim), yeterlilik karari veya yurt ici barindirma gerekir.
Yerel/sahte saglayici (katman < 3) yurt disi aktarim yapmaz.
"""
from __future__ import annotations

from app.config import get_settings
from app.llm.client import get_provider

BASES = {"none", "adequacy", "standard_contract", "domestic"}


def transfer_basis() -> str:
    b = (get_settings().llm_transfer_basis or "none").strip().lower()
    return b if b in BASES else "none"


def is_external() -> bool:
    return get_provider().tier >= 3 and transfer_basis() != "domestic"


def special_data_allowed() -> bool:
    """Rizali ozel nitelikli veri modele gidebilir mi (saglayici/dayanak acisindan)."""
    return not is_external() or transfer_basis() != "none"


def may_send(constraints: dict | None) -> bool:
    """Bu isin metni modele gidebilir mi: hassas degilse evet; hassassa riza + dayanak gerekir."""
    c = constraints or {}
    if not c.get("sensitive_flag"):
        return True
    return bool(c.get("consent_model")) and special_data_allowed()
