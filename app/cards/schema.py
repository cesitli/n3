"""CardEnvelope ve 15 bilesenli katalog (Sozlesmeler v1, Bolum 2-3).

Model yalnizca bu semaya uyan JSON uretir; cekirdek dogrular.
Katalog disi tip, bilinmeyen alan, HTML, betik, baglanti veya gorsel URL'si reddedilir.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1"

# URL/HTML/betik yasagi (Sozlesmeler 3 ve 5.1)
_FORBIDDEN = re.compile(
    r"(https?://|www\.|javascript:|data:|<\s*[a-zA-Z/!?]|&#|\bon\w+\s*=)", re.IGNORECASE
)
_ID = r"^[a-z][a-z0-9_]{0,39}$"


def _check_text(v: str | None) -> str | None:
    if v is not None and _FORBIDDEN.search(v):
        raise ValueError("metinde baglanti, HTML veya betik olamaz")
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="after")
    def _no_markup_anywhere(self):
        # Tum dogrudan metin alanlari: baglanti/HTML/betik yasak.
        for v in self.__dict__.values():
            if isinstance(v, str):
                _check_text(v)
        return self


class Option(_Strict):
    id: str = Field(pattern=_ID)
    label: Annotated[str, Field(min_length=1, max_length=60)]



class _Base(_Strict):
    id: str = Field(pattern=_ID)
    label: Annotated[str, Field(min_length=1, max_length=80)]
    required: bool = False
    help: Annotated[str, Field(max_length=140)] | None = None
    short: Annotated[str, Field(max_length=40)] | None = None   # ozette ve ilanda soru yerine gorunen kisa ad


def _unique_options(opts: list[Option]) -> list[Option]:
    ids = [o.id for o in opts]
    if len(ids) != len(set(ids)):
        raise ValueError("secenek id'leri benzersiz olmali")
    return opts


# "Diger" anlamina gelen secenek etiketleri: model zaten koyduysa kartin kendi "Diger" kacisi tekrarlanmaz
OTHER_LABELS = frozenset({"diger", "baska bir sey", "baska", "hicbiri", "baska bir sey yapmak"})


def _fold(s: str) -> str:
    t = s.replace("İ", "i").replace("I", "ı").casefold()
    return " ".join(t.translate(str.maketrans("ıöüşçğâî", "iouscgai")).replace(".", " ").split())


def is_other_label(label: str) -> bool:
    return _fold(label) in OTHER_LABELS


class SingleSelect(_Base):
    type: Literal["single_select"]
    options: Annotated[list[Option], Field(min_length=1, max_length=8)]
    allow_other: bool = True
    # Akisi belirleyen niyet ayrimi sorusu (or. "Satmak mi, almak mi, tamir mi?"): zorunludur;
    # "Bilmiyorum" ve "Gec" kacislari yoktur (Sozlesmeler 1.4 istisnasi). Cekirdek isaretler.
    decides: bool = False

    @model_validator(mode="after")
    def _decides(self):
        if self.decides:
            self.required = True
        if self.allow_other and any(is_other_label(o.label) for o in self.options):
            self.allow_other = False   # "Baska bir sey" zaten secenek: ikinci "Diger" cikmaz
        return self

    @field_validator("options")
    @classmethod
    def _u(cls, v):
        return _unique_options(v)


class MultiSelect(_Base):
    type: Literal["multi_select"]
    options: Annotated[list[Option], Field(min_length=1, max_length=10)]
    max_select: Annotated[int, Field(ge=1, le=10)] | None = None

    @field_validator("options")
    @classmethod
    def _u(cls, v):
        return _unique_options(v)


class Bucket(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: float = Field(alias="from")
    to: float
    label: Annotated[str, Field(max_length=40)] | None = None


class Range(_Base):
    type: Literal["range"]
    min: float
    max: float
    step: float = Field(default=1, gt=0)
    unit: Annotated[str, Field(max_length=12)] | None = None
    buckets: Annotated[list[Bucket], Field(max_length=10)] | None = None

    @model_validator(mode="after")
    def _bounds(self):
        if self.min >= self.max:
            raise ValueError("min < max olmali")
        return self


class Number(_Base):
    type: Literal["number"]
    min: float | None = None
    max: float | None = None
    unit: Annotated[str, Field(max_length=12)] | None = None
    # Tek kacis (or. "Fiyatı sonra konuşalım"): doluysa "Bilmiyorum" / "Gec" yerine bu gosterilir
    later_label: Annotated[str, Field(max_length=40)] | None = None


class DateC(_Base):
    type: Literal["date"]
    min: date | None = None
    max: date | None = None


class DateRange(_Base):
    type: Literal["date_range"]
    min: date | None = None
    max: date | None = None


class SlotPicker(_Base):
    type: Literal["slot_picker"]
    slots: Annotated[list[Option], Field(max_length=24)] = []  # cekirdekten gelir
    multi: bool = False


class CapacityPicker(_Base):
    type: Literal["capacity_picker"]
    min: int = Field(default=1, ge=0)
    max: int = Field(default=10, ge=1, le=1000)


class Location(_Base):
    type: Literal["location"]
    # Bos liste: yaricap sorulmaz (satan / sunan taraf; kaydin yeri bellidir)
    radius_options: Annotated[list[int], Field(max_length=6)] = [5, 10, 25]
    # Yerel hizmette il + ilce zorunlu (cekirdek koyar): cevapta district dolu olmali, Bilmiyorum/Gec yok.
    require_district: bool = False


class PhotoUpload(_Base):
    type: Literal["photo_upload"]
    max_files: int = Field(default=4, ge=1, le=8)
    hint: Annotated[str, Field(max_length=80)] | None = None


class Text(_Base):
    type: Literal["text"]
    max_len: int = Field(default=280, ge=1, le=280)


class ContactPick(_Base):
    type: Literal["contact_pick"]
    max_contacts: int = Field(default=3, ge=1, le=5)
    purpose: Annotated[str, Field(min_length=1, max_length=80)]


class Comparison(_Base):
    type: Literal["comparison"]
    quotes: list[dict[str, Any]] = []  # cekirdekten gelir
    highlight: Annotated[str, Field(max_length=40)] | None = None  # vekilin onerisi (cekirdek kurali)
    reason: Annotated[str, Field(max_length=200)] | None = None  # onerinin gerekcesi; tekliflerin kendi verisinden


class Confirm(_Base):
    type: Literal["confirm"]
    summary_fields: list[dict[str, Any]] = []  # cekirdekten gelir
    consequence: Annotated[str, Field(max_length=200)]


class MarketSignal(_Base):
    type: Literal["market_signal"]
    signal: dict[str, Any]  # cekirdekten gelir (price_signal araci)


class Info(_Base):
    type: Literal["info"]
    text: Annotated[str, Field(min_length=1, max_length=280)]


Component = Annotated[
    Union[
        SingleSelect, MultiSelect, Range, Number, DateC, DateRange, SlotPicker, CapacityPicker,
        Location, PhotoUpload, Text, ContactPick, Comparison, Confirm, MarketSignal, Info,
    ],
    Field(discriminator="type"),
]

# Cevap almayan (yalniz gosterim) tipler
DISPLAY_ONLY = {"info", "market_signal"}
# Icerigi yalnizca cekirdekten gelebilen tipler: model bunlari uretemez (Anayasa 5.3, Sozlesmeler 6.2)
CORE_ONLY = {"comparison", "confirm", "market_signal", "slot_picker", "contact_pick"}

MAX_QUESTIONS = 5          # Sozlesmeler 1.5
MAX_TEXT_FIELDS = 1        # Sozlesmeler 1.3
MAX_PROVIDER_COMPONENTS = 3  # Sozlesmeler 4


class Action(_Strict):
    id: str = Field(pattern=_ID)
    kind: Literal["submit", "back", "skip", "confirm"]
    label: Annotated[str, Field(min_length=1, max_length=30)]


class Provenance(_Strict):
    source: Literal["model", "recipe", "core", "fallback"]
    recipe_id: UUID | None = None
    model: str | None = None
    prompt_version: str | None = None


def _check_body(components: list, prefill: dict, title: str, subtitle: str | None) -> None:
    _check_text(title)
    _check_text(subtitle)
    ids = [c.id for c in components]
    if len(ids) != len(set(ids)):
        raise ValueError("bilesen id'leri kartta benzersiz olmali")
    questions = [c for c in components if c.type not in DISPLAY_ONLY]
    if len(questions) > MAX_QUESTIONS:
        raise ValueError(f"bir kartta en cok {MAX_QUESTIONS} soru olabilir")
    texts = [c for c in components if c.type == "text"]
    if len(texts) > MAX_TEXT_FIELDS:
        raise ValueError("bir kartta en cok 1 serbest metin alani olabilir")
    if any(t.required for t in texts):
        raise ValueError("serbest metin alani zorunlu olamaz")
    for k, v in prefill.items():
        if k not in ids:
            raise ValueError(f"prefill bilinmeyen bilesene isaret ediyor: {k}")
        if isinstance(v, str):
            _check_text(v)


class ModelCardDraft(_Strict):
    """Modelin urettigi kismi kart. Kimlik, hedef kitle, sure ve kaynak cekirdekten eklenir."""
    title: Annotated[str, Field(min_length=1, max_length=80)]
    subtitle: Annotated[str, Field(max_length=140)] | None = None
    prefill: dict[str, Any] = {}
    components: Annotated[list[Component], Field(min_length=1, max_length=8)]
    actions: Annotated[list[Action], Field(min_length=1, max_length=3)]

    @model_validator(mode="after")
    def _rules(self):
        _check_body(self.components, self.prefill, self.title, self.subtitle)
        bad = [c.type for c in self.components if c.type in CORE_ONLY]
        if bad:
            raise ValueError(f"model bu bilesenleri uretemez (cekirdege ait): {bad}")
        return self


class CardEnvelope(_Strict):
    schema_version: Literal["1"] = SCHEMA_VERSION
    card_id: UUID
    intent_id: UUID
    audience: Literal["requester", "provider"]
    role_scope: str = Field(min_length=1, max_length=40)
    title: Annotated[str, Field(min_length=1, max_length=80)]
    subtitle: Annotated[str, Field(max_length=140)] | None = None
    prefill: dict[str, Any] = {}
    components: Annotated[list[Component], Field(min_length=1, max_length=8)]
    actions: Annotated[list[Action], Field(min_length=1, max_length=3)]
    expires_at: datetime
    provenance: Provenance

    @model_validator(mode="after")
    def _rules(self):
        _check_body(self.components, self.prefill, self.title, self.subtitle)
        if self.audience == "provider" and len(self.components) > MAX_PROVIDER_COMPONENTS:
            raise ValueError("saglayici kartinda en cok 3 bilesen olabilir")
        return self

    def component(self, cid: str):
        return next((c for c in self.components if c.id == cid), None)


# ---------------------------------------------------------------------------
# Kullanici cevabi
# ---------------------------------------------------------------------------
class AnswerItem(_Strict):
    value: Any = None
    state: Literal["answered", "other", "unknown", "skipped"] = "answered"
    other_text: Annotated[str, Field(max_length=280)] | None = None


class CardAnswer(_Strict):
    card_id: UUID
    answers: dict[str, AnswerItem] = {}
    action: Literal["submit", "back", "skip", "confirm"] = "submit"
