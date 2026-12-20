"""Turlerin secenekleri kullanimla buyur (db/migrations/010_type_options.sql).

Kart cevabinda secilen secenek isin turune (constraints.type) gozlem olarak yazilir: alan (kart bileseni
id'si), deger (katlanmis anahtar + gorunen ad) ve bagli oldugu ust cevap (model -> marka). Model sonraki
karti kurarken bu turde baska kullanicilarin en sik sectigi degerleri gorur ("secenekler") ve onlari sunar.

- Ayni deger farkli yazilsa da tektir: "iPhone 13" = "iphone13" = "IPHONE-13".
- Sayilan sey farkli kullanicidir; deger en az 2 kullanicida (kendi yazilan "Diger" degeri 3) gorunur.
- Ozel nitelikli is, serbest metin bileseni, hassas veya kisisel bilgi iceren deger yazilmaz.
- Kimin sectigi hicbir zaman okunmaz; veritabani yalniz sayi dondurur.
"""
from __future__ import annotations

import logging
import re

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from app.cards.schema import _FORBIDDEN
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold

log = logging.getLogger(__name__)

SELECTS = ("single_select", "multi_select")
MAX_OBS = 20
_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def key(text: str | None) -> str:
    """Deger anahtari: katlanmis, yalniz a-z0-9 ("iPhone 13" -> "iphone13")."""
    return fold(text).replace(" ", "")[:40]


def _clean_label(text: str | None) -> str | None:
    t = " ".join((text or "").split())[:60]
    if not t or _FORBIDDEN.search(t) or has_sensitive(t) or redact(t) != t:
        return None
    return t


def _parent(prior: list[dict], field: str) -> tuple[str, str]:
    """Bu alanin bagli oldugu ust cevap: bu isteki en son tek secimli, serbest olmayan cevap (marka -> model)."""
    for a in reversed(prior):
        if a.get("id") == field or a.get("type") != "single_select" or a.get("free_text"):
            continue
        k = key(a.get("value"))
        if _ID.match(a.get("id") or "") and k:
            return a["id"], k
    return "", ""


def observations(components, clean: dict, prior: list[dict]) -> list[dict]:
    """Bu kartin secim cevaplarindan gozlemler. prior: bu karttan ONCEKI cevaplar (constraints.answers)."""
    out: list[dict] = []
    for c in components:
        a = clean.get(c.id)
        if c.type not in SELECTS or not a or not _ID.match(c.id):
            continue
        if a.get("state") == "answered":
            ids = a["value"] if c.type == "multi_select" else [a["value"]]
            labels = {o.id: o.label for o in c.options}
            vals = [(labels.get(i), False) for i in ids]
        elif a.get("state") == "other":
            vals = [(a.get("other_text"), True)]
        else:
            continue
        uf, uk = _parent(prior, c.id)
        for label, other in vals:
            label = _clean_label(label)
            k = key(label)
            if not label or not k:
                continue
            o = {"field": c.id, "field_label": c.label[:80], "k": k, "label": label}
            if other:
                o["other"] = True
            if uf:
                o["under_field"], o["under_k"] = uf, uk
            out.append(o)
    return out[:MAX_OBS]


async def observe(conn: AsyncConnection, constraints: dict, components, clean: dict, prior: list[dict]) -> int:
    """Gozlemleri yazar. Hata isi durdurmaz (savepoint icinde)."""
    t = constraints.get("type")
    if not t or constraints.get("sensitive_flag"):
        return 0
    obs = observations(components, clean, prior)
    if not obs:
        return 0
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.type_observe(%s, %s) AS n", (t, Jsonb(obs)))
            row = await cur.fetchone()
            return int((row or {}).get("n") or 0)
    except psycopg.Error as e:  # 010 henuz kurulmadiysa ya da sinir asildiysa
        log.warning("secenek gozlemi yazilamadi: %s", e)
        return 0


def assemble(rows: list[dict], answers: list[dict], *, per_field: int = 8) -> list[dict]:
    """Model baglami icin: cevaplanmamis alanlar ve degerleri (cok secilenden aza).
    Bagli alanda yalniz kullanicinin ust cevabina uyan degerler; uyan yoksa bagimsiz olanlar."""
    given = {a["id"]: key(a.get("value")) for a in answers
             if a.get("id") and not a.get("free_text") and a.get("type") == "single_select"}
    done = {a.get("id") for a in answers}
    fields: dict[str, dict] = {}
    for r in rows:
        f = r["field"]
        if f in done:
            continue
        e = fields.setdefault(f, {"label": r["field_label"], "dep": [], "free": [], "under": None})
        if not r["under_field"]:
            e["free"].append(r)
        elif given.get(r["under_field"]) == r["under_k"]:
            e["dep"].append(r)
            e["under"] = r["under_field"]
    out = []
    for f, e in fields.items():
        pick = e["dep"] or e["free"]
        if not pick:
            continue
        pick = sorted(pick, key=lambda r: -r["n"])[:per_field]   # esitlikte veritabani sirasi (tohum sirasi, ad)
        item = {"id": f, "soru": e["label"], "degerler": [r["label"] for r in pick]}
        if e["dep"]:
            item["bagli"] = e["under"]
        out.append(item)
    return out


async def known(conn: AsyncConnection, constraints: dict) -> list[dict]:
    """Isin turunun bilinen secenekleri (model baglamindaki "secenekler")."""
    t = constraints.get("type")
    if not t or constraints.get("sensitive_flag"):
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.type_options(%s)", (t,))
            rows = await cur.fetchall()
    except psycopg.Error as e:
        log.warning("secenekler okunamadi: %s", e)
        return []
    return assemble(list(rows), constraints.get("answers", []))
