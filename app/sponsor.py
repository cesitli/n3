"""Sponsorlu yer (066; Anayasa 7.4 ucretli gorunurluk; fiyat kalemi `sponsored_slot_day`).

Isletme yayindaki kendi kaydi (ilan / isletme sayfasi) icin gun satin alir; her gun icin fiyat kuralindaki tutar
hizmet kredisinden harcanir. Tutari finans yoneticileri acar; kod ve model tutar bilmez, istemcinin gordugu gun
fiyati yalniz "hala ayni mi" denetimi icin geri gelir (N3K04).

Gosterim (app.agent.suggest): kullanicinin suren isine konu olarak uyan en cok PER_LIST sponsorlu kayit, oneri alaninin
basinda "Sponsorlu" etiketiyle ve nedeniyle. Organik oneriler ayni kalir (yalniz ayni kayit iki kez yazilmaz);
konu uymayan kayit parayla gosterilmez; sahibine kendi kaydi gosterilmez. Gosterim ve tiklama sayilir, kisiye
baglanmaz.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field

from app import credit, fees, limits
from app.agent.flow import FlowError
from app.cashbook import tl

PRICE_KEY = "sponsored_slot_day"
DAY_CHOICES = (1, 3, 7, 14, 30)
PER_LIST = 3               # bir iste gosterilen en cok sponsorlu kayit (ana ekranda 6'da 3, is ekraninda 10'da 3)
TOPIC_MIN = 0.5            # organik oneriyle ayni esik (match._TOPIC_MIN)
TZ = timezone(timedelta(hours=3))
STATE_LABELS = {"live": "Yayında", "soon": "Başlayacak", "ended": "Bitti"}
REASON = ("Bu işletme bu yer için ödeme yaptı; işine konu olarak uyduğu için gösteriliyor. "
          "Diğer öneriler yalnız işine benzerliğe göre sıralanır, ödeme sıralarını değiştirmez.")
RULES = ("Ücret gün başınadır; gösterim ya da tıklama sayısına bağlı değildir. Kayıt yalnız konusu kullanıcının "
         "işine uyduğunda, önerilerin başında “Sponsorlu” etiketiyle görünür; bir listede en çok üç sponsorlu kayıt olur, diğer önerilerin sırasını değiştirmez. "
         "Satın alınan ve paketten kullanılan günler iade edilmez; kayıt yayından kalkarsa gösterim durur.")


class BuyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    listing_id: UUID
    days: int = Field(ge=1, le=30)
    expected_day_kurus: int = Field(gt=0, le=10_000_000)
    expected_free: int = Field(default=0, ge=0, le=30)      # ekranda gosterilen, paket hakkindan gelecek gun (091)
    key: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


def _today() -> date:
    return datetime.now(TZ).date()


def _state(s: date, e: date) -> str:
    t = _today()
    return "soon" if s > t else ("ended" if e < t else "live")


def _date(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def _paid(r: dict) -> str:
    free = r.get("free_days") or 0
    paid = tl((r["days"] - free) * r["day_kurus"])
    if not free:
        return paid
    return f"{free} günü paketinden, {paid}" if r["days"] > free else "paket hakkından"


async def installed(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT to_regclass('core.sponsorships') IS NOT NULL AS ok")
    return bool((await cur.fetchone())["ok"])


def _view(kurus: int, version: int, label: str) -> dict:
    return {"day_kurus": kurus, "day": tl(kurus), "version": version, "label": label}


async def _prices(conn: AsyncConnection, ids: list) -> dict[str, dict]:
    """Kayit basina gun fiyati (kaydin turune gore, cekirdekten); fiyati olmayan kayit donmez."""
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT i.id, q.* FROM unnest(%s::uuid[]) i(id)
                                         CROSS JOIN LATERAL core.sponsor_quote(i.id) q""", (ids,))
            return {str(r["id"]): _view(r["amount_kurus"], r["version"], r["label"]) for r in await cur.fetchall()}
    except errors.UndefinedFunction:      # 070 kurulmamis: tek fiyat, ture bakilmaz
        try:
            q = await credit.quote(conn, PRICE_KEY)
        except FlowError:
            return {}
        return {str(i): _view(q["amount_kurus"], q["version"], q["label"]) for i in ids}


