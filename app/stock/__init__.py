"""ERP-lite: stok hareketleri, az kalan uyarisi ve tedarikciler (plan adimi I-2; veritabani: 020_stock.sql).

Stogun kendisi sayfanin siparis ayarindadir (attributes.order.items[].stock; musteri o sayiya gore siparis
birakir). Her degisiklik bir harekettir ve yalniz eklenir: siparis onayi/iptali (tetikleyici), mal gelisi, fire,
sayim, formdan elle degisiklik. Isletme kalem basina "az kaldi" siniri ve tedarikci secer. Platform tedarikciye
mesaj gondermez: isletme hazir metni kendi cihazindan WhatsApp ile yollar. Maliyet yalniz isletmenin yazdigi.
"""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.places.tr import fold

KINDS = {"order": "Sipariş", "order_cancel": "Sipariş iptali", "restock": "Mal geldi", "waste": "Fire",
         "count": "Sayım", "edit": "Sayfadan değişti", "transfer_out": "Transfer gönderildi",
         "transfer_in": "Transfer teslim alındı", "transfer_back": "Transfer geri alındı"}
# Transfer bir istir: yoldayken acik, iki sonuctan biriyle kapanir (060)
TRANSFER_STATES = {"sent": "Yolda · teslim bekleniyor", "received": "Teslim alındı", "cancelled": "Geri alındı"}
MOVE_KINDS = ("restock", "waste", "count")


class MoveIn(BaseModel):
    """Sahibin stok hareketi karti: kalem, ne oldu (geldi / fire / sayim), adet; gelis icin tedarikci ve birim maliyet."""
    listing_id: UUID | None = None
    item: Annotated[str, Field(min_length=1, max_length=120)]
    kind: Literal["restock", "waste", "count"]
    qty: Annotated[int, Field(ge=0, le=100_000)]
    supplier_id: UUID | None = None
    unit_cost_try: Annotated[int | None, Field(ge=0, le=10_000_000)] = None
    model_config = ConfigDict(extra="forbid")


class ItemIn(BaseModel):
    """Kalem ayari: az kalan siniri (None: uyari yok) ve tedarikcisi."""
    listing_id: UUID | None = None
    item: Annotated[str, Field(min_length=1, max_length=120)]
    min_stock: Annotated[int | None, Field(ge=0, le=100_000)] = None
    supplier_id: UUID | None = None
    model_config = ConfigDict(extra="forbid")


class TransferLine(BaseModel):
    item: Annotated[str, Field(min_length=1, max_length=120)]
    qty: Annotated[int, Field(ge=1, le=100_000)]
    model_config = ConfigDict(extra="forbid")


