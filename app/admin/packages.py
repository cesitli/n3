"""Yonetim: kredi paketleri (veritabani: 075_credit_packages.sql, hediye kredi 077).

- Paketler kredi politikasinin "packages" parcasidir: tutar, acik/kapali, aciklama maddeleri; sira listedeki siradir.
  Bir finans yoneticisi onerir, baskasi onaylar (karar app/admin/settings.py: decide "credit_policy").
- Odenen tutar kadar kredi verilir (1 kredi = 1 TL, KDV dahil, Anayasa 7.4); istenirse ustune hediye kredi (7.15).
- Iade ve gecerlilik suresi madde olarak yazilmaz; Fiyatlar sayfasi onlari politikadan okuyup kendisi ekler.
"""
from __future__ import annotations

import json
from typing import Annotated

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.admin import _q, _Reason
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.cashbook import tl
from app.credit.packages import auto_notes, items

MAX_PACKAGES, MAX_NOTES = 8, 6      # cekirdekteki core.credit_packages_valid ile ayni
KEYS = ("packages", "packages_kurus")


class PackageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_kurus: Annotated[int, Field(strict=True, ge=100, le=10_000_000)]
    bonus_kurus: Annotated[int, Field(strict=True, ge=0, le=10_000_000)] = 0      # hediye kredi
    open: Annotated[bool, Field(strict=True)]
    notes: Annotated[list[Annotated[str, Field(min_length=2, max_length=80)]], Field(max_length=MAX_NOTES)]

    @field_validator("notes")
    @classmethod
    def _plain(cls, v: list[str]) -> list[str]:
        out = [" ".join(x.split()) for x in v]
        if any(len(x) < 2 for x in out):
            raise ValueError("bos madde")
        for x in out:
            _check_text(x)
        return out


class PackagesProposeIn(_Reason):
    packages: Annotated[list[PackageIn], Field(min_length=1, max_length=MAX_PACKAGES)]
    reason: Annotated[str, Field(min_length=3, max_length=300)]


def _place(i: int, p: dict) -> str:
    gift = f", {tl(p['bonus_kurus'])} hediye kredi" if p["bonus_kurus"] else ""
    return f"{i}. sırada, {'açık' if p['open'] else 'kapalı'}{gift}"


def _notes(p: dict) -> str:
    return "; ".join(p["notes"]) or "açıklama maddesi yok"


def _amount(p: dict) -> str:
    return tl(p["amount_kurus"]).replace(" ", "\u00a0")      # dar sutunda "TL" alta dusmesin


def changed(rules: dict | None, base: dict | None) -> bool:
    return any((rules or {}).get(k) != (base or {}).get(k) for k in KEYS)


def rows(rules: dict | None, base: dict | None = None) -> list[dict]:
    """Onaylayanin gorecegi satirlar: her paket sirasi, durumu ve maddeleriyle. base verilirse degisen satirda eski hali
    de gelir; maddeler degismediyse yalniz sira ve durum yazilir."""
    new = list(enumerate(items(rules), 1))
    if base is None:
        return [{"label": _amount(p), "value": f"{_place(i, p)} · {_notes(p)}"} for i, p in new]
    old = {p["amount_kurus"]: (i, p) for i, p in enumerate(items(base), 1)}
    out = []
    for i, p in new:
        row = {"label": _amount(p), "value": _place(i, p)}
        if (was := old.pop(p["amount_kurus"], None)) is None:
            row["value"] = f"Yeni paket: {_place(i, p)} · {_notes(p)}"
        elif was[1]["notes"] != p["notes"]:
            row |= {"value": f"{_place(i, p)} · {_notes(p)}", "before": f"{_place(*was)} · {_notes(was[1])}"}
        elif _place(*was) != row["value"]:
            row["before"] = _place(*was)
        out.append(row)
    return out + [{"label": _amount(p), "value": "Siliniyor", "before": f"{_place(i, p)}"} for i, p in old.values()]


def view(policy: dict) -> dict:
    """Ekranin paket bolumu. draft: formun acilis degerleri (kendi bekleyen onerim varsa o)."""
    pend = policy["pending"]
    mine = pend["rules"] if pend and pend["mine"] else policy["rules"]
    return {"active": policy["active"], "items": items(policy["rules"]), "draft": items(mine),
            "auto_notes": auto_notes(policy["rules"]), "max": MAX_PACKAGES, "max_notes": MAX_NOTES}


async def propose(conn: AsyncConnection, body: PackagesProposeIn) -> dict:
    amounts = [p.amount_kurus for p in body.packages]
    if twice := next((a for a in amounts if amounts.count(a) > 1), None):
        raise FlowError(f"{tl(twice)} tutarında iki paket var; her paketin tutarı farklı olmalı.", 422)
    if not any(p.open for p in body.packages):
        raise FlowError("En az bir paket açık olmalı.", 422)
    if big := next((p for p in body.packages if p.bonus_kurus > p.amount_kurus), None):
        raise FlowError(f"{tl(big.amount_kurus)} paketinde hediye kredi, paketin tutarından fazla olamaz.", 422)
    await _q(conn, "SELECT core.admin_credit_policy_part(%s::jsonb, %s)",
             (json.dumps({"packages": [p.model_dump(exclude_defaults=True) for p in body.packages]}, ensure_ascii=False), body.reason))
    return {"ok": True}
