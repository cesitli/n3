"""Yonetim: kredi paketleri (veritabani: 075_credit_packages.sql, hediye kredi 077, icerik ve satis kosullari 091).

- Paketler kredi politikasinin "packages" parcasidir: tutar, acik/kapali, aciklama maddeleri; sira listedeki siradir.
  Bir finans yoneticisi onerir, baskasi onaylar (karar app/admin/settings.py: decide "credit_policy").
- Odenen tutar kadar kredi verilir (1 kredi = 1 TL, KDV dahil, Anayasa 7.4); istenirse ustune hediye kredi (7.15).
- Ad, etiket, satis tarihi, kimin alabilecegi, sinirlar ve haklar istege baglidir; kosullari siparis aninda cekirdek denetler.
- Iade ve gecerlilik suresi madde olarak yazilmaz; Fiyatlar sayfasi onlari politikadan okuyup kendisi ekler.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.admin import _q, _Reason
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.cashbook import tl
from app.credit.packages import auto_notes, items, rights, terms

MAX_PACKAGES, MAX_NOTES = 8, 6      # cekirdekteki core.credit_packages_valid ile ayni
KEYS = ("packages", "packages_kurus")


class RightIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    count: Annotated[int, Field(strict=True, ge=1, le=1000)]
    max_kurus: Annotated[int | None, Field(strict=True, ge=1, le=10_000_000)] = None      # yalniz ucreti buna kadar olan yayinda (092)


class PackageIn(BaseModel):
    """Bir paket. Istege bagli alanlar yazilmazsa kosul yoktur (091; core.credit_package_extra_valid ile ayni sinirlar)."""
    model_config = ConfigDict(extra="forbid")
    amount_kurus: Annotated[int, Field(strict=True, ge=100, le=10_000_000)]
    bonus_kurus: Annotated[int, Field(strict=True, ge=0, le=10_000_000)] = 0      # hediye kredi
    open: Annotated[bool, Field(strict=True)]
    notes: Annotated[list[Annotated[str, Field(min_length=2, max_length=80)]], Field(max_length=MAX_NOTES)]
    name: Annotated[str | None, Field(min_length=2, max_length=40)] = None
    intro: Annotated[str | None, Field(min_length=2, max_length=120)] = None
    badge: Annotated[str | None, Field(min_length=2, max_length=24)] = None
    highlight: Annotated[bool, Field(strict=True)] = False
    hidden: Annotated[bool, Field(strict=True)] = False                           # yalniz baglantiyla
    starts: Annotated[date | None, Field(alias="from")] = None
    until: date | None = None
    audience: Annotated[list[Literal["person", "org"]] | None, Field(alias="for", min_length=1, max_length=1)] = None
    first: Annotated[bool, Field(strict=True)] = False                            # yalniz ilk kredi yuklemesinde
    limit: Annotated[int | None, Field(strict=True, ge=1, le=100)] = None         # hesap basina
    stock: Annotated[int | None, Field(strict=True, ge=1, le=100_000)] = None     # toplam adet
    rights: Annotated[list[RightIn] | None, Field(min_length=1, max_length=12)] = None
    rights_days: Annotated[int | None, Field(strict=True, ge=1, le=3650)] = None

    @field_validator("notes")
    @classmethod
    def _plain(cls, v: list[str]) -> list[str]:
        out = [" ".join(x.split()) for x in v]
        if any(len(x) < 2 for x in out):
            raise ValueError("bos madde")
        for x in out:
            _check_text(x)
        return out

    @field_validator("name", "intro", "badge")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return cls._plain([v])[0] if v is not None else None

    def rule(self) -> dict:
        """Politikaya yazilan bicim: bos alanlar hic yazilmaz."""
        return self.model_dump(mode="json", by_alias=True, exclude_defaults=True)


class PackagesProposeIn(_Reason):
    packages: Annotated[list[PackageIn], Field(min_length=1, max_length=MAX_PACKAGES)]
    reason: Annotated[str, Field(min_length=3, max_length=300)]


def _tr(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def _place(i: int, p: dict, units: dict | None = None) -> str:
    """Paketin sirasi, durumu ve maddeler disindaki butun alanlari: onaylayan hicbir degisikligi kacirmasin."""
    out = [f"{i}. sırada", "açık" if p["open"] else "kapalı"]
    out += [f"{k}: {p[f]}" for f, k in (("name", "ad"), ("intro", "tanıtım"), ("badge", "etiket")) if p.get(f)]
    if p["bonus_kurus"]:
        out.append(f"{tl(p['bonus_kurus'])} hediye kredi")
    if p.get("rights"):
        out.append("haklar: " + ", ".join(rights(p, units)) + (f" ({p['rights_days']} gün geçerli)" if p.get("rights_days") else " (süresiz)"))
    out += [text for f, text in (("highlight", "öne çıkarılır"), ("hidden", "yalnız bağlantıyla")) if p.get(f)]
    out += [f"{k} {_tr(p[f])}" for f, k in (("from", "satış başlangıcı"), ("until", "satışın son günü")) if p.get(f)]
    out += [x[0].lower() + x[1:] for x in terms({k: v for k, v in p.items() if k != "until"})]
    if p.get("stock"):
        out.append(f"toplam {p['stock']} adet")
    return ", ".join(out)


def _notes(p: dict) -> str:
    return "; ".join(p["notes"]) or "açıklama maddesi yok"


def _amount(p: dict) -> str:
    return tl(p["amount_kurus"]).replace(" ", "\u00a0")      # dar sutunda "TL" alta dusmesin


def changed(rules: dict | None, base: dict | None) -> bool:
    return any((rules or {}).get(k) != (base or {}).get(k) for k in KEYS)


def rows(rules: dict | None, base: dict | None = None, units: dict | None = None) -> list[dict]:
    """Onaylayanin gorecegi satirlar: her paket sirasi, durumu ve maddeleriyle. base verilirse degisen satirda eski hali
    de gelir; maddeler degismediyse yalniz sira ve durum yazilir."""
    new = list(enumerate(items(rules), 1))
    if base is None:
        return [{"label": _amount(p), "value": f"{_place(i, p, units)} · {_notes(p)}"} for i, p in new]
    old = {p["amount_kurus"]: (i, p) for i, p in enumerate(items(base), 1)}
    out = []
    for i, p in new:
        row = {"label": _amount(p), "value": _place(i, p, units)}
        if (was := old.pop(p["amount_kurus"], None)) is None:
            row["value"] = f"Yeni paket: {_place(i, p, units)} · {_notes(p)}"
        elif was[1]["notes"] != p["notes"]:
            row |= {"value": f"{_place(i, p, units)} · {_notes(p)}", "before": f"{_place(*was, units)} · {_notes(was[1])}"}
        elif _place(*was, units) != row["value"]:
            row["before"] = _place(*was, units)
        out.append(row)
    return out + [{"label": _amount(p), "value": "Siliniyor", "before": f"{_place(i, p, units)}"} for i, p in old.values()]


@lru_cache(maxsize=1)
def _templates() -> list[dict]:
    """Formdaki hazir baslangiclar. Tutar icermez: fiyati yonetici yazar (Anayasa 6.2). days: satis suresi (gun)."""
    return json.loads(Path(__file__).with_name("package_templates.json").read_text(encoding="utf-8"))


def _unit_range(rule: dict | None) -> tuple[int, int] | None:
    """Kalemin tek kullanimlik fiyati (en az, en cok); yuzdeli kuralda is bilinmeden hesaplanmaz."""
    r = rule or {}
    if r.get("kind") == "fixed":
        return r["amount_kurus"], r["amount_kurus"]
    if r.get("kind") == "by_key":
        vals = [*r["amounts"].values(), *([r["default_kurus"]] if r.get("default_kurus") else [])]
        return min(vals), max(vals)
    if r.get("kind") == "percent":
        return r["min_kurus"], r["max_kurus"]
    return None


def _right_options(prices: list[dict], names: dict, amounts_of: Callable[[dict], list[tuple[str, int | None]]]) -> list[dict]:
    """Pakete konabilen haklar: adi, fiyat araligi ve turlere gore tutarlari (form, sinirin hangi turleri kapsadigini gosterir)."""
    by_key = {p["key"]: p for p in prices}
    out = []
    for k, unit in names.items():
        rule = by_key[k]["rule"] if by_key.get(k, {}).get("active") else None
        lo, hi = _unit_range(rule) or (None, None)
        out.append({"key": k, "unit": unit, "min_kurus": lo, "max_kurus": hi, "varies": lo != hi,
                    "types": [{"label": t, "kurus": n} for t, n in amounts_of(rule) if n is not None] if rule and rule.get("kind") == "by_key" else []})
    return out


def _open_ended(p: dict, options: dict[str, dict]) -> str | None:
    """Fiyati ture gore degisen kalemde sinirsiz hak: en pahali turde de kullanilir."""
    bad = [options[r["price_key"]] for r in p.get("rights") or []
           if not r.get("max_kurus") and options.get(r["price_key"], {}).get("varies")]
    return "; ".join(f"{o['unit']} hakkının fiyat sınırı yok, {tl(o['max_kurus'])} olan türde de kullanılır" for o in bad) or None


async def units(conn: AsyncConnection) -> dict:
    """Pakete hakki konabilen kalemler ve adlari; 091 kurulu degilse bos (form yalniz kredi alanlarini gosterir)."""
    return (await _q(conn, "SELECT core.credit_offer() -> 'right_units' AS u"))[0]["u"] or {}


async def view(conn: AsyncConnection, policy: dict, prices: list[dict], names: dict,
               amounts_of: Callable[[dict], list[tuple[str, int | None]]]) -> dict:
    """Ekranin paket bolumu. draft: formun acilis degerleri (kendi bekleyen onerim varsa o)."""
    pend = policy["pending"]
    mine = pend["rules"] if pend and pend["mine"] else policy["rules"]
    options = _right_options(prices, names, amounts_of)
    by_key = {o["key"]: o for o in options}
    stats = (await _q(conn, "SELECT core.admin_package_stats() AS s"))[0]["s"] if names else {}
    return {"active": policy["active"], "items": [{**p, "about": _about(p, names), "warn": _open_ended(p, by_key), "stats": _stats(stats.get(str(p["amount_kurus"])))}
                                                  for p in items(policy["rules"])],
            "draft": items(mine), "rich": bool(names),
            "rights": options, "limits": await _limits(conn),
            "templates": [t for t in _templates() if all(r["price_key"] in names for r in t.get("rights", []))] if names else [],
            "auto_notes": auto_notes(policy["rules"]), "max": MAX_PACKAGES, "max_notes": MAX_NOTES}


async def _limits(conn: AsyncConnection) -> bool:
    return (await _q(conn, "SELECT to_regprocedure('core.fee_grants_for(uuid, text, jsonb, integer)') IS NOT NULL AS ok"))[0]["ok"]


def _about(p: dict, names: dict) -> str:
    return " · ".join([*rights(p, names), *([f"Başlangıç {_tr(p['from'])}"] if p.get("from") else []), *terms(p),
                       *(["Yalnız bağlantıyla"] if p.get("hidden") else []), *([f"Toplam {p['stock']} adet"] if p.get("stock") else [])])


def _stats(s: dict | None) -> str:
    if not s or not (s["sold"] or s["waiting"]):
        return "Henüz satılmadı"
    return " · ".join([f"{s['sold']} satış, {tl(s['paid_kurus'])}", *([f"{tl(s['refunded_kurus'])} iade"] if s["refunded_kurus"] else []),
                       *([f"{s['waiting']} ödeme bekliyor"] if s["waiting"] else []),
                       *([f"{s['rights']} haktan {s['rights_used']} kullanıldı"] if s["rights"] else [])])


async def propose(conn: AsyncConnection, body: PackagesProposeIn) -> dict:
    amounts = [p.amount_kurus for p in body.packages]
    if twice := next((a for a in amounts if amounts.count(a) > 1), None):
        raise FlowError(f"{tl(twice)} tutarında iki paket var; her paketin tutarı farklı olmalı.", 422)
    if not any(p.open for p in body.packages):
        raise FlowError("En az bir paket açık olmalı.", 422)
    if sum(p.highlight for p in body.packages) > 1:
        raise FlowError("Yalnız bir paket öne çıkarılabilir.", 422)
    names, ranges, limits = {}, {}, False
    if any(p.rights for p in body.packages):
        names, limits = await units(conn), await _limits(conn)
        for p in (await _q(conn, "SELECT core.admin_settings() AS s"))[0]["s"]["prices"]:
            if p["active"]:
                ranges[p["key"]] = _unit_range(p["rule"])
    for p in body.packages:
        at = f"{tl(p.amount_kurus)} paketinde "
        keys = [(r.price_key, r.max_kurus) for r in p.rights or []]
        if p.bonus_kurus > p.amount_kurus:
            raise FlowError(at + "hediye kredi, paketin tutarından fazla olamaz.", 422)
        if p.starts and p.until and p.until < p.starts:
            raise FlowError(at + "satışın son günü başlangıçtan önce olamaz.", 422)
        if len(set(keys)) < len(keys) or not {k for k, _ in keys} <= set(names):
            raise FlowError(at + "geçersiz ya da iki kez yazılmış bir hak var.", 422)
        for r in p.rights or []:
            lo, hi = ranges.get(r.price_key) or (None, None)
            if r.max_kurus and not limits:
                raise FlowError("Hakka fiyat sınırı için sunucuda 092_right_limits.sql çalıştırılmalı.", 503)
            if limits and lo != hi and not r.max_kurus:
                raise FlowError(f"{at}{names[r.price_key]} için fiyat sınırı yaz: ücreti türe göre {tl(lo)} ile {tl(hi)} arasında.", 422)
            if r.max_kurus and lo and r.max_kurus < lo:
                raise FlowError(f"{at}{names[r.price_key]} hakkı hiçbir türü kapsamıyor; en düşük ücret {tl(lo)}.", 422)
        if p.rights_days and not p.rights:
            raise FlowError(at + "hak yok; geçerlilik günü yalnız hak varken yazılır.", 422)
    await _q(conn, "SELECT core.admin_credit_policy_part(%s::jsonb, %s)",
             (json.dumps({"packages": [p.rule() for p in body.packages]}, ensure_ascii=False), body.reason))
    return {"ok": True}
