"""Musteri defteri (CRM; plan adimi H; veritabani: 018_crm.sql).

Defter ayri bir kisi kaydi tutmaz: randevu, kiralama ve siparislerde musterinin isletmeye biraktigi ad ve
numaradan (contact) musteri basina kendiliginden olusur. Isletme yalniz not, etiket ve takip tarihi ekler.
Tutar yalniz isletmenin yazdigi fiyatlardan toplanir (model tahmin etmez). Isletme bir musteriyi defterden
cikarabilir (KVKK): notu silinir, yeni bir isi gelene kadar defterde gorunmez. Toplu mesaj yok.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.places.tr import fold

TZ = timezone(timedelta(hours=3))
TAG_SUGGESTIONS = ("Düzenli", "Önemli", "Toptan", "Kurumsal", "Aranacak", "Yeni")
FOLLOW_DAYS = (1, 7, 30, 90)
DONE = ("confirmed", "accepted", "fulfilled")
STATUS_TR = {"pending": "Onay bekliyor", "confirmed": "Onaylandı", "declined": "Reddedildi", "cancelled": "İptal",
             "accepted": "Onaylandı", "fulfilled": "Teslim edildi", "expired": "Süresi doldu"}

# Isletmenin musteri basina kayitlari (RLS: yalniz kendi isletmesi). Tutar yalniz isletmenin yazdigi fiyat.
_ACTS = """
  SELECT b.customer_id, b.created_at AS created, b.starts_at AS at, b.status, b.contact,
         CASE WHEN b.kind = 'rental' THEN 'rental' ELSE 'booking' END AS src,
         (SELECT string_agg(s ->> 'name', ' + ') FROM jsonb_array_elements(b.services) s) AS what,
         CASE WHEN NOT EXISTS (SELECT 1 FROM jsonb_array_elements(b.services) s WHERE s ->> 'price_try' IS NULL)
              THEN (SELECT sum((s ->> 'price_try')::int) FROM jsonb_array_elements(b.services) s) END AS amount
    FROM core.bookings b WHERE b.owner_id = %(me)s AND b.customer_id IS NOT NULL
  UNION ALL
  SELECT o.customer_id, o.created_at, o.created_at, o.status, o.contact, 'order',
         (SELECT string_agg((i ->> 'qty') || CASE WHEN i ->> 'unit' ~ '^[^0-9]' THEN ' ' || (i ->> 'unit') || ' '
                                           ELSE ' × ' || coalesce((i ->> 'unit') || ' ', '') END || (i ->> 'name'), ', ')
            FROM jsonb_array_elements(o.items) i),
         o.total_try
    FROM core.shop_orders o WHERE o.owner_id = %(me)s
