"""Gelir-gider defteri (veritabani: 022_cashbook.sql; kural testi: db/tests/022_cashbook_test.sql).

Isletmenin kendi tuttugu kayittir; para hareketi degildir. Platform para tutmaz, aktarmaz, tahsil etmez
(Anayasa 7); hizmet kredisi defteriyle (core.credit_ledger) karismaz. Kayit yalniz eklenir; yanlis kayit ters
kayitla duzeltilir. Tutar kurus olarak tutulur.

Tutari model tahmin etmez: elle kayitta isletme yazar; "Deftere yaz" ile platformdaki bir isi kaydeder ve
tutari cekirdek o isin kendisinden okur. Hangi islerin aday oldugu veridir: her islem turu (siparis, randevu,
mal gelisi, is emri ...) kendi sonucunu core.cash_outcomes'a yazar (023); defter kodu tur bilmez. Kategoriler sabit tablo degildir: sayfanin kendi kullandiklari once, yanina kisa bir baslangic
onerisi. Vergi/KDV hesabi yapilmaz; mali musavire verilecek donem dokumu (CSV) uretilir.

Erisim: sayfanin sahibi; "cashbook.read" (gorur) / "cashbook.write" (yazar) izinli uye (016). Kural
veritabaninda tek yerdedir (core.cash_access); buradaki kod sahip ve uye icin aynidir.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.places.tr import fold

TZ = timezone(timedelta(hours=3))
KINDS = {"income": "Gelir", "expense": "Gider"}
METHODS = {"cash": "Nakit", "card": "Kart", "transfer": "Havale / EFT", "other": "Diğer"}
# Kaynak veridir (023 core.cash_outcomes): her islem turu kendi sonucunu yazar; burada tur listesi yok.


def source_label(source: str) -> str:
    return "Elle" if source == "manual" else "Platformdan"
# Baslangic onerisi (sabit kategori tablosu degil): sayfanin kendi kategorileri her zaman once gelir.
STARTER = {"income": ("Satış", "Hizmet", "Diğer gelir"),
           "expense": ("Mal alımı", "Kira", "Elektrik, su, doğalgaz", "Maaş", "Ulaşım", "Vergi, SGK", "Diğer gider")}
MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
MAX_KURUS = 1_000_000_000          # 10 milyon TL (veritabaniyla ayni sinir)
BACK_DAYS = 730                    # en cok iki yil geriye kayit

Kind = Literal["income", "expense"]
Method = Literal["cash", "card", "transfer", "other"]


def today() -> date:
    return datetime.now(TZ).date()


# ---------------------------------------------------------------------------
# Tutar: "1.250,50" / "1250.5" / 1250 -> kurus (tam sayi). Yuvarlama yok: ucuncu ondalik reddedilir.
# ---------------------------------------------------------------------------
# Kabul: 1.250,50 · 1250,50 · 1250.50 · 12.500 (binlik nokta). "1,250" gibi belirsiz yazim reddedilir (sorulur).
_AMOUNT = re.compile(r"^\d{1,3}(\.\d{3})+(,\d{1,2})?$|^\d+(,\d{1,2})?$|^\d+(\.\d{1,2})?$")


def to_kurus(v: str | float | Decimal) -> int:
    """Isletmenin yazdigi tutar -> kurus. Turkce yazim (binlik nokta, ondalik virgul) ve duz sayi kabul edilir."""
    if isinstance(v, bool):
        raise ValueError("tutar gecersiz")   # noqa: TRY004  (pydantic dogrulayicisi ValueError bekler)
    if isinstance(v, int):
        d = Decimal(v)
    elif isinstance(v, (float, Decimal)):
        d = Decimal(str(v))
    else:
        s = str(v).strip().replace(" ", "").replace("TL", "").replace("tl", "").replace("₺", "")
        if not _AMOUNT.match(s):
            raise ValueError("tutar gecersiz")
        if not re.fullmatch(r"\d+(\.\d{1,2})?", s):     # 1250.50 oldugu gibi; Turkce yazimda nokta binlik, virgul ondalik
            s = s.replace(".", "").replace(",", ".")
        try:
            d = Decimal(s)
        except InvalidOperation as e:
            raise ValueError("tutar gecersiz") from e
    k = d * 100
    if k != k.to_integral_value() or not 1 <= k <= MAX_KURUS:
        raise ValueError("tutar gecersiz")
    return int(k)


def tl(kurus: int | None, *, sign: bool = False) -> str:
    """Kurus -> "1.250,50 TL" (kurus yoksa "1.250 TL")."""
    if kurus is None:
        return ""
    neg = kurus < 0
    a = abs(int(kurus))
    lira, k = divmod(a, 100)
    s = f"{lira:,}".replace(",", ".") + (f",{k:02d}" if k else "")
    return ("−" if neg else ("+" if sign and kurus > 0 else "")) + s + " TL"


def month_range(month: str | None) -> tuple[date, date]:
    """ "2026-12" -> (1 Aralik, 31 Aralik). Bos: bu ay."""
    if month:
        m = re.fullmatch(r"(\d{4})-(\d{2})", month)
        if not m or not 1 <= int(m.group(2)) <= 12 or not 2000 <= int(m.group(1)) <= 2100:
            raise FlowError("Ay geçersiz (YYYY-AA).", 422)
        first = date(int(m.group(1)), int(m.group(2)), 1)
    else:
        first = today().replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return first, nxt - timedelta(days=1)


def month_label(first: date) -> str:
    return f"{MONTHS[first.month - 1]} {first.year}"


def _shift(first: date, n: int) -> str:
    y, m = divmod(first.month - 1 + n, 12)
    return f"{first.year + y:04d}-{m + 1:02d}"


def _clean(v: str | None) -> str | None:
    v = " ".join((v or "").split()) or None
    if v:
        _check_text(v)
    return v


class EntryIn(BaseModel):
    """Elle kayit karti: gelir mi gider mi, tutar (isletmenin yazdigi), kategori, tarih; istege bagli not ve odeme sekli."""
    listing_id: UUID | None = None
    kind: Kind
    amount: str | int | float
    category: Annotated[str, Field(min_length=1, max_length=40)]
    occurred_on: date | None = None           # bos: bugun
    note: Annotated[str | None, Field(max_length=200)] = None
    method: Method | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("amount")
    @classmethod
    def _amount(cls, v):
        to_kurus(v)
        return v

    @field_validator("category", "note")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return _clean(v)

    @field_validator("occurred_on")
    @classmethod
    def _day(cls, v: date | None) -> date | None:
        if v is not None and not (today() - timedelta(days=BACK_DAYS) <= v <= today() + timedelta(days=1)):
            raise ValueError("tarih en cok iki yil geri, ileri tarih olmaz")
        return v

    def kurus(self) -> int:
        return to_kurus(self.amount)


class RecordIn(BaseModel):
    """"Deftere yaz": platformdaki bir isi kaydeder. Tutar gonderilmez; cekirdek isin kendisinden okur."""
    listing_id: UUID | None = None
    source: Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,29}$")]
    ref_id: UUID
    method: Method | None = None
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Veritabani
# ---------------------------------------------------------------------------
def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.NoDataFound):
        if "kaydedilecek" in msg:
            return FlowError("Bu iş deftere yazılmış ya da artık yazılamıyor.", 409)
        return FlowError("Sayfa bulunamadı." if "sayfa" in msg else "Kayıt bulunamadı.", 404)
    if isinstance(e, errors.InsufficientPrivilege):
        return FlowError("Bu işlem için iznin yok.", 403)
    if isinstance(e, errors.InvalidParameterValue):
        return FlowError("Tarih geçersiz: en çok iki yıl geri, ileri tarih olmaz." if "tarih" in msg else "Tutar geçersiz.", 422)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        return FlowError("Bu kayıt zaten düzeltildi.", 409)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bugünkü kayıt sınırına ulaştın.", 429)
    if isinstance(e, errors.CheckViolation):
        return FlowError("Bilgiler kabul edilmedi.", 422)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:   # 022 kurulmamis
        raise FlowError("Gelir-gider defteri henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


async def pages(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Sahibin isletme sayfalari (yayindan kalkmis olsa da defteri durur)."""
    cur = await conn.execute(
        """SELECT id, name, status FROM core.nodes
            WHERE owner_id = %s AND kind = 'listing'
              AND (attributes ? 'capabilities' OR jsonb_typeof(attributes -> 'booking') = 'object')
            ORDER BY status = 'active' DESC, created_at DESC LIMIT 5""", (owner_id,))
    return list(await cur.fetchall())


