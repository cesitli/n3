"""Kredi paketleri (075): politikadaki kayittan ekrana. Saf fonksiyonlar; veritabani ve oturum gerekmez.

Politikada "packages" yoksa (yonetici henuz duzenlemedi ya da 075 kurulu degil) tutarlar "packages_kurus"tan, maddeler
DEFAULT_NOTES'tan gelir."""
from __future__ import annotations

DEFAULT_NOTES = ("Ödeme onayıyla anında tanımlanır", "e-Arşiv / e-Fatura e-postanıza")


def items(rules: dict | None) -> list[dict]:
    """[{amount_kurus, open, notes}] yoneticinin sirasiyla."""
    r = rules or {}
    if r.get("packages"):
        return [{"amount_kurus": int(p["amount_kurus"]), "open": bool(p.get("open", True)), "notes": list(p.get("notes") or [])}
                for p in r["packages"]]
    return [{"amount_kurus": int(k), "open": True, "notes": list(DEFAULT_NOTES)} for k in r.get("packages_kurus") or []]


def auto_notes(rules: dict | None) -> list[str]:
    """Politikadan gelen kosullar: elle yazilmaz, her paketin altina eklenir (ilan edilen ile uygulanan ayni kalir)."""
    r = rules or {}
    days, valid = int(r.get("refund_window_days") or 0), r.get("lot_valid_days")
    return ([f"Kullanılmayan kısmı {days} gün içinde iade"] if days else []) + [f"{int(valid)} gün geçerli" if valid else "Süresiz geçerli"]
