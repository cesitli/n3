"""Hesap bilgileri: asamali toplama (029_profile_fields.sql, db/seed/profile_fields.json).

Hangi bilginin ne zaman istendigi kodda degil veride: alan sozlugu (kind='profile_field') ve gereksinim
setleri (kind='requirement'). Bir set bir asamaya ve neye uygulandigina baglanir (applies_to): kayit,
bir eylem (randevu, siparis), her rol ya da belirli bir rol/meslek kolu/sektor. Rol ozel kod yoktur.

Degerler kullanicinin kendi kisi dugumunde, attributes.profile icindedir (ad soyad, e-posta, il/ilce,
adresler, fatura). Model istemlerine girmez. store='vault' alanlar (TC/vergi no, IBAN, belgeler) sifreli kasa
ile acilir; kasa odeme sistemiyle gelir, o zamana kadar bu alanlar kaydedilmez.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

SEED_PATH = Path(__file__).resolve().parent.parent / "db" / "seed" / "profile_fields.json"
REFRESH_SECONDS = 300
_cache: tuple[float, dict, dict] | None = None


class ProfileError(Exception):
    def __init__(self, msg: str, status: int = 422):
        super().__init__(msg)
        self.status = status


def _seed() -> tuple[dict, dict]:
    doc = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return doc["fields"], doc["requirements"]


async def definitions(conn: AsyncConnection) -> tuple[dict, dict]:
    """(alanlar, gereksinimler). Veritabani once; 029 kurulmamissa tohum dosyasi."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < REFRESH_SECONDS:
        return _cache[1], _cache[2]
    fields, reqs = {}, {}
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """SELECT kind, name, attributes FROM core.nodes
                    WHERE owner_id IS NULL AND kind IN ('profile_field', 'requirement') AND status = 'active'""")
            for r in await cur.fetchall():
                (fields if r["kind"] == "profile_field" else reqs)[r["name"]] = r["attributes"]
    except errors.Error:
        fields, reqs = {}, {}
    if not fields:
        fields, reqs = _seed()
    _cache = (time.monotonic(), fields, reqs)
    return fields, reqs


def reset_cache() -> None:
    global _cache
    _cache = None


async def values(conn: AsyncConnection, owner_id: UUID) -> dict:
    cur = await conn.execute("SELECT name, attributes FROM core.nodes WHERE id = %s AND owner_id = %s", (owner_id, owner_id))
    row = await cur.fetchone()
    if row is None:
        return {}
    v = dict((row["attributes"] or {}).get("profile") or {})
    if not v.get("name") and row["name"] not in ("Misafir", ""):
        v["name"] = row["name"]
    return v


def _applies(req: dict, ctx: dict) -> bool:
    a = req.get("applies_to") or {}
    for k, want in a.items():
        have = ctx.get(k)
        if have is None:
            return False
        if want != "*" and want != have and not (isinstance(have, (list, tuple, set)) and want in have):
            return False
    return True


async def requirements_for(conn: AsyncConnection, ctx: dict) -> list[str]:
    """Baglama (ctx) uyan gereksinim setlerinin anahtarlari. ctx ornekleri: {"stage": "signup"},
    {"action": "order"}, {"role": "kuafor", "occupation": "esnaf_a01", "sector": "esnaf_a"}."""
    _, reqs = await definitions(conn)
    return [k for k, r in reqs.items() if _applies(r, ctx)]


async def missing(conn: AsyncConnection, owner_id: UUID, req_key: str, *, verified: bool, has_password: bool) -> dict:
    """Bir gereksinim setinde eksik olanlar. ask: simdi sorulacaklar (profile), later: henuz toplanmayanlar
    (vault/role/external; kendi asamasinda acilir)."""
    fields, reqs = await definitions(conn)
    req = reqs.get(req_key)
    if req is None:
        raise ProfileError("Böyle bir gereksinim yok.", 404)
    have = await values(conn, owner_id)
    ask, later = [], []
    for f in req.get("fields") or []:
        d = fields.get(f["key"]) or {}
        store = d.get("store")
        item = {"key": f["key"], "label": d.get("label", f["key"]), "required": bool(f.get("required")),
                "type": d.get("type"), "hint": f.get("hint")}
        if store == "auth":
            done = verified if f["key"] == "phone" else has_password if f["key"] == "password" else True
            if not done:
                ask.append(item)
        elif store == "profile":
            if not have.get(f["key"]):
                ask.append(item)
        elif store in ("vault", "role", "external"):
            later.append({**item, "store": store})
    return {"key": req_key, "label": req.get("label"), "stage": req.get("stage"), "ask": ask, "later": later,
            "complete": not any(x["required"] for x in ask)}


