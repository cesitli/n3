"""Meslek belgesi (veritabani: 138_licenses.sql): her meslekten kisi ya da kurum belgesini kontrol ettirir. Onay ucretsizdir.

- Kisi belgenin adini, numarasini ve veren kurumu yazar; guven yoneticisi veren kurumun kaydina bakip karar verir. Yapay zeka onaylamaz,
  numara modele gitmez, T.C. kimlik numarasi alinmaz.
- Hangi meslekte hangi belge oldugu katalogdadir (type.license). Yazmayan meslekte bir kez modele sorulur ve saklanir (license_hints):
  yalniz oneridir, hicbir yayini durdurmaz. Listede olmayan meslek de adiyla yazilir. Kodda meslek adi gecmez.
- `check` yazan meslekte kanun, belge dogrulanmadan yayini yasaklar: sayfa belge onaylaninca yayina girer (gate). Bugun yayinda olan
  sayfa kapanmaz, sahibi duzenleyince numarasi istenir.
- Onayli belge sayfada, arama sonucunda ve teklifte "Belgesi kontrol edildi" diye yazar. Siralamayi degistirmez ve ustunluk
  gibi sunulmaz (Ticari Reklam Yonetmeligi md. 7). Suresi gecince kendiliginden kalkar.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import catalog
from app.agent import prompts
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.config import get_settings
from app.llm.client import BudgetExceeded, call_json
from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.licenses")
STATES = {"pending": "Kontrol ediliyor", "active": "Onaylandı", "rejected": "Onaylanmadı", "revoked": "Onay geri alındı", "over": "Süresi doldu"}
CLOSED = "Belge onayı henüz açık değil."


def _tr(d: date) -> str:
    return d.strftime("%d.%m.%Y")


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trade: Annotated[str, Field(min_length=2, max_length=60)]
    label: Annotated[str, Field(min_length=2, max_length=80)]
    number: Annotated[str, Field(min_length=2, max_length=60)]
    issuer: Annotated[str, Field(min_length=2, max_length=100)]
    until: date | None = None
    consent: bool = False      # onaylaninca belgenin adi sayfasinda ve tekliflerinde gorunur

    @field_validator("trade", "label", "number", "issuer", mode="before")
    @classmethod
    def _plain(cls, v: object) -> str:
        t = " ".join(str(v or "").split())
        _check_text(t)
        return t


def _names(t: catalog.Type) -> list[str]:
    """Turun adlari: "Veteriner / pet kuaför" iki meslektir."""
    return list(dict.fromkeys([t.label, *(x.strip() for x in t.label.split("/"))]))


def type_of(trade: str | None) -> catalog.Type | None:
    """Yazilan meslek katalogdaki bir turun adiysa o tur ("Avukat"); yalniz bir sozcugu tutuyorsa degil: baska meslegin belgesi istenmez."""
    said = fold(trade or "")
    return next((t for t in catalog.current().types.values() if said in map(fold, _names(t)) or t.key == trade), None) if said else None


def named_in(text: str | None) -> str | None:
    """Cumlede adiyla gecen meslek ("emlakçı yetki belgemi onaylat" -> "emlakçı"): en uzun ad."""
    said = f" {fold(text or '')}"
    got = [n for t in catalog.current().types.values() for n in _names(t) if len(n) > 2 and f" {fold(n)}" in said and t.parents]
    return max(got, key=len, default=None)


def doc_of(key: str | None) -> dict:
    """Katalogdaki belge: {"label", "by"?, "url"?, "hint"?, "check"?}; yazmiyorsa bos."""
    x = catalog.license_for(key)
    return {"label": x.get("doc") or x["label"], **{k: x[k] for k in ("by", "url", "hint", "check") if x.get(k)}} if x else {}


# ---------------------------------------------------------------------------
# Kisinin belgeleri
# ---------------------------------------------------------------------------
async def _rows(conn: AsyncConnection, owner_id: UUID) -> list[dict] | None:
    """Son 50 kayit, yenisi once; 138 kurulmadiysa None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("""SELECT *, valid_until < (now() AT TIME ZONE 'Europe/Istanbul')::date AS over FROM core.licenses
                                         WHERE owner_id = %s AND status <> 'withdrawn' ORDER BY created_at DESC LIMIT 50""", (owner_id,))
            return list(await cur.fetchall())
    except errors.UndefinedTable:
        return None