class TransferIn(BaseModel):
    """Yerler arasi transfer: kaynak ve hedef yer (sayfa: merkez, sube; depo), kalemler ve adetleri."""
    from_place: UUID
    from_depot: bool = False
    to_place: UUID
    to_depot: bool = False
    items: Annotated[list[TransferLine], Field(min_length=1, max_length=30)]
    note: Annotated[str | None, Field(max_length=200)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("note")
    @classmethod
    def _note(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v


class DepotIn(BaseModel):
    """Depo: musteriye gorunmeyen stok yeri (ana depo, arka oda, arac)."""
    name: Annotated[str, Field(min_length=1, max_length=60)]
    note: Annotated[str | None, Field(max_length=200)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name", "note")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v


class DepotMoveIn(BaseModel):
    """Depoda hareket: mal geldi, fire, sayim. Depoda kalem serbesttir (sayim ya da gelis yeni kalem acar)."""
    item: Annotated[str, Field(min_length=1, max_length=120)]
    kind: Literal["restock", "waste", "count"]
    qty: Annotated[int, Field(ge=0, le=100_000)]
    supplier_id: UUID | None = None
    unit_cost_try: Annotated[int | None, Field(ge=0, le=10_000_000)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("item")
    @classmethod
    def _item(cls, v: str) -> str:
        v = " ".join(v.split())
        _check_text(v)
        return v


class DepotItemIn(BaseModel):
    item: Annotated[str, Field(min_length=1, max_length=120)]
    min_stock: Annotated[int | None, Field(ge=0, le=100_000)] = None
    supplier_id: UUID | None = None
    model_config = ConfigDict(extra="forbid")


class SupplierIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=60)]
    phone: Annotated[str | None, Field(max_length=20)] = None
    note: Annotated[str | None, Field(max_length=300)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name", "note")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if not v:
            return None
        from app.tools.dilim1 import normalize_tr_mobile

        return normalize_tr_mobile(v)


def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    item = msg.split(": ", 1)[1] if ": " in msg else None
    if isinstance(e, errors.NoDataFound) and msg.startswith("kalem hedefte yok"):
        return FlowError(f"“{item}” gideceği yerin sayfasında yok. Önce o sayfaya ekle.", 409)
    if isinstance(e, errors.NoDataFound) and msg.startswith("transfer"):
        return FlowError("Transfer bulunamadı.", 404)
    if isinstance(e, errors.NoDataFound) and msg.startswith(("yer", "depo")):
        return FlowError("Stok yeri bulunamadı.", 404)
    if isinstance(e, errors.UniqueViolation):
        return FlowError("Bu adla bir depon zaten var.", 409)
    if isinstance(e, errors.ObjectNotInPrerequisiteState) and msg.startswith("transfer"):
        return FlowError("Bu transfer zaten kapandı.", 409)
    if isinstance(e, errors.ExclusionViolation) and item:
        return FlowError(f"“{item}” için stok yetersiz.", 409)
    if isinstance(e, errors.NoDataFound):
        return FlowError({"kalem": "Bu kalem sayfanda yok.", "tedarikci": "Tedarikçi bulunamadı."}.get(msg.split(" ")[0], "Bulunamadı."), 404)
    if isinstance(e, errors.ExclusionViolation):
        return FlowError("Stok eksiye düşemez.", 409)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        return FlowError("Bu kalemin stoğu tutulmuyor (sınırsız). Önce sayım gir.", 409)
    if isinstance(e, errors.InvalidParameterValue):
        return FlowError("Adet geçersiz.", 422)
    if isinstance(e, errors.ForeignKeyViolation):
        return FlowError("Tedarikçi bulunamadı.", 404)
    raise e


async def _call(conn: AsyncConnection, sql: str, args: tuple) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:   # 020 kurulmamis
        raise FlowError("Stok defteri henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


async def _pages(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    cur = await conn.execute(
        """SELECT id, name, attributes -> 'order' AS cfg FROM core.nodes
            WHERE owner_id = %s AND kind = 'listing' AND status = 'active'
              AND source IS DISTINCT FROM 'supply'      -- tedarikci katalogunun stogu dosyadan gelir (13.19)
              AND jsonb_typeof(attributes -> 'order') = 'object'
              AND (attributes ->> 'expires_at')::timestamptz > now()
            ORDER BY created_at DESC LIMIT 5""", (owner_id,))
    return list(await cur.fetchall())


async def _listing_for(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None) -> dict:
    pages = await _pages(conn, owner_id)
    if listing_id is not None:
        p = next((p for p in pages if p["id"] == listing_id), None)
        if p is None:
            raise FlowError("Sayfa bulunamadı.", 404)
        return p
    if not pages:
        raise FlowError("Stok için önce sipariş alan bir sayfa yayınla.", 409)
    return pages[0]


def low(stock: int | None, available: int | None, min_stock: int | None) -> bool:
    """Az kaldi: stok tutuluyor, sinir konmus ve alinabilecek adet sinirda ya da altinda."""
    if stock is None or min_stock is None:
        return False
    return (available if available is not None else stock) <= min_stock


def supplier_text(business: str, items: list[dict]) -> str:
    """Tedarikciye hazir mesaj (isletme kendi gonderir; platform gondermez). Adet isletmenin yazacagi yer."""
    lines = [f"- {i['name']}: ... adet (elimde {i['available'] if i.get('available') is not None else i['stock']} kaldı)" for i in items]
    return "\n".join([f"Merhaba, {business} için sipariş vermek istiyorum:", *lines, "Teşekkürler."])


async def suppliers(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT id, name, phone_e164, note FROM core.suppliers WHERE owner_id = %s
                                          AND NOT archived ORDER BY name LIMIT 100""", (owner_id,))
            return [{"id": str(r["id"]), "name": r["name"], "phone": r["phone_e164"], "note": r["note"]}
                    for r in await cur.fetchall()]
    except errors.UndefinedTable:
        return []


async def overview(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Sahibin stok ekrani: sayfa basina kalemler (stok, alinabilir, sinir, tedarikci, az kaldi), son hareketler."""
    sups = await suppliers(conn, owner_id)
    by_id = {s["id"]: s for s in sups}
    out = {"pages": [], "suppliers": sups, "kinds": [{"id": k, "label": KINDS[k]} for k in MOVE_KINDS], "low": 0}
    for p in await _pages(conn, owner_id):
        cur = await conn.execute("SELECT * FROM core.order_available(%s)", (p["id"],))
        avail = {r["name"]: r["available"] for r in await cur.fetchall()}
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT item, min_stock, supplier_id FROM core.stock_items WHERE listing_id = %s",
                                         (p["id"],))
                sets = {r["item"]: r for r in await cur.fetchall()}
                cur = await conn.execute(
                    """SELECT m.*, s.name AS supplier FROM core.stock_moves m
                         LEFT JOIN core.suppliers s ON s.id = m.supplier_id
                        WHERE m.listing_id = %s ORDER BY m.created_at DESC LIMIT 30""", (p["id"],))
                moves = list(await cur.fetchall())
        except errors.UndefinedTable:
            sets, moves = {}, []
        items = []
        for it in (p["cfg"] or {}).get("items", []):
            st = it.get("stock") if isinstance(it.get("stock"), int) else None
            s = sets.get(it["name"]) or {}
            sid = str(s["supplier_id"]) if s.get("supplier_id") else None
            row = {"name": it["name"], "stock": st, "available": avail.get(it["name"]) if st is not None else None,
                   "min_stock": s.get("min_stock"), "supplier_id": sid,
                   "supplier": by_id.get(sid, {}).get("name") if sid else None}
            row["low"] = low(st, row["available"], row["min_stock"])
            items.append(row)
        out["low"] += sum(1 for i in items if i["low"])
        out["pages"].append({"listing_id": str(p["id"]), "name": p["name"], "items": items,
                             "low": sum(1 for i in items if i["low"]),
                             "moves": [{"item": m["item"], "kind": m["kind"], "kind_label": KINDS.get(m["kind"], m["kind"]),
                                        "delta": m["delta"], "stock_after": m["stock_after"], "at": m["created_at"].isoformat(),
                                        "supplier": m["supplier"], "unit_cost_try": m["unit_cost_try"]} for m in moves]})
    # Depolar (060): musteriye gorunmeyen stok yerleri
    out["depots"] = await depots(conn, owner_id, by_id)
    out["low"] += sum(d["low"] for d in out["depots"])
    # Yerler arasi transfer (060); yoldaki mal hedefte "yolda" diye gorunur
    names = {p["listing_id"]: p["name"] for p in out["pages"]} | {d["id"]: d["name"] for d in out["depots"]}
    out["transfers"] = await transfers(conn, owner_id, names)
    out["in_transit"] = sum(1 for t in out["transfers"] if t["state"] == "sent")
    coming: dict[tuple[str, str], int] = {}
    for t in out["transfers"]:
        if t["state"] == "sent":
            for x in t["items"]:
                coming[(t["to_place"], x["item"])] = coming.get((t["to_place"], x["item"]), 0) + int(x["qty"])
    for p in out["pages"]:
        for i in p["items"]:
            i["incoming"] = coming.get((p["listing_id"], i["name"]), 0)
    for d in out["depots"]:
        for i in d["items"]:
            i["incoming"] = coming.get((d["id"], i["name"]), 0)
    return out


async def depots(conn: AsyncConnection, owner_id: UUID, sups: dict[str, dict] | None = None) -> list[dict]:
    """Sahibin depolari: kalemler (stok, sinir, tedarikci, az kaldi) ve son hareketler."""
    sups = sups or {}
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT id, name, note FROM core.stock_depots WHERE owner_id = %s AND NOT archived
                                         ORDER BY created_at LIMIT 20""", (owner_id,))
            rows = list(await cur.fetchall())
            out = []
            for d in rows:
                cur = await conn.execute("""SELECT item, stock, min_stock, supplier_id FROM core.depot_stock
                                             WHERE depot_id = %s ORDER BY item LIMIT 300""", (d["id"],))
                items = []
                for r in await cur.fetchall():
                    sid = str(r["supplier_id"]) if r["supplier_id"] else None
                    items.append({"name": r["item"], "stock": r["stock"], "available": r["stock"],
                                  "min_stock": r["min_stock"], "supplier_id": sid,
                                  "supplier": sups.get(sid, {}).get("name") if sid else None,
                                  "low": low(r["stock"], None, r["min_stock"])})
                cur = await conn.execute(
                    """SELECT m.*, s.name AS supplier FROM core.stock_moves m
                         LEFT JOIN core.suppliers s ON s.id = m.supplier_id
                        WHERE m.depot_id = %s ORDER BY m.created_at DESC LIMIT 30""", (d["id"],))
                moves = [{"item": m["item"], "kind": m["kind"], "kind_label": KINDS.get(m["kind"], m["kind"]),
                          "delta": m["delta"], "stock_after": m["stock_after"], "at": m["created_at"].isoformat(),
                          "supplier": m["supplier"], "unit_cost_try": m["unit_cost_try"]}
                         for m in await cur.fetchall()]
                out.append({"id": str(d["id"]), "name": d["name"], "note": d["note"], "items": items, "moves": moves,
                            "low": sum(1 for i in items if i["low"])})
            return out
    except errors.UndefinedTable:   # 060 kurulmamis
        return []


async def add_depot(conn: AsyncConnection, owner_id: UUID, body: DepotIn) -> dict:
    if len(await depots(conn, owner_id)) >= 20:
        raise FlowError("En çok 20 depo.", 429)
    pages = await _pages(conn, owner_id)   # depoya gelen malin gideri bu sayfanin defterine yazilir (023)
    rows = await _call(conn, """INSERT INTO core.stock_depots (owner_id, name, note, book_listing)
                                VALUES (%s, %s, %s, %s) RETURNING id""",
                       (owner_id, body.name, body.note, pages[-1]["id"] if pages else None))
    return {"ok": True, "id": str(rows[0]["id"])}


async def archive_depot(conn: AsyncConnection, owner_id: UUID, depot_id: UUID) -> dict:
    """Depo kapatilir (hareketleri kalir). Icinde mal ya da yolda transfer varsa kapanmaz."""
    rows = await _call(conn, """SELECT (SELECT coalesce(sum(stock), 0) FROM core.depot_stock WHERE depot_id = d.id) AS left,
                                       (SELECT count(*) FROM core.stock_transfers t WHERE t.owner_id = d.owner_id
                                           AND t.state = 'sent' AND d.id IN (t.from_place, t.to_place)) AS moving
                                  FROM core.stock_depots d WHERE d.id = %s AND d.owner_id = %s AND NOT d.archived""",
                       (depot_id, owner_id))
    if not rows:
        raise FlowError("Depo bulunamadı.", 404)
    if rows[0]["left"] or rows[0]["moving"]:
        raise FlowError("Depoda mal ya da yolda transfer var. Önce başka yere gönder ya da sayımla sıfırla.", 409)
    await _call(conn, "UPDATE core.stock_depots SET archived = true WHERE id = %s AND owner_id = %s", (depot_id, owner_id))
    return {"ok": True}


async def depot_move(conn: AsyncConnection, owner_id: UUID, depot_id: UUID, body: DepotMoveIn) -> dict:
    if body.kind != "count" and body.qty == 0:
        raise FlowError("Adet geçersiz.", 422)
    rows = await _call(conn, "SELECT * FROM core.depot_move(%s, %s, %s, %s, %s, %s)",
                       (depot_id, body.item, body.kind, body.qty, body.supplier_id,
                        body.unit_cost_try if body.kind == "restock" else None))
    return {"ok": True, "item": body.item, "stock": rows[0]["stock"]}


async def set_depot_item(conn: AsyncConnection, owner_id: UUID, depot_id: UUID, body: DepotItemIn) -> dict:
    rows = await _call(conn, """UPDATE core.depot_stock SET min_stock = %s, supplier_id = %s, updated_at = now()
                                 WHERE depot_id = %s AND owner_id = %s AND item = %s RETURNING item""",
                       (body.min_stock, body.supplier_id, depot_id, owner_id, body.item))
    if not rows:
        raise FlowError("Bu kalem depoda yok.", 404)
    return {"ok": True}


async def transfers(conn: AsyncConnection, owner_id: UUID, names: dict[str, str], limit: int = 20) -> list[dict]:
    """Son transferler (once yoldakiler): nereden, nereye, kalemler, durum. names: yer kimligi -> ad."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT * FROM core.stock_transfers WHERE owner_id = %s
                    ORDER BY (state = 'sent') DESC, created_at DESC LIMIT %s""", (owner_id, limit))
            rows = list(await cur.fetchall())
    except errors.UndefinedTable:   # 060 kurulmamis
        return []
    return [{"id": str(t["id"]), "from_place": str(t["from_place"]), "from_depot": t["from_depot"],
             "to_place": str(t["to_place"]), "to_depot": t["to_depot"],
             "from": names.get(str(t["from_place"]), "Kapalı yer"), "to": names.get(str(t["to_place"]), "Kapalı yer"),
             "items": t["items"], "state": t["state"], "state_label": TRANSFER_STATES[t["state"]], "note": t["note"],
             "at": t["created_at"].isoformat(), "closed_at": t["closed_at"].isoformat() if t["closed_at"] else None}
            for t in rows]


async def transfer(conn: AsyncConnection, owner_id: UUID, body: TransferIn) -> dict:
    """Gonder: kaynagin stogu hemen duser (mal yolda); hedef "teslim aldim" deyince artar."""
    if body.from_place == body.to_place:
        raise FlowError("Gönderen ve alan yer aynı olamaz.", 422)
    if len({fold(x.item) for x in body.items}) != len(body.items):
        raise FlowError("Aynı kalem iki kez yazılmış.", 422)
    from psycopg.types.json import Jsonb

    rows = await _call(conn, "SELECT core.stock_transfer_send(%s, %s, %s, %s, %s, %s) AS id",
                       (body.from_place, body.from_depot, body.to_place, body.to_depot,
                        Jsonb([x.model_dump() for x in body.items]), body.note))
    return {"ok": True, "id": str(rows[0]["id"]), "state": "sent", "state_label": TRANSFER_STATES["sent"]}


async def close_transfer(conn: AsyncConnection, owner_id: UUID, transfer_id: UUID, *, receive: bool) -> dict:
    """Teslim al (hedefin stogu artar) ya da geri al (mal kaynaga doner). Transfer bir sonucla kapanir."""
    rows = await _call(conn, "SELECT core.stock_transfer_close(%s, %s) AS state", (transfer_id, receive))
    st = rows[0]["state"]
    return {"ok": True, "state": st, "state_label": TRANSFER_STATES[st]}


async def move(conn: AsyncConnection, owner_id: UUID, body: MoveIn) -> dict:
    p = await _listing_for(conn, owner_id, body.listing_id)
    if body.kind != "count" and body.qty == 0:
        raise FlowError("Adet geçersiz.", 422)
    rows = await _call(conn, "SELECT * FROM core.stock_move(%s, %s, %s, %s, %s, %s)",
                       (p["id"], body.item, body.kind, body.qty, body.supplier_id,
                        body.unit_cost_try if body.kind == "restock" else None))
    return {"ok": True, "item": body.item, "stock": rows[0]["stock"], "delta": rows[0]["delta"]}


async def set_item(conn: AsyncConnection, owner_id: UUID, body: ItemIn) -> dict:
    p = await _listing_for(conn, owner_id, body.listing_id)
    if not any(i.get("name") == body.item for i in (p["cfg"] or {}).get("items", [])):
        raise FlowError("Bu kalem sayfanda yok.", 404)
    await _call(conn, """INSERT INTO core.stock_items (owner_id, listing_id, item, min_stock, supplier_id)
                         VALUES (%s, %s, %s, %s, %s)
                         ON CONFLICT (listing_id, item) DO UPDATE SET min_stock = EXCLUDED.min_stock,
                           supplier_id = EXCLUDED.supplier_id, updated_at = now()""",
                (owner_id, p["id"], body.item, body.min_stock, body.supplier_id))
    return {"ok": True}


async def add_supplier(conn: AsyncConnection, owner_id: UUID, body: SupplierIn) -> dict:
    if len(await suppliers(conn, owner_id)) >= 100:
        raise FlowError("En çok 100 tedarikçi.", 429)
    rows = await _call(conn, """INSERT INTO core.suppliers (owner_id, name, phone_e164, note) VALUES (%s, %s, %s, %s)
                                RETURNING id""", (owner_id, body.name, body.phone, body.note))
    return {"ok": True, "id": str(rows[0]["id"])}


async def archive_supplier(conn: AsyncConnection, owner_id: UUID, supplier_id: UUID) -> dict:
    rows = await _call(conn, "UPDATE core.suppliers SET archived = true WHERE id = %s AND owner_id = %s RETURNING id",
                       (supplier_id, owner_id))
    if not rows:
        raise FlowError("Tedarikçi bulunamadı.", 404)
    return {"ok": True}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Panel icin: stoklu kalem sayisi ve az kalanlar."""
    v = await overview(conn, owner_id)
    items = [i for p in v["pages"] + v.get("depots", []) for i in p["items"]]
    return {"tracked": sum(1 for i in items if i["stock"] is not None), "low": v["low"],
            "low_items": [i["name"] for i in items if i["low"]][:5]}


async def note_edit(conn: AsyncConnection, listing_id: UUID, old_items: list | None) -> None:
    """Sayfa formu stogu elle degistirdiyse farki hareket olarak yaz (020; kurulmamissa gecer)."""
    if old_items is None:
        return
    try:
        async with conn.transaction():
            from psycopg.types.json import Jsonb

            await conn.execute("SELECT core.stock_note_edit(%s, %s)", (listing_id, Jsonb(old_items)))
    except errors.UndefinedFunction:
        pass


def match_item(items: list[dict], name: str) -> dict | None:
    """Asistan icin: "bal" -> sayfadaki tek kalem."""
    want = fold(name or "").strip()
    if not want:
        return None
    exact = [i for i in items if fold(i["name"]) == want]
    if exact:
        return exact[0]
    near = [i for i in items if want in fold(i["name"])]
    return near[0] if len(near) == 1 else None