async def listing_for(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None) -> dict:
    ps = await pages(conn, owner_id)
    if listing_id is not None:
        p = next((p for p in ps if p["id"] == listing_id), None)
        if p is None:
            raise FlowError("Sayfa bulunamadı.", 404)
        return p
    if not ps:
        raise FlowError("Defter işletme sayfana bağlıdır; önce sayfanı kur.", 409)
    return ps[0]


def _entry(r: dict) -> dict:
    return {"id": str(r["id"]), "kind": r["kind"], "kind_label": KINDS[r["kind"]], "amount_kurus": int(r["amount_kurus"]),
            "amount": tl(int(r["amount_kurus"])), "category": r["category"], "note": r["note"],
            "on": r["occurred_on"].isoformat(), "method": r["method"],
            "method_label": METHODS.get(r["method"] or "", None), "source": r["source"],
            "source_label": source_label(r["source"]), "correction": r["reverses"] is not None,
            "reversed": bool(r["reversed"]), "by_owner": bool(r["by_owner"])}


def categories(used: dict[str, list[str]]) -> dict[str, list[str]]:
    """Kart secenekleri: sayfanin kullandiklari (cok kullanilan once), sonra baslangic onerileri; tekrarsiz."""
    out = {}
    for k, starter in STARTER.items():
        seen, lst = set(), []
        for c in [*used.get(k, []), *starter]:
            f = fold(c)
            if f not in seen:
                seen.add(f)
                lst.append(c)
        out[k] = lst[:12]
    return out