def _state(r: dict) -> str:
    return "over" if r["status"] == "active" and r["over"] else r["status"]


async def _trades(conn: AsyncConnection, owner_id: UUID) -> list[str]:
    """Kisinin sayfalarinin turleri: meslegini yeniden yazmasin."""
    cur = await conn.execute("""SELECT constraints #>> '{booking,business_type}' AS k FROM core.intents
                                 WHERE owner_id = %s AND constraints #>> '{booking,business_type}' IS NOT NULL ORDER BY updated_at DESC LIMIT 20""", (owner_id,))
    out = []
    for k in dict.fromkeys(r["k"] for r in await cur.fetchall()):
        if (t := await catalog.fetch(conn, k)) is not None:
            out.append(t.label)
    return out[:6]


async def view(conn: AsyncConnection, owner_id: UUID, *, verified: bool = True) -> dict:
    rows = await _rows(conn, owner_id)
    if rows is None:
        return {"open": False, "items": [], "say": CLOSED}
    items = [{"id": str(r["id"]), "trade": r["trade"], "label": r["label"], "number": r["number"], "issuer": r["issuer"], "state": (s := _state(r)), "state_label": STATES[s],
              "until": _tr(r["valid_until"]) if r["valid_until"] else None, "reason": r["reason"] if s in ("rejected", "revoked") else None} for r in rows]
    on = any(x["state"] == "active" for x in items)
    if any(r["decided_at"] and r["seen_at"] is None for r in rows):
        await conn.execute("SELECT core.license_seen()")
    return {"open": True, "verified": verified, "items": items, "trades": await _trades(conn, owner_id), "on": on, "packages": await _packages(conn) if on else []}


async def _packages(conn: AsyncConnection) -> list[dict]:
    """Yalniz belgesi onayli hesabin alabildigi paketler (ucretli uyelik): tutari ve haklari yonetici koyar, yoksa bos."""
    from app import credit

    try:
        async with conn.transaction():
            packs = (await credit.overview(conn)).get("packages") or []
    except (errors.Error, FlowError):
        return []
    return [{k: p[k] for k in ("label", "amount_kurus", "intro", "rights", "terms") if p.get(k)} for p in packs if p.get("for") == ["licensed"] and not p["block"]]


async def claim(conn: AsyncConnection, owner_id: UUID, body: ClaimIn, *, verified: bool) -> dict:
    from app.tools.registry import PhoneRequired

    if not verified and not get_settings().dev_allow_unverified_l2:
        raise FlowError("Belgeni kontrol etmemiz için telefon doğrulaması gerekiyor.", 403) from PhoneRequired("telefon")
    if not body.consent:
        raise FlowError("Belgenin adının sayfanda ve tekliflerinde görünmesini onaylaman gerekiyor.", 422)
    t = type_of(body.trade)
    await _claim(conn, t.key if t else None, body.trade, body.label, body.number, body.issuer, body.until)
    return await view(conn, owner_id)


async def _claim(conn: AsyncConnection, key: str | None, trade: str, label: str, number: str, issuer: str, until: date | None) -> None:
    if not re.search(r"\d", number):
        raise FlowError("Belge numarasında en az bir sayı olmalı.", 422)
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.license_claim(%s, %s, %s, %s, %s, %s)", (key, trade[:60], label[:80], number[:60], issuer[:100], until))
    except (errors.UndefinedFunction, errors.UndefinedTable) as e:
        raise FlowError(CLOSED, 503) from e
    except errors.DatetimeFieldOverflow as e:
        raise FlowError("Belgenin son günü geçmiş. Yenilediğin belgenin tarihini yaz.", 422) from e
    except errors.InvalidParameterValue as e:
        raise FlowError("Numara kabul edilmedi. T.C. kimlik numaranı yazma; belgenin üzerindeki belge ya da sicil numarasını yaz.", 422) from e
    except errors.ProgramLimitExceeded as e:
        raise FlowError("Bugün çok fazla belge ekledin. Yarın yeniden dene.", 429) from e


