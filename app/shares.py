"""Islem ucreti, islemin kosuludur (149): hangi rollerin payi oldugu ve hangi sonucta kimden kesildigi islem kaydindaki `share`
alanindadir; burada yalniz okunur cumleye cevrilir. Islem, tur ya da aktor adi yoktur."""
from __future__ import annotations

from psycopg import AsyncConnection, errors

from app.cards.core_cards import tl
from app.db.pool import ShareNeeded

RESULTS = {"done": "İş tamamlanınca", "left": "Biri işi yarıda bırakırsa", "clear": "Kimsenin kusuru olmadan biterse", "split": "Sözler çelişirse"}


async def today(conn: AsyncConnection, share: dict) -> dict | None:
    """Islem kaydindaki kosul ve bugunku fiyati; kalem kapaliysa None."""
    from app.credit import prices

    rule = next((p["rule"] for p in await prices(conn) if p["key"] == share["price"]), None)
    return {**share, "rule": rule} if rule else None


def need(e: ShareNeeded) -> dict:
    """Ucreti onaylanmamis adimin cevabi: tutar, yetip yetmedigi ve kurali."""
    if not e.mine:
        return {"detail": "Bu işin işlem ücreti var. İşletme sahibi kendisi onaylamalı ya da Kredim sayfasındaki “Sormadan alınabilecekler” bölümünden izin vermeli."}
    return {"detail": f"Devam etmek için {tl(e.kurus / 100)} işlem ücretini onaylaman gerekiyor.",
            "share": {"kurus": e.kurus, "amount": tl(e.kurus / 100), "enough": (e.have or 0) >= e.kurus, "have": tl((e.have or 0) / 100)}}


def _who(pays, who: list[str], role: str) -> str:
    """Bu sonucta ne olur, bakan role gore."""
    if pays == "fault":
        return "yalnız bırakandan kesilir, ötekine geri döner"
    hit = who if pays == "all" else [] if pays == "none" else list(pays)
    if not hit:
        return "ayırdığın tutar geri döner"
    if set(hit) == set(who):
        return "her taraftan eşit kesilir" if len(who) > 2 else "iki taraftan eşit kesilir" if len(who) == 2 else "kesilir"
    return "senden kesilir" if role in hit else "senden kesilmez, geri döner"


def rules(s: dict, role: str) -> list[str]:
    """Sonuc basina bir cumle; ayni karsiligi olan sonuclar birlesir."""
    same: dict[str, list[str]] = {}
    for k, label in RESULTS.items():
        same.setdefault(_who(s["pays"][k], s["who"], role), []).append(label)
    return [" ya da ".join([ls[0], *(x[0].replace("İ", "i").lower() + x[1:] for x in ls[1:])]) + " " + what + "." for what, ls in same.items()]


def line(s: dict | None, role: str) -> str | None:
    """Is acilirken ve teklif verirken gorulen kosul; payi olmayan role ya da ucretsiz iste None."""
    from app.credit import rule_text

    if not s or role not in s["who"] or not (text := rule_text(s.get("rule"))):
        return None
    text = "i" + text[1:] if text.startswith("İ") else text
    return " ".join([f"İşlem ücreti: {text}. Anlaşınca, ilk mesajını yazarken kredinden ayrılır.", *rules(s, role)])


async def ready(conn: AsyncConnection, listing_id, action: str) -> bool:
    """Bu sayfada is, sahibine sorulmadan onaylanabilir mi (150); goc yuklenmediyse ucret de yoktur."""
    try:
        async with conn.transaction():
            return bool((await (await conn.execute("SELECT core.listing_share_ready(%s, %s) AS ok", (listing_id, action))).fetchone())["ok"])
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        return True