# --- Dogrulama ---------------------------------------------------------------
def _text(d: dict, v, label: str) -> str:
    if not isinstance(v, str):
        raise ProfileError(f"{label} metin olmalı.")
    v = " ".join(v.split())
    if not v:
        return ""
    if len(v) > int(d.get("max") or 200):
        raise ProfileError(f"{label} çok uzun.")
    if d.get("pattern") and not re.fullmatch(d["pattern"], v):
        raise ProfileError(f"{label} geçerli görünmüyor.")
    return v


def _address(a) -> dict:
    if not isinstance(a, dict):
        raise ProfileError("Adres geçersiz.")
    out = {}
    for k, mx in (("label", 40), ("line", 300), ("city", 40), ("district", 60), ("postal", 10)):
        v = a.get(k)
        if v is None or v == "":
            continue
        if not isinstance(v, str) or len(v.strip()) > mx:
            raise ProfileError("Adres alanı geçersiz.")
        out[k] = " ".join(v.split())
    if not out.get("line") or not out.get("city"):
        raise ProfileError("Adreste açık adres ve il gerekli.")
    if out.get("postal") and not re.fullmatch(r"\d{5}", out["postal"]):
        raise ProfileError("Posta kodu 5 haneli olmalı.")
    return out


def _billing(b) -> dict:
    if not isinstance(b, dict) or b.get("type") not in ("bireysel", "kurumsal"):
        raise ProfileError("Fatura türü bireysel ya da kurumsal olmalı.")
    out = {"type": b["type"]}
    if b["type"] == "bireysel":
        n = b.get("name")
        if not isinstance(n, str) or not 2 <= len(n.strip()) <= 80:
            raise ProfileError("Faturadaki ad soyad gerekli.")
        out["name"] = " ".join(n.split())
    else:
        for k, mx, lab in (("company", 160, "Şirket unvanı"), ("tax_office", 60, "Vergi dairesi")):
            v = b.get(k)
            if not isinstance(v, str) or not 2 <= len(v.strip()) <= mx:
                raise ProfileError(f"{lab} gerekli.")
            out[k] = " ".join(v.split())
        if not re.fullmatch(r"\d{10}", str(b.get("tax_no") or "")):
            raise ProfileError("Şirketin vergi numarası 10 haneli olmalı.")
        out["tax_no"] = str(b["tax_no"])
    if b.get("address") is not None:
        out["address"] = _address(b["address"])
    return out


async def save(conn: AsyncConnection, owner_id: UUID, data: dict) -> dict:
    """Verilen alanlari (yalniz store='profile') dogrular ve yazar. Bos metin alani siler."""
    fields, _ = await definitions(conn)
    clean: dict = {}
    for k, v in data.items():
        d = fields.get(k)
        if d is None:
            raise ProfileError(f"Bilinmeyen alan: {k}")
        lab = d.get("label", k)
        if d.get("store") == "vault":
            raise ProfileError(f"{lab} ödeme sistemi açılınca, şifreli olarak istenecek; şimdi kaydedilmiyor.", 409)
        if d.get("store") != "profile":
            raise ProfileError(f"{lab} burada kaydedilmez.")
        t = d.get("type")
        if t in ("text", "email", "city", "district"):
            clean[k] = _text(d, v, lab)
        elif t == "address_list":
            if not isinstance(v, list) or len(v) > int(d.get("max_items") or 5):
                raise ProfileError(f"En çok {d.get('max_items') or 5} adres kaydedilir.")
            clean[k] = [_address(a) for a in v]
        elif t == "billing":
            clean[k] = None if v is None else _billing(v)
        else:
            raise ProfileError(f"{lab} burada kaydedilmez.")
    cur = await conn.execute("SELECT attributes FROM core.nodes WHERE id = %s AND owner_id = %s FOR UPDATE",
                             (owner_id, owner_id))
    row = await cur.fetchone()
    if row is None:
        raise ProfileError("Hesap bulunamadı.", 404)
    prof = dict((row["attributes"] or {}).get("profile") or {})
    for k, v in clean.items():
        if v in ("", None, []):
            prof.pop(k, None)
        else:
            prof[k] = v
    await conn.execute(
        "UPDATE core.nodes SET attributes = jsonb_set(attributes, '{profile}', %s), updated_at = now() WHERE id = %s",
        (Jsonb(prof), owner_id))
    await conn.execute(
        """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s, 'user', 'app', 'inbound', 'profile_updated', %s)""",
        (owner_id, Jsonb({"fields": sorted(clean)})))   # degerler olay gunlugune yazilmaz
    return prof


def public_fields(fields: dict) -> dict:
    """Arayuzun form kurmasi icin: yalniz simdi kaydedilebilen (profile) alanlar."""
    return {k: {x: d[x] for x in ("label", "type", "max", "max_items", "autocomplete") if x in d}
            for k, d in fields.items() if d.get("store") == "profile"}