async def checked_at(conn: AsyncConnection, owner_id: UUID) -> datetime | None:
    """Hesabin gecerli onayli belgesinin son onay ani; yoksa None."""
    return max((r["decided_at"] for r in await _rows(conn, owner_id) or [] if _state(r) == "active"), default=None)


async def withdraw(conn: AsyncConnection, owner_id: UUID, license_id: UUID) -> dict:
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.license_withdraw(%s)", (license_id,))
    except errors.NoDataFound as e:
        raise FlowError("Belge bulunamadı.", 404) from e
    return await view(conn, owner_id)


async def news(conn: AsyncConnection, owner_id: UUID) -> list[dict]:
    """Kisinin henuz gormedigi kararlar: ana ekranda bir kez soylenir. Guven yoneticisine kontrol bekleyen belge sayisi."""
    if (rows := await _rows(conn, owner_id)) is None:
        return []
    n = (await (await conn.execute("SELECT core.admin_licenses_pending() AS n")).fetchone())["n"]
    return [*([{"state": "todo", "say": f"{n} mesleki belge kontrol bekliyor.", "href": "/yonetim"}] if n else []), *[{"label": r["label"], "state": r["status"], "say": f"{r['label']}: {STATES[r['status']].lower()}." + (f" Neden: {r['reason']}" if r["status"] != "active" else "")}
            for r in rows if r["decided_at"] and r["seen_at"] is None][:3]]


# ---------------------------------------------------------------------------
# Meslekte hangi belge olur
# ---------------------------------------------------------------------------
async def hint(conn: AsyncConnection, owner_id: UUID, trade: str) -> dict:
    """Formu dolduran oneri: once katalog, sonra sakli oneri, o da yoksa model (tur basina bir kez). Bulunamazsa bos: kisi kendisi yazar."""
    t = type_of(trade)
    if t is not None and (doc := doc_of(t.key)):
        return doc
    if t is not None and "/" in t.label:      # iki meslegin ortak turu: belge yazilan ada gore sorulur, ture yazilmaz
        t = None
    if t is not None:
        try:
            async with conn.transaction():
                row = await (await conn.execute("SELECT hint FROM core.license_hints WHERE type_key = %s", (t.key,))).fetchone()
        except errors.UndefinedTable:
            return {}
        if row:
            return row["hint"]
    if t is None and has_sensitive(trade):      # katalogdaki meslek adi kisisel bilgi degildir
        return {}
    try:
        raw, err = await call_json(conn, owner_id=owner_id, intent_id=None, purpose="license_hint", prompt_version=prompts.LICENSE_VERSION, system=prompts.LICENSE_SYSTEM,
                                   user=json.dumps({"meslek": t.label if t else trade}, ensure_ascii=False))
    except BudgetExceeded:
        return {}
    if raw is None:
        log.info("belge onerisi alinamadi: %s", err)
        return {}
    out = {k: v for k, src, n in (("label", "belge", 80), ("by", "veren", 100)) if (v := _word(raw.get(src), n))}
    out = out if out.get("label") else {}
    if t is not None:
        try:
            async with conn.transaction():
                await conn.execute("SELECT core.license_hint_save(%s, %s)", (t.key, Jsonb(out)))
        except errors.Error as e:
            log.info("belge onerisi yazilmadi (%s): %s", t.key, e)
    return out


def _word(v: object, n: int) -> str | None:
    t = " ".join(v.split()) if isinstance(v, str) else ""
    try:
        _check_text(t)
    except ValueError:
        return None
    return t if 2 <= len(t) <= n else None


# ---------------------------------------------------------------------------
# Baskalarinin gordugu ve yayin sarti
# ---------------------------------------------------------------------------
def _fits(row_type: str | None, page_type: str | None) -> bool:
    """Belge bu sayfanin meslegine mi ait (tur, ustu ya da alti). Katalogda olmayan meslegin belgesi adiyla zaten kendini anlatir."""
    return not row_type or not page_type or row_type in catalog.path(page_type) or page_type in catalog.path(row_type)


