"""Siparis istegi (pazaryeri tarafi; db/migrations/012_orders.sql).

Isletme sayfasinda "order" yetenegi aciksa musteri adet ve teslim sekli secip siparis ISTEGI birakir.
Isletme onaylayinca adet stoktan duser; bekleyen istek en cok 24 saat stok tutar. Odeme ve adres taraflar
arasinda konusulur: platform odeme almaz, acik adres toplamaz (Anayasa: kapali devre kredi, cuzdan/emanet yok).
Fiyat yalniz isletmenin yazdigi fiyattir; toplam veritabaninda sayfanin kendi listesinden hesaplanir.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from psycopg import AsyncConnection, errors

from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.llm.redact import redact
from app.tools.registry import ToolContext, ToolDenied, run_tool

DELIVERY_LABELS = {"pickup": "Gelip alma", "delivery": "Adrese teslim", "cargo": "Kargo"}
STATUS = ("pending", "accepted", "declined", "cancelled", "fulfilled")


def db_error(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.ExclusionViolation) and "stok" in msg:
        name = msg.split(":", 1)[1].strip() if ":" in msg else ""
        return FlowError(f"Stok yetmiyor{': ' + name if name else ''}. Adedi azalt ya da başka bir şey seç.", 409)
    if isinstance(e, errors.NoDataFound):
        return FlowError("Sipariş bulunamadı veya sayfa yayında değil.", 404)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bu sayfada cevap bekleyen 2 siparişin var. Önce onların cevabını bekle.", 429)
    if isinstance(e, errors.InvalidParameterValue):
        if "iptal" in msg or "degistirilemez" in msg:
            return FlowError("Bu sipariş artık değiştirilemez.", 409)
        return FlowError("Bilgiler kabul edilmedi. Ad, numara, adet ve teslim şeklini kontrol et.", 422)
    raise e


def qty_text(i: dict) -> str:
    """Siparis satiri: "2 kg Bal", "3 × 100 gr Kuruyemiş", birimi yoksa "2 × Kek"."""
    u = i.get("unit") or ""
    return f"{i.get('qty')} {u} {i.get('name')}" if u and not u[0].isdigit() else f"{i.get('qty')} × {u + ' ' if u else ''}{i.get('name')}"


async def public_order(conn: AsyncConnection, listing_id: UUID, attrs: dict) -> dict | None:
    """Sayfanin siparis yuzu: kalemler (fiyat, birim, su an alinabilecek adet) ve teslim sekilleri."""
    o = attrs.get("order")
    if not isinstance(o, dict) or "order" not in (attrs.get("capabilities") or []):
        return None
    avail: dict[str, int | None] = {}
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.order_available(%s)", (listing_id,))
            avail = {r["name"]: r["available"] for r in await cur.fetchall()}
    except errors.Error:   # 012 kurulmamis: stok bilgisi sayfadaki gibi
        avail = {i["name"]: i.get("stock") for i in o.get("items", [])}
    items = []
    for i in o.get("items", []):
        x = {k: i[k] for k in ("name", "unit", "price_try") if k in i}
        a = avail.get(i["name"], i.get("stock"))
        if a is not None:
            x["available"] = a
        items.append(x)
    return {"items": items, "delivery": [{**d, "label": DELIVERY_LABELS.get(d.get("kind"), d.get("kind"))}
                                         for d in o.get("delivery", [])]}


async def request(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, items: list[dict],
                  delivery: str, name: str, phone_e164: str, note: str, intent_id: UUID | None) -> dict:
    """Musterinin siparis istegi (L2). Isletme onaylayana kadar adet en cok 24 saat tutulur."""
    if intent_id is not None:
        cur = await conn.execute("SELECT 1 FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
        if not await cur.fetchone():
            intent_id = None
    contact = {"name": " ".join(name.split())[:60], "phone": phone_e164, "note": redact(note.strip())[:280]}
    _check_text(contact["name"])
    _check_text(contact["note"])
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, intent_id=intent_id, verified=verified,
                      actor="user")
    try:
        oid = await run_tool(ctx, "create_order", {"listing_id": listing_id, "items": items, "delivery": delivery,
                                                   "contact": contact, "intent_id": intent_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "order_id": str(oid), "status": "pending"}


async def act(conn: AsyncConnection, owner_id: UUID, order_id: UUID, action: str, *, verified: bool) -> dict:
    """Isletme: accept / decline / fulfill; iki taraf: cancel."""
    tool = {"accept": "accept_order", "decline": "decline_order", "fulfill": "fulfill_order",
            "cancel": "cancel_order"}.get(action)
    if tool is None:
        raise FlowError("geçersiz işlem", 422)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user",
                      user_confirmed=True)  # isletmenin "Onayla" dokunusu (L3 acik onay)
    try:
        st = await run_tool(ctx, tool, {"order_id": order_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "status": st}


def _row(o: dict, me: UUID) -> dict:
    st = o["status"]
    if st == "pending" and o["hold_until"] <= datetime.now(timezone.utc):
        st = "expired"
    mine_business = o["owner_id"] == me
    out = {
        "id": str(o["id"]), "listing_id": str(o["listing_id"]), "business": o.get("business"),
        "items": [{k: i[k] for k in ("name", "qty", "unit", "price_try") if k in i} for i in o["items"]],
        "delivery": {**o["delivery"], "label": DELIVERY_LABELS.get(o["delivery"].get("kind"), "")},
        "total_try": o["total_try"], "status": st, "created_at": o["created_at"].isoformat(),
        "can_cancel": st in ("pending", "accepted"),
    }
    if mine_business:   # ad ve numarayi musteri yalniz isletmeye birakti
        out["contact"] = o["contact"]
    return out


async def business_orders(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None, limit: int = 50) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT o.*, NULL AS business FROM core.shop_orders o
                    WHERE o.owner_id = %s AND (%s::uuid IS NULL OR o.listing_id = %s)
                      AND o.created_at > now() - interval '30 days'
                    ORDER BY (o.status = 'pending' AND o.hold_until > now()) DESC, (o.status = 'accepted') DESC,
                             o.created_at DESC LIMIT %s""", (owner_id, listing_id, listing_id, limit))
            rows = [_row(o, owner_id) for o in await cur.fetchall()]
    except errors.UndefinedTable:   # 012 kurulmamis
        return []
    return await _with_results(conn, rows)