def totals(rows: list[dict]) -> dict:
    """core.cash_totals satirlari -> gelir, gider, net ve kategori dagilimi."""
    inc = sum(int(r["total_kurus"]) for r in rows if r["kind"] == "income")
    exp = sum(int(r["total_kurus"]) for r in rows if r["kind"] == "expense")
    by = {k: [{"category": r["category"], "total_kurus": int(r["total_kurus"]), "total": tl(int(r["total_kurus"])),
               "entries": int(r["entries"])} for r in rows if r["kind"] == k] for k in KINDS}
    return {"income_kurus": inc, "expense_kurus": exp, "net_kurus": inc - exp,
            "income": tl(inc), "expense": tl(exp), "net": tl(inc - exp, sign=True), "by_category": by}


async def book(conn: AsyncConnection, listing_id: UUID, month: str | None, *, can_write: bool) -> dict:
    """Bir sayfanin aylik defteri: toplamlar, kategoriler, kayitlar; yazabilene deftere yazilabilecek isler."""
    first, last = month_range(month)
    rows = await _call(conn, "SELECT * FROM core.cash_totals(%s, %s, %s)", (listing_id, first, last))
    entries = await _call(conn, "SELECT * FROM core.cash_entries(%s, %s, %s, %s)", (listing_id, first, last, 300))
    used = {}
    for k in KINDS:
        used[k] = [r["category"] for r in await _call(conn, "SELECT * FROM core.cash_categories(%s, %s)", (listing_id, k))]
    out = {"month": f"{first.year:04d}-{first.month:02d}", "month_label": month_label(first),
           "prev": _shift(first, -1), "next": _shift(first, 1) if first < today().replace(day=1) else None,
           "today": today().isoformat(), "totals": totals(rows), "entries": [_entry(r) for r in entries],
           "categories": categories(used), "kinds": [{"id": k, "label": v} for k, v in KINDS.items()],
           "methods": [{"id": k, "label": v} for k, v in METHODS.items()], "can_write": can_write, "pending": []}
    if can_write:
        cs = await _call(conn, "SELECT * FROM core.cash_candidates(%s)", (listing_id,))
        out["pending"] = [{"source": c["source"], "source_label": c["category"], "ref_id": str(c["ref_id"]),
                           "kind": c["kind"], "kind_label": KINDS[c["kind"]], "amount": tl(int(c["amount_kurus"])),
                           "amount_kurus": int(c["amount_kurus"]), "category": c["category"], "note": c["note"],
                           "on": c["occurred_on"].isoformat()} for c in cs]
    return out


# ---------------------------------------------------------------------------
# Sahip
# ---------------------------------------------------------------------------
async def overview(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None = None, month: str | None = None) -> dict:
    ps = await pages(conn, owner_id)
    if not ps and listing_id is None:
        return {"pages": [], "book": None}
    p = await listing_for(conn, owner_id, listing_id)
    return {"pages": [{"listing_id": str(x["id"]), "name": x["name"], "live": x["status"] == "active"} for x in ps],
            "listing_id": str(p["id"]), "name": p["name"], "book": await book(conn, p["id"], month, can_write=True)}


async def add(conn: AsyncConnection, listing_id: UUID, body: EntryIn) -> dict:
    """Elle kayit (sahip ya da cashbook.write uye; izin veritabaninda denetlenir)."""
    rows = await _call(conn, "SELECT core.cash_add(%s, %s, %s, %s, %s, %s, %s) AS id",
                       (listing_id, body.kind, body.kurus(), body.category, body.occurred_on or today(),
                        body.note, body.method))
    return {"ok": True, "id": str(rows[0]["id"]), "label": f"{KINDS[body.kind]} · {body.category} · {tl(body.kurus())}"}


