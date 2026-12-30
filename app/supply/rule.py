"""Satis fiyati ve urunun durumu: saticinin kurali, model karismaz (Anayasa 13.19 c).

Kural: alis (+ KDV) + yuzde + sabit ekleme, sonra yukari yuvarlama. Fiyat tam liradir (siparis tam lira ister).
Alisin altina dusen ya da kargo gideri ve komisyon dusunce zarar eden, fiyati bir anda cok degisen ya da secenekleri farkli fiyatli urun yayina girmez, saticiyi bekler.
"""
from __future__ import annotations

import math
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.supply.feed import Item

JUMP = 0.30            # son yayindaki fiyata gore bu orandan fazla degisen satici onayi bekler
WAIT = {"loss": "Satış fiyatı alıştan yüksek çıkmıyor", "thin": "Kargo ve komisyon düşünce zarar ediyor", "failed": "İşlenirken hata oldu, yeniden denenecek", "jump": "Fiyatı bir anda çok değişti",
        "options": "Seçenekleri okunamadı ya da alış fiyatları farklı", "banned": "İlanı verilemeyen ürün", "photo": "Resmi yok ya da açılmadı",
        "limit": "Ürün sınırı doldu", "stock": "Stoğu az ya da bitti", "category": "Kategorisi seçilmedi", "name": "Adı ilana uygun değil",
        "off": "Satıştan sen çektin", "twin": "Başka tedarikçindeki ürünle aynı olabilir, sana soruyor"}

PERCENT_MAX = 500


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    percent: Annotated[int, Field(ge=0, le=PERCENT_MAX)] = 30
    add_try: Annotated[int, Field(ge=0, le=100_000)] = 0
    round_to: Literal[1, 5, 10, 50] = 5
    vat: Literal[0, 1, 10, 20] = 0            # alis fiyati KDV haricse eklenecek oran
    min_stock: Annotated[int, Field(ge=1, le=1000)] = 3


class Costs(BaseModel):
    """Saticinin bir kez yazdigi giderler: siparis basina kargo ve tahsilat komisyonu. Yalniz zarar uyarisinda kullanilir."""
    model_config = ConfigDict(extra="forbid")
    ship: Annotated[int, Field(ge=0, le=10_000)] = 0
    fee: Annotated[float, Field(ge=0, le=30)] = 0


def left(p: int, spent: Decimal, costs: dict) -> Decimal:
    """Bir adet satilinca elde kalan: satis - alis - komisyon - alicinin odemedigi kargo. costs.paid: alicinin odedigi en
    dusuk kargo ucreti; None: kargoyla satilmiyor."""
    paid = costs.get("paid")
    took = p + (paid or 0)
    return took - spent - Decimal(str(costs.get("fee") or 0)) * took / 100 - (0 if paid is None else costs.get("ship") or 0)


def cost(buy: float, r: Rule) -> Decimal:
    return Decimal(str(buy)) * (100 + r.vat) / 100


def price(buy: float, r: Rule) -> int:
    v = cost(buy, r) * (100 + r.percent) / 100 + r.add_try
    return int(math.ceil(v / r.round_to) * r.round_to)


def options_of(it: Item, r: Rule) -> list[list]:
    """Satilabilecek secenekler: stogu siniri tutan."""
    return [o for o in it.options if o[1] >= r.min_stock]


def stock_of(it: Item, r: Rule) -> int:
    """Satilabilecek adet. Secenekli urunde en az kalan secenek kadar: olmayan secenek satilmasin."""
    if it.options:
        xs = options_of(it, r)
        return min(o[1] for o in xs) if xs else 0
    return it.stock if it.stock >= r.min_stock else 0


def state(it: Item, r: Rule, was: int | None = None, *, agreed: bool = False) -> str | None:
    """Urun neden yayina giremez; None: girebilir. was: son yayindaki fiyat. agreed: satici yeni fiyatlari onayladi."""
    if it.odd or len({o[2] for o in it.options if o[2] is not None}) > 1:
        return "options"
    p = price(it.buy, r)
    if p <= cost(it.buy, r):
        return "loss"
    if was and not agreed and abs(p - was) / was > JUMP:
        return "jump"
    return None if stock_of(it, r) else "stock"