async def public(conn: AsyncConnection, pages: Iterable[tuple[UUID, str | None]]) -> dict[tuple[UUID, str | None], list[dict]]:
    """(sahip, sayfanin turu) -> onayli belgeleri. Numara donmez. 138 kurulmadiysa bos."""
    pages = list(dict.fromkeys(pages))
    if not pages:
        return {}
    try:
        async with conn.transaction():
            rows = list(await (await conn.execute("SELECT * FROM core.licenses_public(%s::uuid[])", (list({o for o, _ in pages}),))).fetchall())
    except errors.Error:
        return {}
    return {p: got for p in pages if (got := [{"label": r["label"], "issuer": r["issuer"], "on": _tr(r["checked_on"])} for r in rows if r["owner_id"] == p[0] and _fits(r["type_key"], p[1])][:4])}


async def marks(conn: AsyncConnection, rows: list[dict]) -> dict[str, dict]:
    """Listedeki kayitlar icin isaret: kayit kimligi -> {"documents": [belgenin adi]} (rows: id, owner_id, attributes)."""
    of = {str(r["id"]): (r["owner_id"], a.get("type") or a.get("trade")) for r in rows if (a := r["attributes"] or {}) and (a.get("type") or a.get("trade"))}
    docs = await public(conn, of.values())
    return {i: {"documents": [d["label"] for d in docs[k]]} for i, k in of.items() if k in docs}


async def page_state(conn: AsyncConnection, owner_id: UUID, key: str | None) -> dict | None:
    """Yayini belge onayina bagli meslekte belgenin durumu: {"state", "say"}. Oburlerinde None."""
    doc = doc_of(key)
    if not doc.get("check") or (rows := await _rows(conn, owner_id)) is None:
        return None
    r = next((x for s in ("active", "pending", "rejected", "revoked") for x in rows if x["status"] == s and not (s == "active" and x["over"]) and x["type_key"] and _fits(x["type_key"], key)), None)
    state = r["status"] if r else "none"
    say = {"none": f"Kanun, {doc['label'][:1].lower() + doc['label'][1:]} kontrol edilmeden bu sayfanın yayınlanmasına izin vermiyor. Numaranı yaz, ekibimiz resmî kayıttan ücretsiz kontrol etsin.",
           "pending": "Belgen resmî kayıttan kontrol ediliyor. Onaylanınca sayfanı yayınlayabilirsin.",
           "active": "Belgen kontrol edildi."}.get(state) or f"Belgen onaylanmadı: {r['reason']} Numaranı düzeltip yeniden gönderebilirsin."
    return {"state": state, "say": say, **({"number": r["number"]} if r else {})}


async def gate(conn: AsyncConnection, owner_id: UUID, key: str, number: str | None, *, live: bool) -> str | None:
    """Belge dogrulanmadan yayinlanamayan meslekte yayin sarti. Donus: yayini bekleten neden; None: yayinlanabilir. Numara ilk kez geliyorsa
    (ya da degistiyse) istek burada acilir. live: sayfa zaten yayinda; ret karari yoksa duzenleme durmaz."""
    st = await page_state(conn, owner_id, key)
    if st is None:
        return None
    same = re.sub(r"\W", "", st.get("number") or "").upper() == re.sub(r"\W", "", number or "").upper()
    if st["state"] == "active" and same:
        return None
    if not (st["state"] == "pending" and same) and not (st["state"] in ("rejected", "revoked") and same):
        t, doc = catalog.get(key), doc_of(key)
        await _claim(conn, key, t.label, doc["label"], number or "", doc.get("by") or doc["label"], None)
        st = {**st, "state": "pending", "say": "Belge numaranı resmî kayıttan kontrol etmeye gönderdim. Onaylanınca sayfanı yayınlayabilirsin."}
    return None if live and st["state"] == "pending" else st["say"]