async def my_orders(conn: AsyncConnection, owner_id: UUID, limit: int = 20) -> list[dict]:
    """Musteri olarak verdigim siparisler (yenisi once)."""
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT o.*, (SELECT n.name FROM core.nodes n WHERE n.id = o.listing_id) AS business
                     FROM core.shop_orders o
                    WHERE o.customer_id = %s AND o.created_at > now() - interval '30 days'
                    ORDER BY o.created_at DESC LIMIT %s""", (owner_id, limit))
            rows = [_row(o, owner_id) for o in await cur.fetchall()]
    except errors.UndefinedTable:
        return []
    return await _with_results(conn, rows)


async def _with_results(conn: AsyncConnection, rows: list[dict]) -> list[dict]:
    """Sonuc kaydi (056): kaynak rozeti, yeni musteri, teslim cevabi."""
    from app import results

    found = await results.views(conn, "order", [r["id"] for r in rows])
    for r in rows:
        if (v := found.get(r["id"])) is not None:
            r["result"] = v
    return rows


def overlay_stock(setup: dict, live_attrs: dict | None) -> dict:
    """Kurulum formuna yayindaki sayfanin guncel stogu (onaylanan siparisler dustu). Form eski sayiyla
    kaydedilip stogu geri yukseltmesin diye."""
    items = {i["name"]: i.get("stock") for i in ((live_attrs or {}).get("order") or {}).get("items", [])}
    if not items:
        return setup
    out = []
    for s in setup.get("services", []):
        s = dict(s)
        if s.get("variants"):
            s["variants"] = [{**v, **({"stock": items[f"{s['name']} · {v['name']}"]}
                                     if items.get(f"{s['name']} · {v['name']}") is not None else {})}
                             for v in s["variants"]]
        elif items.get(s["name"]) is not None:
            s["stock"] = items[s["name"]]
        out.append(s)
    return {**setup, "services": out}