async def _free_days(conn: AsyncConnection, ids: list) -> dict[str, int]:
    """Kayit basina, paket hakkindan gelebilecek gun (092: hakkin fiyat siniri kaydin turune gore bakilir)."""
    cur = await conn.execute("SELECT to_regprocedure('core.sponsor_free_days(uuid)') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        n, _ = await fees.package_rights(conn, PRICE_KEY, {})
        return {str(i): n for i in ids}
    cur = await conn.execute("SELECT i.id, core.sponsor_free_days(i.id) AS n FROM unnest(%s::uuid[]) i(id)", (ids,))
    return {str(r["id"]): r["n"] for r in await cur.fetchall()}


async def overview(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Sahibin ekrani: gun fiyati (aciksa), yayindaki kayitlari, kredisi ve sponsorluklari (sayilariyla)."""
    if not await installed(conn):
        return {"open": False, "installed": False, "pages": [], "items": [], "days": list(DAY_CHOICES), "rules": RULES}
    cur = await conn.execute(
        """SELECT id, name FROM core.nodes
            WHERE owner_id = %s AND kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND NOT attributes ? 'unlisted' AND (attributes ->> 'expires_at')::timestamptz > now()
            ORDER BY source IS NOT DISTINCT FROM 'supply', created_at DESC LIMIT 20      -- katalog kendi sayfalarini listeden dusurmesin""", (owner_id,))
    rows = await cur.fetchall()
    shut = {r["id"] for r in rows if "sponsor" in await limits.of_node(conn, r["id"])}      # meslek kisiti (107)
    rows = [r for r in rows if r["id"] not in shut]
    cur = await conn.execute(
        """SELECT listing_id, max(ends_on) AS last FROM core.sponsorships
            WHERE owner_id = %s AND ends_on >= %s GROUP BY listing_id""", (owner_id, _today()))
    nxt = {str(r["listing_id"]): r["last"] + timedelta(days=1) for r in await cur.fetchall()}
    prices = await _prices(conn, [r["id"] for r in rows])
    free = await _free_days(conn, [r["id"] for r in rows])
    selling = any(p["key"] == PRICE_KEY for p in await credit.prices(conn))
    # yeni gunler suren sponsorlugun bitisinden baslar (core.sponsor_buy ile ayni kural)
    pages = [{"listing_id": str(r["id"]), "name": r["name"], "price": prices.get(str(r["id"])), "free_days": free.get(str(r["id"]), 0),
              "starts_on": _date(nxt.get(str(r["id"]), _today()))} for r in rows]
    cur = await conn.execute(
        """SELECT s.*, n.name FROM core.sponsorships s JOIN core.nodes n ON n.id = s.listing_id
            WHERE s.owner_id = %s ORDER BY s.ends_on DESC, s.created_at DESC LIMIT 50""", (owner_id,))
    items = []
    for r in await cur.fetchall():
        st = _state(r["starts_on"], r["ends_on"])
        items.append({"id": str(r["id"]), "listing_id": str(r["listing_id"]), "name": r["name"],
                      "starts_on": _date(r["starts_on"]), "ends_on": _date(r["ends_on"]), "days": r["days"],
                      "paid": _paid(r), "impressions": r["impressions"], "clicks": r["clicks"],
                      "state": st, "state_label": STATE_LABELS[st]})
    bal = await credit._one(conn, "SELECT core.credit_balance() AS b")
    avail = int((bal or {}).get("b", {}).get("available_kurus") or 0)
    return {"open": selling, "installed": True, "pages": pages, "items": items,
            "available_kurus": avail, "available": tl(avail), "days": list(DAY_CHOICES), "rules": RULES,
            **({"closed": limits.NO_SPONSOR} if shut and not pages else {})}


async def buy(conn: AsyncConnection, owner_id: UUID, body: BuyIn) -> dict:
    if not await installed(conn):
        raise FlowError("Sponsorlu yer henüz kurulmadı.", 503)
    if "sponsor" in await limits.of_node(conn, body.listing_id):
        raise FlowError(limits.NO_SPONSOR, 409)
    args = (body.listing_id, body.days, body.expected_day_kurus, body.key)
    try:
        if body.expected_free:
            r = await credit._one(conn, "SELECT core.sponsor_buy(%s::uuid, %s::int, %s::int, %s::text, %s::int) AS id",
                                  (*args, body.expected_free))
        else:
            r = await credit._one(conn, "SELECT core.sponsor_buy(%s::uuid, %s::int, %s::int, %s::text) AS id", args)
    except FlowError as e:
        if e.status == 400:
            raise FlowError("Yalnız yayındaki kendi kaydın için, en çok iki ay ilerisine kadar alınır.", 422) from e
        raise
    view = await overview(conn, owner_id)
    view["bought"] = str(r["id"])
    return view


async def for_job(conn: AsyncConnection, q: str, terms: list[str], side: str, limit: int = 3) -> list[dict]:
    """Bu ise konu olarak uyan, bugun suren sponsorluklar (bakanin kendisininki haric). Kurulu degilse bos."""
    if not q:
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.sponsored_for(%s::text, %s::text[], %s::text, %s::real, %s::int)",
                                     (q, terms, side, TOPIC_MIN, limit))
            return list(await cur.fetchall())
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return []


async def seen(conn: AsyncConnection, ids: list[str]) -> None:
    if not ids:
        return
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.sponsor_seen(%s::uuid[])", (ids,))
    except (errors.UndefinedFunction, errors.UndefinedTable):
        pass


async def click(conn: AsyncConnection, sponsorship_id: UUID) -> dict:
    """Tiklama sayilir (sahibininki haric); kaydin adresi doner."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.sponsor_click(%s::uuid) AS lid", (sponsorship_id,))
            r = await cur.fetchone()
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:
        raise FlowError("Kayıt bulunamadı.", 404) from e
    if not r or not r["lid"]:
        raise FlowError("Kayıt bulunamadı.", 404)
    return {"listing_id": str(r["lid"])}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel ve Araclar: yalniz yayinda kaydi olan hesapta (kaydi yoksa one cikaracak bir sey yok)."""
    cur = await conn.execute(
        """SELECT EXISTS (SELECT 1 FROM core.nodes      -- var mi yeter: on binlerce urunu saymak her acilista beklettirir
            WHERE owner_id = %s AND kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND NOT attributes ? 'unlisted' AND (attributes ->> 'expires_at')::timestamptz > now()) AS any""", (owner_id,))
    if not (await cur.fetchone())["any"] or not await installed(conn):
        return None
    cur = await conn.execute(
        """SELECT count(*) FILTER (WHERE %s BETWEEN starts_on AND ends_on) AS live,
                  count(*) FILTER (WHERE ends_on BETWEEN %s AND %s + 1) AS ending
             FROM core.sponsorships WHERE owner_id = %s""", (_today(), _today(), _today(), owner_id))
    r = await cur.fetchone()
    return {"live": r["live"], "ending": r["ending"]}
