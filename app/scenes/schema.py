"""Sahnenin bicimi. Model onerir, cekirdek denetler: yalniz bilinen parcalar ve hareketler kalir, sayilar tuvale
sigdirilir, fazlasi atilir. Kayitta bu dogrulanmis hali durur; cizim (draw.py) yalniz bundan yapilir. Metin yoktur."""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

W, H = 320, 260            # tuval; y asagi artar, zemin y = 240
MAX_PARTS, MAX_EXTRA, MAX_GROUPS, MAX_POINTS = 28, 8, 8, 40


def _num(lo: float, hi: float, empty: float | None = None):
    def fit(v: Any) -> float:
        if v is None and empty is not None:
            v = empty
        f = float(v)
        if not math.isfinite(f):
            raise ValueError("sayi degil")
        return round(min(hi, max(lo, f)), 2)
    return Annotated[float, BeforeValidator(fit)]


def _count(v: Any) -> int:
    return int(min(8, max(1, float(v or 1))))


def _first(n: int):
    return BeforeValidator(lambda v: v[:n] if isinstance(v, list) else v)


X, Y = _num(-10, W + 10), _num(-10, H + 2)
Point = tuple[X, Y]
Points = Annotated[list[Point], _first(MAX_POINTS), Field(min_length=2)]
Renk = Annotated[Literal["koyu", "acik", "kirmizi"], BeforeValidator(lambda v: v if v in ("acik", "kirmizi") else "koyu")]
Yer = Annotated[Literal["nesne", "on"], BeforeValidator(lambda v: "on" if v == "on" else "nesne")]


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Daire(_M):
    t: Literal["daire"]
    x: X
    y: Y
    r: _num(1, 130)
    dolu: bool = True
    renk: Renk = "koyu"


class Kutu(_M):
    t: Literal["kutu"]
    x: X
    y: Y
    w: _num(1, W)
    h: _num(1, H)
    r: _num(0, 130, 0) = 0
    a: _num(-180, 180, 0) = 0
    renk: Renk = "koyu"


class Cizgi(_M):
    t: Literal["cizgi"]
    n: Points
    k: _num(2, 16, 6) = 6
    renk: Renk = "koyu"


class Sekil(_M):
    t: Literal["sekil"]
    n: Points
    yumusak: bool = False
    renk: Renk = "koyu"


Parca = Annotated[Union[Daire, Kutu, Cizgi, Sekil], Field(discriminator="t")]


class EkDaire(Daire):
    yer: Yer = "nesne"


class EkKutu(Kutu):
    yer: Yer = "nesne"


class EkCizgi(Cizgi):
    yer: Yer = "nesne"


class EkSekil(Sekil):
    yer: Yer = "nesne"


Ek = Annotated[Union[EkDaire, EkKutu, EkCizgi, EkSekil], Field(discriminator="t")]


class Adam(_M):
    bas: Point
    omuz: Point
    kalca: Point
    eller: Annotated[list[Point], _first(2), Field(min_length=1)]
    ayaklar: Annotated[list[Point], _first(2), Field(min_length=1)]


class Grup(_M):
    """Birlikte hareket eden parcalar. don: surekli doner, salla: +-aci, kay: +-dx,dy, cik: belirir ve suzulerek soner."""
    parca: Annotated[list[Annotated[str, Field(pattern=r"^[noe]\d{1,2}$")]], _first(64)]
    tur: Literal["don", "salla", "kay", "cik"]
    merkez: Point = (W / 2, H / 2)
    aci: _num(-40, 40, 0) = 0
    dx: _num(-70, 70, 0) = 0
    dy: _num(-70, 70, 0) = 0
    tekrar: Annotated[int, BeforeValidator(_count)] = 1
    faz: _num(0, 1, 0) = 0

    @model_validator(mode="after")
    def _reach(self) -> Grup:
        if self.tur == "kay":      # iki yana gider: yolu suzulenden kisa
            self.dx, self.dy = (min(40, max(-40, v)) for v in (self.dx, self.dy))
        return self


class Oyna(_M):
    dx: _num(-25, 25, 0) = 0
    dy: _num(-25, 25, 0) = 0
    tekrar: Annotated[int, BeforeValidator(_count)] = 1
    faz: _num(0, 1, 0) = 0


class Uzuv(Oyna):
    grup: int | None = None


class Oyun(_M):
    """Adamin hareketi: grup verilirse butunuyle o grupla gider; el ve ayak tuttugu parcayi izleyebilir."""
    grup: int | None = None
    govde: Oyna | None = None
    eller: Annotated[list[Uzuv | None], _first(2)] = []
    ayaklar: Annotated[list[Uzuv | None], _first(2)] = []


class Cizim(_M):
    """Modelin ilk cevabi: duran sahne."""
    nesne: Annotated[list[Parca], _first(MAX_PARTS), Field(min_length=1)]
    on: Annotated[list[Parca], _first(MAX_PARTS), BeforeValidator(lambda v: v or [])] = []
    adam: Adam


class Hareket(_M):
    """Modelin ikinci cevabi: ayni sahnenin hareketi."""
    ek: Annotated[list[Ek], _first(MAX_EXTRA), BeforeValidator(lambda v: v or [])] = []
    gruplar: Annotated[list[Grup], _first(MAX_GROUPS), BeforeValidator(lambda v: v or [])] = []
    adam: Oyun = Oyun()


class Sahne(_M):
    v: Literal[1] = 1
    cizim: Cizim
    hareket: Hareket = Hareket()

    @model_validator(mode="after")
    def _refs(self) -> Sahne:
        """Olmayan gruba baglanan uzuv baglantisiz kalir; bir parca yalniz ilk grubundadir."""
        n, seen = len(self.hareket.gruplar), set()
        o = self.hareket.adam
        for u in [o, *(x for x in [*o.eller, *o.ayaklar] if x)]:
            if u.grup is not None and not 0 <= u.grup < n:
                u.grup = None
        for g in self.hareket.gruplar:
            g.parca = [p for p in dict.fromkeys(g.parca) if p not in seen]
            seen.update(g.parca)
        return self