"""


class NoteIn(BaseModel):
    """Isletmenin musteri karti: not, etiketler, takip (gun sonra ya da kaldir)."""
    note: Annotated[str | None, Field(max_length=500)] = None
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=24)]], Field(max_length=10)] = []
    follow_up_days: Annotated[int | None, Field(ge=0, le=365)] = None   # 0: bugun; None: takip yok
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("note")
    @classmethod
    def _note(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        out: dict[str, str] = {}
        for t in v:
            t = " ".join(t.split())
            _check_text(t)
            out.setdefault(fold(t), t)
        return list(out.values())

    def follow_up(self) -> date | None:
        return (datetime.now(TZ).date() + timedelta(days=self.follow_up_days)) if self.follow_up_days is not None else None


def _badges(r: dict) -> list[str]:
    """Hesaplanan isaretler (isletmenin etiketlerinden ayri): Yeni, Duzenli."""
    out = []
    if r["done"] >= 3:
        out.append("Düzenli")
    if r["first_at"] and r["first_at"] > datetime.now(timezone.utc) - timedelta(days=30) and r["total"] == 1:
        out.append("Yeni")
    return out


def _row(r: dict) -> dict:
    today = datetime.now(TZ).date()
    fu = r.get("follow_up")
    return {"id": str(r["customer_id"]), "name": r["name"] or "Müşteri", "phone": r["phone"],
            "total": r["total"], "done": r["done"], "spent_try": r["spent"],
            "last_at": r["last_at"].astimezone(TZ).isoformat() if r["last_at"] else None,
            "next_at": r["next_at"].astimezone(TZ).isoformat() if r["next_at"] else None,
            "note": r.get("note"), "tags": list(r.get("tags") or []), "badges": _badges(r),
            "follow_up": fu.isoformat() if fu else None, "due": bool(fu and fu <= today)}


async def _rows(conn: AsyncConnection, owner_id: UUID, customer_id: UUID | None = None, limit: int = 500) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(
                f"""WITH acts AS ({_ACTS})
                    SELECT a.customer_id,
                           (array_agg(a.contact ->> 'name' ORDER BY a.created DESC))[1] AS name,
                           (array_agg(a.contact ->> 'phone' ORDER BY a.created DESC))[1] AS phone,
                           count(*) AS total, count(*) FILTER (WHERE a.status IN ('confirmed','accepted','fulfilled')) AS done,
                           sum(a.amount) FILTER (WHERE a.status IN ('confirmed','accepted','fulfilled')) AS spent,
                           max(a.at) FILTER (WHERE a.at <= now()) AS last_at,
                           min(a.at) FILTER (WHERE a.at > now() AND a.status IN ('pending','confirmed','accepted')) AS next_at,
                           min(a.created) AS first_at,
                           n.note, n.tags, n.follow_up
                      FROM acts a
                      LEFT JOIN core.customer_notes n ON n.owner_id = %(me)s AND n.customer_id = a.customer_id
                     WHERE (%(cid)s::uuid IS NULL OR a.customer_id = %(cid)s)
                     GROUP BY a.customer_id, n.note, n.tags, n.follow_up, n.forgotten_at
                    HAVING n.forgotten_at IS NULL OR max(a.created) > n.forgotten_at
                     ORDER BY (n.follow_up IS NOT NULL AND n.follow_up <= current_date) DESC,
                              coalesce(min(a.at) FILTER (WHERE a.at > now()), max(a.at)) DESC
                     LIMIT %(lim)s""",
                {"me": owner_id, "cid": customer_id, "lim": limit})
            return await cur.fetchall()
    except errors.UndefinedTable:   # 018 kurulmamis
        return []


async def customers(conn: AsyncConnection, owner_id: UUID, q: str | None = None, *, due_only: bool = False,
                    limit: int = 100) -> list[dict]:
    out = [_row(r) for r in await _rows(conn, owner_id)]
    if q and (k := fold(q)):
        out = [c for c in out if k in fold(c["name"]) or k in fold(" ".join(c["tags"])) or
               (c["phone"] and k.replace(" ", "") in c["phone"])]
    if due_only:
        out = [c for c in out if c["due"]]
    return out[:limit]


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict:
    cs = await customers(conn, owner_id, limit=500)
    return {"count": len(cs), "due": sum(1 for c in cs if c["due"])}


async def customer(conn: AsyncConnection, owner_id: UUID, customer_id: UUID) -> dict:
    rows = await _rows(conn, owner_id, customer_id, 1)
    if not rows:
        raise FlowError("Bu müşteri defterinde yok.", 404)
    c = _row(rows[0])
    cur = await conn.execute(f"""SELECT src, at, status, what, amount FROM ({_ACTS}) a
                                  WHERE a.customer_id = %(cid)s ORDER BY a.at DESC LIMIT 30""",
                             {"me": owner_id, "cid": customer_id})
    c["history"] = [{"kind": h["src"], "at": h["at"].astimezone(TZ).isoformat(), "what": h["what"],
                     "status": STATUS_TR.get(h["status"], h["status"]), "amount_try": h["amount"]}
                    for h in await cur.fetchall()]
    c["tag_suggestions"] = list(TAG_SUGGESTIONS)
    c["follow_days"] = list(FOLLOW_DAYS)
    return c


async def _known(conn: AsyncConnection, owner_id: UUID, customer_id: UUID) -> None:
    cur = await conn.execute(
        """SELECT EXISTS (SELECT 1 FROM core.bookings WHERE owner_id = %(me)s AND customer_id = %(c)s)
               OR EXISTS (SELECT 1 FROM core.shop_orders WHERE owner_id = %(me)s AND customer_id = %(c)s) AS ok""",
        {"me": owner_id, "c": customer_id})
    if not (await cur.fetchone())["ok"]:
        raise FlowError("Bu müşteri defterinde yok.", 404)


async def save(conn: AsyncConnection, owner_id: UUID, customer_id: UUID, body: NoteIn) -> dict:
    await _known(conn, owner_id, customer_id)
    await conn.execute(
        """INSERT INTO core.customer_notes (owner_id, customer_id, note, tags, follow_up)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (owner_id, customer_id) DO UPDATE
             SET note = EXCLUDED.note, tags = EXCLUDED.tags, follow_up = EXCLUDED.follow_up,
                 forgotten_at = NULL, updated_at = now()""",
        (owner_id, customer_id, body.note, body.tags, body.follow_up()))
    return {"ok": True}


async def forget(conn: AsyncConnection, owner_id: UUID, customer_id: UUID) -> dict:
    """Defterden cikar (KVKK): not, etiket ve takip silinir; yeni bir isi gelene kadar defterde gorunmez.
    Randevu/siparis kayitlari isin kendisi icin kalir (isletmenin yasal saklama yukumu)."""
    await _known(conn, owner_id, customer_id)
    await conn.execute(
        """INSERT INTO core.customer_notes (owner_id, customer_id, forgotten_at) VALUES (%s, %s, now())
           ON CONFLICT (owner_id, customer_id) DO UPDATE
             SET note = NULL, tags = '{}', follow_up = NULL, forgotten_at = now(), updated_at = now()""",
        (owner_id, customer_id))
    return {"ok": True}


def match(cs: list[dict], name: str) -> dict | None:
    """Asistan: modelin yazdigi ad defterde tek bir musteriye uyuyorsa o (tam ad once, sonra tek parca uyum)."""
    k = fold(name)
    if not k:
        return None
    exact = [c for c in cs if fold(c["name"]) == k]
    if len(exact) == 1:
        return exact[0]
    part = [c for c in cs if k in fold(c["name"])]
    return part[0] if len(part) == 1 else None
