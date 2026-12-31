"""Kredi paketleri (075, hediye kredi 077, icerik ve satis kosullari 091): politikadaki kayittan ekrana. Saf
fonksiyonlar; veritabani ve oturum gerekmez.

Politikada "packages" yoksa (yonetici henuz duzenlemedi ya da 075 kurulu degil) tutarlar "packages_kurus"tan, maddeler
DEFAULT_NOTES'tan gelir."""
from __future__ import annotations

from datetime import date

from app.cashbook import tl

DEFAULT_NOTES = ("Ödeme onayıyla anında tanımlanır", "e-Arşiv / e-Fatura e-postanıza")
# Istege bagli alanlar (core.credit_package_extra_valid ile ayni); yazilmamissa oge icinde hic gelmez.
# "left" yalniz teklifte: "stock" yazili pakette kalan adet (core.credit_offer).
EXTRAS = ("name", "intro", "badge", "highlight", "hidden", "from", "until", "for", "first", "limit", "stock", "left",
          "rights", "rights_days")
FOR_LABELS = {"person": "Yalnız bireysel hesaplar için", "org": "Yalnız işletme ve kurum hesapları için",
              "licensed": "Yalnız meslek belgesi onaylı hesaplar için"}


def items(rules: dict | None) -> list[dict]:
    """[{amount_kurus, bonus_kurus, open, notes, ...EXTRAS}] yoneticinin sirasiyla. bonus_kurus: odenen tutara ek hediye kredi."""
    r = rules or {}
    if r.get("packages"):
        return [{"amount_kurus": int(p["amount_kurus"]), "bonus_kurus": int(p.get("bonus_kurus") or 0), "open": bool(p.get("open", True)),
                 "notes": list(p.get("notes") or []), **{k: p[k] for k in EXTRAS if p.get(k) is not None}}
                for p in r["packages"]]
    return [{"amount_kurus": int(k), "bonus_kurus": 0, "open": True, "notes": list(DEFAULT_NOTES)} for k in r.get("packages_kurus") or []]


def auto_notes(rules: dict | None) -> list[str]:
    """Politikadan gelen kosullar: elle yazilmaz, her paketin altina eklenir (ilan edilen ile uygulanan ayni kalir)."""
    r = rules or {}
    days, valid = int(r.get("refund_window_days") or 0), r.get("lot_valid_days")
    return ([f"Kullanılmayan kısmı {days} gün içinde iade"] if days else []) + [f"Kredi {int(valid)} gün geçerli" if valid else "Kredi süresiz geçerli"]


def _day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def rights(p: dict, units: dict | None) -> list[str]:
    """Paketin haklari: ["5 ilan yayını (ücreti 25 TL'ye kadar olanlar)", "7 gün sponsorlu yer"]. units: core.fee_right_units()."""
    return [f"{int(r['count'])} {(units or {}).get(r['price_key'], r['price_key'])}{limit_text(r.get('max_kurus'))}" for r in p.get("rights") or []]


def limit_text(max_kurus: int | None) -> str:
    """Hakkin fiyat siniri (092)."""
    return f" (ücreti {tl(max_kurus)}'ye kadar olanlar)" if max_kurus else ""


def rights_note(p: dict) -> str | None:
    """Haklarin kosulu: gecerlilik ve iade."""
    if not p.get("rights"):
        return None
    valid = f"Haklar {int(p['rights_days'])} gün geçerli" if p.get("rights_days") else "Haklar süresiz geçerli"
    return valid + "; paraya çevrilmez, iadede kullanılanın bedeli düşülür"


def terms(p: dict) -> list[str]:
    """Satis kosullari, musterinin okuyacagi bicimde (core.credit_package_block ayni kosullari denetler)."""
    out = [FOR_LABELS[k] for k in p.get("for") or [] if k in FOR_LABELS]
    if p.get("first"):
        out.append("Yalnız ilk kredi yüklemesinde")
    if p.get("limit"):
        out.append(f"Hesap başına en çok {int(p['limit'])} kez")
    if p.get("until"):
        out.append(f"Son gün {_day(p['until'])}")
    if p.get("left"):
        out.append(f"{int(p['left'])} adet kaldı")
    return out


def sold_out(p: dict) -> bool:
    return p.get("left") == 0