async def record(conn: AsyncConnection, listing_id: UUID, body: RecordIn) -> dict:
    rows = await _call(conn, "SELECT core.cash_record(%s, %s, %s, %s) AS id",
                       (listing_id, body.source, body.ref_id, body.method))
    return {"ok": True, "id": str(rows[0]["id"])}


async def reverse(conn: AsyncConnection, entry_id: UUID) -> dict:
    rows = await _call(conn, "SELECT core.cash_reverse(%s) AS id", (entry_id,))
    return {"ok": True, "id": str(rows[0]["id"])}


def _cell(v: str | None) -> str:
    """CSV hucresi: tablo programinda formul olarak calismasin (=, +, -, @ ile baslayan metin)."""
    v = v or ""
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def _num(kurus: int) -> str:
    """CSV'de tutar: Turkce tablo programi icin ondalik virgul, binlik ayraç yok."""
    neg = kurus < 0
    lira, k = divmod(abs(kurus), 100)
    return ("-" if neg else "") + f"{lira},{k:02d}"


async def export_csv(conn: AsyncConnection, listing_id: UUID, month: str | None) -> tuple[str, str]:
    """Donem dokumu (mali musavir icin): tarih, tur, kategori, tutar, odeme, kaynak, not. Ters kayitlar eksi tutarla."""
    first, last = month_range(month)
    rows = await _call(conn, "SELECT * FROM core.cash_entries(%s, %s, %s, %s)", (listing_id, first, last, 2000))
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(["Tarih", "Tür", "Kategori", "Tutar (TL)", "Ödeme", "Kaynak", "Not", "Düzeltme"])
    for r in sorted(rows, key=lambda r: (r["occurred_on"], r["created_at"])):
        w.writerow([r["occurred_on"].strftime("%d.%m.%Y"), KINDS[r["kind"]], _cell(r["category"]),
                    _num(int(r["amount_kurus"]) * (1 if r["kind"] == "income" else -1)),
                    METHODS.get(r["method"] or "", ""), source_label(r["source"]), _cell(r["note"]),
                    "Ters kayıt" if r["reverses"] else ""])
    return "\ufeff" + buf.getvalue(), f"gelir-gider-{first.year:04d}-{first.month:02d}.csv"


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel icin: bu ayin geliri, gideri, neti ve deftere yazilmayi bekleyen is sayisi. Defter bossa None."""
    ps = await pages(conn, owner_id)
    if not ps:
        return None
    first, last = month_range(None)
    try:
        rows = await _call(conn, "SELECT * FROM core.cash_totals(%s, %s, %s)", (ps[0]["id"], first, last))
        pending = await _call(conn, "SELECT count(*) AS n FROM core.cash_candidates(%s)", (ps[0]["id"],))
    except FlowError:
        return None
    t = totals(rows)
    n = int(pending[0]["n"]) if pending else 0
    if not rows and not n:
        return None
    return {"month_label": month_label(first), "income": t["income"], "expense": t["expense"], "net": t["net"],
            "net_kurus": t["net_kurus"], "pending": n}


# ---------------------------------------------------------------------------
# Uye (muhasebeci, yonetici)
# ---------------------------------------------------------------------------
async def member_book(conn: AsyncConnection, member: dict, month: str | None = None) -> dict | None:
    """Uyenin defter bolumu. member: workspace._member_row ciktisi (+ listing_id). Izni yoksa None."""
    perms = set(member.get("perms") or [])
    if not perms & {"cashbook.read", "cashbook.write"} or not member.get("listing_id"):
        return None
    try:
        return await book(conn, UUID(member["listing_id"]), month, can_write="cashbook.write" in perms)
    except FlowError as e:
        if e.status in (403, 503):
            return None
        raise


# ---------------------------------------------------------------------------
# Asistan icin
# ---------------------------------------------------------------------------
def match_category(options: list[str], name: str) -> str | None:
    """ "kira" -> "Kira"; bilinmeyen ama gecerli ad oldugu gibi (yeni kategori). Bos: None."""
    want = " ".join((name or "").split())[:40]
    if not want:
        return None
    f = fold(want)
    exact = next((c for c in options if fold(c) == f), None)
    if exact:
        return exact
    near = [c for c in options if f in fold(c)]
    return near[0] if len(near) == 1 else want[:1].upper() + want[1:]
