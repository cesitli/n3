"""Isletme sayfasi (arz tarafi): her sektor icin tek yapi; randevu ve teklif acilip kapanan yeteneklerdir.

"Kuafor salonum icin randevu verecegim" bir TALEP degildir: kullanici isletme sahibidir ve musterilerinin
kendisine ulasmasini ister. Bu yuzden boyle bir cumle rakip isletmelere teklif istegine donmez; cekirdek onu
"Isletme sayfasi" isine cevirir (model onerse de, onermese de). (Ic ad: offer_booking.)

Akis:
  1. Kurulum: isletme adi ve turu (katalogdan; yoksa model kurar), sunulanlar (hizmet ya da urun: birim,
     istege bagli fiyat, secenekler / varyantlar, randevu icin sure), yetenekler, calisma gunleri ve saatleri,
     konum (il/ilce/mahalle). Randevu aciksa: saat araligi, ayni anda kac musteri, kac gun ilerisi.
  2. Yayin: sahibi sartlari onaylayinca sayfa `listing` dugumu olarak yayinlanir (/is/<id>).
  3. Musteri: randevu aciksa hizmet(ler)i ve uygun saati secip istek birakir (create_hold, L2); teklif aciksa
     numarasini ve kisa notunu birakir (core.express_interest).
  4. Isletme onaylar (confirm_booking, L3) veya reddeder; teklif isteklerine kendisi doner. Kendiliginden onay yalniz
     isletme randevu ayarindan actiysa olur (auto, kapali gelir).

Saat, gun ve sure kurallari veritabaninda da (core.booking_slot_ok, core.request_booking) denetlenir;
burasi yalniz gosterim icin ayni kurali uygular. Fiyat yalniz isletmenin kendi beyanidir (fiyat
tahmini yok).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import actions, fees, images, licenses, limits, modules, seo
from app.agent import pagelearn
from app.agent.flow import FlowError
from app.agent.orders import DELIVERY_LABELS, overlay_stock
from app.agent.roles import PERSONAL, display, resolve_role
from app.agent.typebuild import build_type, is_generic, item_unit, offer_goods, offers_for
from app.agent.typebuild import use as use_type
from app.cards.schema import _check_text
from app.catalog import KEY_RE, MINUTES, OTHER_TYPE, Type, clean_unit, closed_in, fields_for, is_service, kind_for, local_trade, matches
from app.catalog import current as current_catalog
from app.catalog import fetch as fetch_type
from app.catalog import get as get_type
from app.catalog import license_for as catalog_license
from app.catalog import path as type_path
from app.config import get_settings
from app.db.pool import ShareNeeded, rows_by
from app.llm.redact import redact
from app.places import areas as tr_areas
from app.places.tr import IL, fold
from app.tools.registry import ToolContext, ToolDenied, run_tool

TZ = timezone(timedelta(hours=3))  # Turkiye: yil boyu UTC+3 (veritabaninda 'Europe/Istanbul')
KIND = "offer_booking"
PHASE_SETUP, PHASE_LIVE = "setup", "booking_live"
LIVE_DAYS = 90
ENDED_DAYS = 30        # suresi biten sayfa bu kadar gun daha baglantisiyla acilir; iletisim ve formlar kapali (084)
RENEW_DAYS = 14        # bitmesine bu kadar kala sahibine yenileme onerilir
TERMS_VERSION = "b5"  # b2: isletme sayfasi (randevu + teklif); b3: kendiliginden onay ayari (104); b4: iletisim ve arama (13.11, 13.13 v1.40);
                      # b5: siparisin adresi (113)
CAPABILITIES = modules.page_keys()   # sayfa yetenekleri modul kaydindan (app/modules/registry.py)
DELIVERY = ("pickup", "delivery", "cargo")   # gelip alma, adrese teslim, kargo
MAX_STOCK = 100_000
MAX_RENT_UNITS = 50
MAX_QUESTIONS = 5       # randevu formunda isletmenin kendi sorulari (104)
MAX_SEATS = 50          # grup hizmetinde ayni saatte en cok kisi (105)
MAX_EXTRAS = 12         # sayfadaki ek hizmetler; bir randevuda en cok 5
REPEAT_EVERY = (7, 14, 28)   # duzenli randevu: haftada, iki haftada, dort haftada bir
# Gorusme baglantisi yalniz bilinen gorusme hizmetlerinden olur: musteriye onayla birlikte gider, rastgele adres gonderilemez
MEET_HOSTS = ("zoom.us", "meet.google.com", "teams.microsoft.com", "teams.live.com", "webex.com", "whereby.com", "meet.jit.si")
MAX_SPECS = 16          # bir kalemin ozellikleri (turun alanlari + isletmenin kendi ekledikleri)
MAX_SPEC_VALUES = 12    # cok secimli alanda en cok deger
RENT_MAX_DAYS = 30
TERMS = [
    "Sayfan platformda herkese açık olur, Google ve diğer arama motorlarında da görünür. Aramada görünmesini yayınlarken ya da "
    "sonra kapatabilirsin; bağlantıyı istediğin yerde paylaşırsın.",
    "Sayfada yalnız sayfanın adı, sundukların (yazdığın fiyat ve birimle), çalışma saatlerin ve il / ilçe / mahallen "
    "görünür. Telefonunu ve açık adresini yalnız sen yazıp açarsan gösteririz; istediğin an değiştirir ya da kapatırsın. "
    "Diğer işlerin görünmez.",
    "Müşteri adını ve numarasını yalnız sana bırakır. Randevu isteklerini ve teklif isteklerini sen yanıtlarsın; "
    "randevular kendiliğinden yalnız sen randevu ayarından açarsan onaylanır, istediğin an kapatırsın.",
    "Onaylanmayan randevu isteği en çok 24 saat o saati tutar, sonra boşa çıkar.",
    "Kiralama isteği gün aralığıyla gelir; onaylayınca o günler o şeyin adedinden düşer.",
    "Sipariş isteğini onaylayınca adet stoğundan düşer. Ödeme seninle müşteri arasında konuşulur; platform ödeme almaz.",
    "Adrese teslim ve kargoda müşterinin açık adresini siparişi onaylayınca görürsün, her görüntüleme kaydedilir. Adresi "
    "yalnız o siparişin teslimi için kullanırsın; teslimden sonra platformdan silinir, sende kalan kopyasından sen sorumlusun.",
    f"Sayfa {LIVE_DAYS} gün yayında kalır; istediğin an kapatırsın. Süre bitince iletişim bilgilerin ve istek formların "
    "kapanır; sayfanı yenileyince yeniden açılır.",
]
# Isletme sayfasinda iletisim gizlenmez (13.11 v1.40)
_TERMS_CONTACT = (
    "Sayfada sayfanın adı, sundukların (yazdığın fiyat ve birimle), çalışma saatlerin, il / ilçe / mahallen, telefonun ve "
    "açık adresin görünür. Hangi numaranın görüneceğini sen seçersin, istediğin an değiştirirsin. Evden çalışıyorsan açık "
    "adresin yerine yalnız il / ilçe / mahallen görünür. Diğer işlerin görünmez.")
# Ozel nitelikli rolun sayfasi yalniz baglantiyla acilir, aramaya hic girmez
_TERMS_LINK = "Sayfan yalnız paylaştığın bağlantıyla açılır; aramalarda ve Google'da çıkmaz."


def page_terms(open_contact: bool, link_only: bool) -> list[str]:
    """Sahibin onaylayacagi sartlar: isletme sayfasi, rol sayfasi ve yalniz baglantiyla acilan sayfa ayri okur."""
    return [_TERMS_LINK if link_only else TERMS[0], _TERMS_CONTACT if open_contact else TERMS[1], *TERMS[2:]]


DAY_NAMES = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
DAY_LONG = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

# Isletme turu ve hazir hizmet listesi katalogdadir (kind='type', capabilities: booking; bkz. app/catalog.py).
# Kullanici secer, suresini degistirir, listede olmayani ekler. Cumleden tur cikmazsa model turu o anda kurar
# (app/agent/typebuild.py) ve tur bu isletme icin hemen calisir. Model saglik gibi ozel nitelikli alanlarda tur acmaz
# (KVKK md.6 ve 9); o meslekler katalogda kisitlariyla hazirdir (107, app/limits.py).
OTHER_LABEL = "Diğer"


# "randevu verecegim", "randevu vermek istiyorum", "musterilerime randevu", "salonum icin randevu sistemi"
_GIVE = re.compile(r"\brandevu\w*\s+(?:\w+\s+){0,2}?ver(?:ece|mek|iyor|eyim|ebil(?:eyim|mek|ecegim)|irim|ir\b|elim)")
_MINE = re.compile(r"\b(musterilerim\w*|salonum\w*|dukkanim\w*|isletmem\w*|isyerim\w*|magazam\w*|studyom\w*|"
                   r"atolyem\w*|ofisim\w*)\b")
_SYSTEM = re.compile(r"\b(online|cevrimici|randevu sistemi|randevu sayfa|randevu takvim|randevu defter)")
_ASK = re.compile(r"\b(misiniz|musunuz|mısınız|alabilir miyim|almak ist|alacag|aliyorum|alicam|almam lazim)")


def is_offer_booking(text: str) -> bool:
    """Kullanici isletme sahibi olarak randevu VERMEK mi istiyor (randevu almak degil)."""
    t = fold(text)
    if "randevu" not in t or _ASK.search(t):
        return False
    return bool(_GIVE.search(t) or (_MINE.search(t) and ("randevu ver" in t or _SYSTEM.search(t)
                                                          or re.search(r"\brandevu (al|alsin|alabilsin)", t)))
                or _SYSTEM.search(t) and _MINE.search(t))


# "işletmem için sayfa kurmak istiyorum", "dükkanıma sayfa aç", "işletme sayfası kurmak", "işletmemi ekle"
_DO = (r"(?:kur|ac|olustur|hazirla|ekle|yap)"
       r"(?:mak|mek|y?[ae]y?im|[ae]l[iu]m|[ae]b[iu]l\w*|[ae]c[ae][gk]\w*|[iu]yor\w*|[ae]?r (?:mi|mu)s[iu]n\w*|[iu]?r?)?\b")
_BIZ = r"\b(?:isletme|isyeri|is yeri|dukkan|magaza|salon|ofis|atolye|studyo|firma|sirket|kurum|dernek|kooperatif)\w*"
_PAGE = re.compile(rf"{_BIZ}(?: (?:icin|adina|bir))* sayfa\w*(?: \w+)? {_DO}|\bisletme(?:m|mi|yi)(?: \w+)? ekle(?:mek|y[ei]\w*)?\b")


def asks_page(text: str) -> bool:
    """Kullanici acikca isletmesine sayfa kurmak mi istiyor? Kesin istektir: model baska bir islem (or. "işletme
    sayfası" adli bir belge) onerse de cekirdek sayfa kurulumunu acar."""
    return bool(_PAGE.search(fold(text)))


_FILLER = re.compile(r"(?:ist(?:iyor|er|e)\w*|lutfen|bir|bi|icin|benim|kendi|bana|online|yeni|merhaba|selam|hadi|ve|da|de|hemen|m[iu]s[iu]n\w*)")


def says_trade(text: str) -> bool:
    """Sayfa istegi, istegin kendisi disinda bir sey soyluyor mu? "İşletmem için sayfa kurmak istiyorum" hayir;
    "akvaryum dükkanım için sayfa aç" evet. Bir sey soylemiyorsa tur cumleden uydurulmaz, addan bulunur."""
    rest = _PAGE.sub(" ", fold(text)).split()
    return any(len(w) > 2 and not _FILLER.fullmatch(w) for w in rest)


def guess_type(text: str) -> str:
    """Cumleden isletme turu (katalogdan, model cagrilmaz): en uzun kok kazanir, esitlikte guess_rank
    ("berber salonu" -> berber). Bulunamazsa 'diger'."""
    t = f" {fold(text)} "
    best, best_key = None, OTHER_TYPE
    for st in current_catalog().business:
        for stem in st.business_words:
            if f" {stem}" in t:
                score = (len(stem), -st.guess_rank)
                if best is None or score > best:
                    best, best_key = score, st.key
    return best_key


# ---------------------------------------------------------------------------
# Kurulum formu (sunucu tarafi dogrulama)
# ---------------------------------------------------------------------------
_HHMM = r"^(?:[01]\d|2[0-3]):[0-5]\d$"


def _weekdays(v: list[int]) -> list[int]:
    if any(d not in range(1, 8) for d in v):
        raise ValueError("gün 1 (Pazartesi) ile 7 (Pazar) arası olmalı")
    return sorted(set(v))


def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _clean_name(v: str) -> str:
    v = " ".join(v.split())
    _check_text(v)
    if redact(v) != v:
        raise ValueError("adda iletişim bilgisi olamaz")
    return v


def _check_minutes(v: int | None) -> int | None:
    if v is not None and v not in MINUTES:
        raise ValueError(f"süre şunlardan biri olmalı: {MINUTES}")
    return v


class Variant(_M):
    """Bir sunulanin secenegi: "Uzun saç", "M / Kırmızı", "4 kişilik". Kendi fiyati ve suresi olabilir."""
    name: Annotated[str, Field(min_length=1, max_length=30)]
    minutes: int | None = None
    price_try: Annotated[int | None, Field(ge=0, le=1_000_000)] = None
    stock: Annotated[int | None, Field(ge=0, le=MAX_STOCK)] = None   # siparis icin; yoksa sinirsiz

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_name(v)

    @field_validator("minutes")
    @classmethod
    def _min(cls, v: int | None) -> int | None:
        return _check_minutes(v)


def _spec_text(v: str, n: int) -> str:
    v = " ".join(str(v).split())
    if not 1 <= len(v) <= n:
        raise ValueError(f"özellik 1-{n} karakter olmalı")
    _check_text(v)
    if redact(v) != v:
        raise ValueError("özellikte telefon veya e-posta olamaz")
    return v


class Spec(_M):
    """Bir kalemin ozelligi: "Oda sayısı: 3+1", "Beden: S, M, L", "Kilometre: 85000 km". k, kalemin turundeki
    alanin id'sidir (katalog, 045); k yoksa isletmenin kendi ekledigi alandir. Etiket ve birim kalemde durur:
    katalog sonradan degisse de sayfa ayni gorunur."""
    k: Annotated[str | None, Field(pattern=r"^[a-z][a-z0-9_]{0,29}$")] = None
    label: Annotated[str, Field(min_length=1, max_length=30)]
    v: str | Annotated[list[str], Field(min_length=1, max_length=MAX_SPEC_VALUES)]
    unit: Annotated[str | None, Field(max_length=10)] = None

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return _spec_text(v, 30)

    @field_validator("v")
    @classmethod
    def _value(cls, v: str | list[str]) -> str | list[str]:
        if isinstance(v, list):
            out = list(dict.fromkeys(_spec_text(x, 30) for x in v))
            return out
        return _spec_text(v, 60)

    def text(self) -> str:
        val = ", ".join(self.v) if isinstance(self.v, list) else self.v
        return f"{val} {self.unit}" if self.unit else val


ImageId = Annotated[str, Field(pattern=images.ID_PATTERN)]


class When(_M):
    """Hizmetin verildigi gun ve saatler; bos alan sayfaninkidir."""
    days: Annotated[list[int], Field(max_length=7)] = []
    from_: Annotated[str | None, Field(alias="from", pattern=_HHMM)] = None
    to: Annotated[str | None, Field(pattern=_HHMM)] = None
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        return _weekdays(v)

    @model_validator(mode="after")
    def _order(self):
        if self.from_ and self.to and _mins(self.to) <= _mins(self.from_):
            raise ValueError("hizmetin bitiş saati başlangıçtan sonra olmalı")
        return self

    def config(self) -> dict:
        return {**({"days": self.days} if self.days else {}), **({"from": self.from_} if self.from_ else {}), **({"to": self.to} if self.to else {})}


class Service(_M):
    """Isletmenin sundugu bir hizmet ya da urun. Fiyat birimiyle tutulur (400 TL / adet, 150 TL / m²).
    Suresi olan (dk) sunulanlar randevuyla alinabilir; fiyati yalniz isletme yazar. Her kalemin kendi turu
    (kind: konut, gomlek, otomobil...) olabilir; o turun alanlari (katalog) kalemin ozelliklerini (specs) sorar."""
    name: Annotated[str, Field(min_length=2, max_length=40)]
    kind: Annotated[str | None, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")] = None
    # Kullanicinin kendi isareti: hizmet (True) ya da urun (False); bossa addan ve turden bulunur (item_nature)
    service: bool | None = None
    specs: Annotated[list[Spec], Field(max_length=MAX_SPECS)] = []
    minutes: int | None = None
    unit: Annotated[str | None, Field(max_length=12)] = None   # serbest kisa metin; oneri: item_unit (083)
    price_try: Annotated[int | None, Field(ge=0, le=1_000_000)] = None
    stock: Annotated[int | None, Field(ge=0, le=MAX_STOCK)] = None   # siparis icin; yoksa sinirsiz
    rent_units: Annotated[int | None, Field(ge=1, le=MAX_RENT_UNITS)] = None   # kiralik: kac tane var (gunluk)
    variants: Annotated[list[Variant], Field(max_length=10)] = []
    photo: ImageId | None = None   # isletmenin yukledigi gorsel (086)
    seats: Annotated[int | None, Field(ge=1, le=MAX_SEATS)] = None   # grup hizmeti: ayni saatte en cok kac kisi (105)
    when: When | None = None       # yalniz bu gun ve saatlerde verilir (105)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_name(v)

    @field_validator("minutes")
    @classmethod
    def _min(cls, v: int | None) -> int | None:
        return _check_minutes(v)

    @field_validator("unit")
    @classmethod
    def _unit(cls, v: str | None) -> str | None:
        """Listedeki birimler oneridir; isletme kendi birimini yazabilir ("tabak", "yarım gün", "100 gr")."""
        if not (v or "").strip():
            return None
        if (u := clean_unit(v, actions.page_setup().units)) is None:
            raise ValueError("birim kısa bir sözcük olmalı (örn: kg, tabak, yarım gün)")
        return u

    @model_validator(mode="after")
    def _variants(self):
        names = [fold(x.name) for x in self.variants]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: aynı seçenek iki kez yazılmış")
        labels = [fold(x.label) for x in self.specs]
        if len(set(labels)) != len(labels):
            raise ValueError(f"{self.name}: aynı özellik iki kez yazılmış")
        return self

    def orderable(self) -> list[dict]:
        """Siparisle alinabilen kalemler (secenek ayri kalem; fiyat/stok secenekten, yoksa ana kalemden)."""
        base = {**({"unit": self.unit} if self.unit else {})}
        if not self.variants:
            return [{"name": self.name, **base, **_price(self.price_try),
                     **({"stock": self.stock} if self.stock is not None else {})}]
        return [{"name": f"{self.name} · {v.name}", **base,
                 **_price(v.price_try if v.price_try is not None else self.price_try),
                 **({"stock": v.stock} if v.stock is not None else {})} for v in self.variants]

    def rentable(self) -> list[dict]:
        """Gun araligiyla kiralanabilen kalem (fiyat gunluktur; secenekler kiralamada ayri kalem olmaz)."""
        if not self.rent_units:
            return []
        return [{"name": self.name, "units": self.rent_units, **_price(self.price_try)}]

    def bookable(self) -> list[dict]:
        """Randevuyla alinabilen kalemler (secenekler ayri kalem: "Saç boyama · Uzun saç")."""
        rules = {**({"seats": self.seats} if (self.seats or 1) > 1 else {}), **({"when": w} if self.when and (w := self.when.config()) else {})}
        if not self.variants:
            return [{"name": self.name, "minutes": self.minutes, **_price(self.price_try), **rules}] if self.minutes else []
        out = []
        for v in self.variants:
            m = v.minutes or self.minutes
            if m:
                out.append({"name": f"{self.name} · {v.name}", "minutes": m,
                            **_price(v.price_try if v.price_try is not None else self.price_try), **rules})
        return out


def _price(p: int | None) -> dict:
    return {"price_try": p} if p is not None else {}


class Break(_M):
    from_: Annotated[str, Field(alias="from", pattern=_HHMM)]
    to: Annotated[str, Field(pattern=_HHMM)]
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Place(_M):
    city: Annotated[str, Field(min_length=1, max_length=80)]
    district: Annotated[str, Field(min_length=1, max_length=80)]
    neighborhood: Annotated[str | None, Field(max_length=80)] = None


class Contact(_M):
    """Sayfadaki iletisim (13.11, 13.13). Isletme sayfasinda telefon gorunur; show_address kapaliysa isletme evden calisiyordur,
    adresi il/ilce duzeyinde kalir (v1.40). Rol sayfasinda neyin gorunecegini kisi secer. Gizlenen bilgi yalniz sahibinin
    formunda durur, sayfanin kaydina yazilmaz (_listing_attrs)."""
    phone: Annotated[str | None, Field(max_length=24)] = None
    address: Annotated[str | None, Field(max_length=160)] = None
    show_phone: bool = True
    show_address: bool = True

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return business_phone(v) if (v or "").strip() else None

    @field_validator("address")
    @classmethod
    def _address(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split())
        if not v:
            return None
        if len(v) < 5:
            raise ValueError("açık adres çok kısa")
        _check_text(v)
        if redact(v) != v or seo.LINKISH.search(v):
            raise ValueError("adres satırına telefon, e-posta ya da bağlantı yazma")
        return v

    def shown(self) -> dict:
        return {k: v for k, v, on in (("phone", self.phone, self.show_phone), ("address", self.address, self.show_address)) if v and on}


_BIZ_PHONE = re.compile(r"[2-5]\d{9}|8[05]\d{8}|444\d{4}")


def business_phone(raw: str) -> str:
    """Isletmenin numarasi: cep, sabit hat, 0850/0800 ya da 444. Tek bicimde saklanir (+90..., 444....)."""
    d = re.sub(r"\D", "", raw or "")
    d = d[4:] if d.startswith("0090") else d[2:] if d.startswith("90") and len(d) == 12 else d[1:] if d.startswith("0") else d
    if not _BIZ_PHONE.fullmatch(d):
        raise ValueError("telefon numarasını kontrol et (örn: 0532 123 45 67, 0362 123 45 67, 444 1 234)")
    return d if len(d) == 7 else "+90" + d


def phone_text(v: str) -> str:
    d = v.removeprefix("+90")
    return f"{d[:3]} {d[3]} {d[4:]}" if len(d) == 7 else f"0{d[:3]} {d[3:6]} {d[6:8]} {d[8:]}"


class Delivery(_M):
    """Siparisin teslim sekli: gelip alma, adrese teslim, kargo. Ucretini isletme yazar (yoksa ucretsiz/konusulur)."""
    kind: Literal[DELIVERY]  # type: ignore[valid-type]
    fee_try: Annotated[int | None, Field(ge=0, le=100_000)] = None


class Resource(_M):
    """Ekipten bir kisi ya da bir kaynak (usta, uzman, saha, oda, arac...). Randevuda secilebilir.
    Yalniz gorunen ad tutulur (soyad, telefon, fotograf yok). skills bossa butun hizmetleri verir;
    days/open/close bossa sayfanin gunleri ve saatleri gecerlidir. Ayni anda tek randevu alir."""
    key: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    name: Annotated[str, Field(min_length=1, max_length=40)]
    title: Annotated[str | None, Field(max_length=40)] = None
    skills: Annotated[list[Annotated[str, Field(min_length=2, max_length=40)]], Field(max_length=30)] = []
    days: Annotated[list[int], Field(max_length=7)] = []
    open: Annotated[str | None, Field(pattern=_HHMM)] = None
    close: Annotated[str | None, Field(pattern=_HHMM)] = None
    prices: dict[Annotated[str, Field(max_length=80)], Annotated[int, Field(ge=0, le=1_000_000)]] = {}   # kisinin kendi fiyati (104)

    @field_validator("name", "title")
    @classmethod
    def _txt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        _check_text(v)
        if redact(v) != v:
            raise ValueError("ekip bilgisinde telefon veya e-posta olamaz")
        return v or None

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d not in range(1, 8) for d in v):
            raise ValueError("gün 1 (Pazartesi) ile 7 (Pazar) arası olmalı")
        return sorted(set(v))

    @model_validator(mode="after")
    def _hours(self):
        if (self.open is None) != (self.close is None):
            raise ValueError(f"{self.name}: açılış ve kapanış birlikte yazılır")
        if self.open and _mins(self.close) - _mins(self.open) < 30:
            raise ValueError(f"{self.name}: kapanış açılıştan en az 30 dakika sonra olmalı")
        return self

    def can(self, names: list[str]) -> bool:
        return can_do(self.skills, names)


class Question(_M):
    """Randevu formunda isletmenin sorusu ("Aracın plakası?", "Kaç kişi geleceksiniz?"). Secenek varsa cevap onlardan biridir.
    Kisisel bilgi ve ozel nitelikli konu sorulamaz (question_guard.json): ad ve numara zaten formdadir."""
    label: Annotated[str, Field(min_length=3, max_length=80)]
    required: bool = False
    options: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=8)] = []

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return _spec_text(v, 80)

    @field_validator("options")
    @classmethod
    def _options(cls, v: list[str]) -> list[str]:
        out = list(dict.fromkeys(_spec_text(x, 40) for x in v))
        if len(out) == 1:
            raise ValueError("soruda en az iki seçenek olsun ya da seçenekleri boş bırak")
        return out

    @model_validator(mode="after")
    def _guard(self):
        from app.agent.templates import refused

        if refused(" ".join((self.label, *self.options))):
            raise ValueError(f"“{self.label}” sorulamaz: kimlik, iletişim, sağlık ve benzeri özel bilgiler randevu formunda istenmez")
        return self


class Extra(_M):
    """Randevuya eklenebilen kucuk is ("Saç bakım maskesi · 100 TL · 10 dk"). only bossa butun hizmetlerle alinir."""
    name: Annotated[str, Field(min_length=2, max_length=40)]
    price_try: Annotated[int | None, Field(ge=0, le=1_000_000)] = None
    minutes: Annotated[int, Field(ge=0, le=240)] = 0
    only: Annotated[list[Annotated[str, Field(min_length=2, max_length=40)]], Field(max_length=30)] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_name(v)

    def fits(self, names: list[str]) -> bool:
        return extra_ok(self.only, names)


class SpecialDay(_M):
    """O gune ozel saat: bayram arifesi, yogun pazar. Kapali gun izin ekranindan yazilir (019)."""
    date: date
    open: Annotated[str, Field(pattern=_HHMM)]
    close: Annotated[str, Field(pattern=_HHMM)]

    @model_validator(mode="after")
    def _order(self):
        if _mins(self.close) - _mins(self.open) < 30:
            raise ValueError(f"{self.date:%d.%m.%Y}: kapanış açılıştan en az 30 dakika sonra olmalı")
        return self


class Rate(_M):
    """Bu gun ve saatlerde fiyat farki: isletme yazar (+20 aksam, -10 sabah)."""
    days: Annotated[list[int], Field(max_length=7)] = []
    from_: Annotated[str, Field(alias="from", pattern=_HHMM)]
    to: Annotated[str, Field(pattern=_HHMM)]
    percent: Annotated[int, Field(ge=-90, le=200)]
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        return _weekdays(v)

    @model_validator(mode="after")
    def _order(self):
        if _mins(self.to) <= _mins(self.from_):
            raise ValueError("fiyat farkında bitiş saati başlangıçtan sonra olmalı")
        if not self.percent:
            raise ValueError("fiyat farkının yüzdesini yaz")
        return self


class Deposit(_M):
    """Kapora: sabit tutar ya da bedelin yuzdesi. Dogrudan isletmenin hesabina odenir."""
    kind: Literal["try", "percent"]
    value: Annotated[int, Field(ge=1, le=100_000)]

    @model_validator(mode="after")
    def _max(self):
        if self.kind == "percent" and self.value > 100:
            raise ValueError("kapora yüzdesi en çok 100 olabilir")
        return self


class DepositAccount(_M):
    """Kaporanin gidecegi hesap; sayfada gorunmez, yalniz randevusu onaylanan musteriye gosterilir."""
    iban: Annotated[str, Field(max_length=60)]
    holder: Annotated[str, Field(min_length=2, max_length=80)]

    @field_validator("iban")
    @classmethod
    def _iban(cls, v: str) -> str:
        v = re.sub(r"[\s.\-]", "", v).upper()
        if not (re.fullmatch(r"TR[0-9]{24}", v) and int(v[4:] + "2927" + v[2:4]) % 97 == 1):   # ISO 13616 saglamasi
            raise ValueError("IBAN hatalı: TR ile başlayan 26 haneyi bankadaki gibi yaz")
        return v

    @field_validator("holder")
    @classmethod
    def _holder(cls, v: str) -> str:
        v = " ".join(v.split())
        _check_text(v)
        return v


def extra_ok(only: list[str], names: list[str]) -> bool:
    """core.booking_extra_ok ile ayni."""
    return not only or any(n in only or n.split(" · ")[0] in only for n in names)


def meet_url(v: str | None) -> str | None:
    """Zoom, Google Meet, Teams... baglantisi; https yoksa eklenir."""
    v = (v or "").strip()
    if not v:
        return None
    v = v if "://" in v else "https://" + v
    try:
        u = urlsplit(v)
        host = (u.hostname or "").lower()
        ok = (u.scheme == "https" and not u.username and u.port is None and len(v) <= 300 and not re.search(r"[\s<>\"']", v)
              and any(host == h or host.endswith("." + h) for h in MEET_HOSTS) and len(u.path) > 1)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("görüşme bağlantısı Zoom, Google Meet, Teams, Webex, Whereby ya da Jitsi adresi olmalı")
    return v


def can_do(skills: list[str], names: list[str]) -> bool:
    """Kaynak bu hizmetlerin hepsini veriyor mu (secenekli kalemde ana ad yeterli). core.booking_res_can ile ayni."""
    return not skills or all(n in skills or n.split(" · ")[0] in skills for n in names)


def res_key(name: str, taken: set[str]) -> str:
    base = (re.sub(r"[^a-z0-9]+", "_", fold(name)).strip("_") or "k")[:34]
    k, i = base, 2
    while k in taken:
        k, i = f"{base}_{i}", i + 1
    return k


class Setup(_M):
    business_name: Annotated[str, Field(min_length=2, max_length=80)]
    business_type: str
    intro: Annotated[str | None, Field(max_length=300)] = None   # kisa tanitim (sayfanin ustunde)
    services: Annotated[list[Service], Field(min_length=1, max_length=30)]
    # Sayfada acik yetenekler: randevu (saat secip istek), teklif (not + numara birakip teklif/bilgi istemek)
    capabilities: Annotated[list[Literal[CAPABILITIES]], Field(min_length=1, max_length=len(CAPABILITIES))] = ["booking"]  # type: ignore[valid-type]
    days: Annotated[list[int], Field(min_length=1, max_length=7)]
    open: Annotated[str, Field(pattern=_HHMM)]
    close: Annotated[str, Field(pattern=_HHMM)]
    break_: Annotated[Break | None, Field(alias="break")] = None
    step: Literal[10, 15, 20, 30, 60] = 30
    capacity: Annotated[int, Field(ge=1, le=20)] = 1
    horizon_days: Literal[7, 14, 30, 60] = 14
    min_notice: Literal[0, 30, 60, 120, 1440] = 60
    cancel_notice: Literal[0, 120, 1440, 2880] = 0   # musteri onayli randevuyu en gec bu kadar kala iptal eder / degistirir (104)
    auto: bool = False   # kendiliginden onay: yalniz isletmenin acik secimi
    questions: Annotated[list[Question], Field(max_length=MAX_QUESTIONS)] = []
    online: Annotated[list[Annotated[str, Field(min_length=2, max_length=40)]], Field(max_length=30)] = []   # cevrim ici verilen sunulanlar
    meet_url: Annotated[str | None, Field(max_length=300)] = None   # sayfada gorunmez; yalniz onayli randevunun musterisine
    extras: Annotated[list[Extra], Field(max_length=MAX_EXTRAS)] = []      # 105: ek hizmetler
    special: Annotated[list[SpecialDay], Field(max_length=30)] = []        # o gune ozel saat
    rates: Annotated[list[Rate], Field(max_length=5)] = []                 # saate gore fiyat farki
    gap: Literal[0, 5, 10, 15, 30, 60] = 0                                 # iki randevu arasi hazirlik
    repeat_max: Literal[0, 4, 8, 12] = 0                                   # duzenli randevu: bir kerede en cok
    waitlist: bool = False                                                 # dolu gune bekleme listesi
    deposit: Deposit | None = None                                         # kapora (sayfada yazar)
    deposit_account: DepositAccount | None = None                          # sayfada gorunmez; yalniz onayli randevunun musterisine
    resources: Annotated[list[Resource], Field(max_length=20)] = []   # ekip/kaynak (randevuda secilebilir)
    delivery: Annotated[list[Delivery], Field(max_length=3)] = []      # siparis: teslim sekilleri
    place: Place
    contact: Contact | None = None
    logo: ImageId | None = None       # sayfanin gorselleri (086); kalemlerinki Service.photo
    cover: ImageId | None = None
    license_no: Annotated[str | None, Field(max_length=60)] = None    # turun istedigi sicil numarasi (107); sayfada gorunur
    # Arama motorlarinda gorunsun mu: yayinla adiminda ayri satir, isaretli gelir; ozel nitelikli rolde yok sayilir
    search: bool = True
    # Arama basligi ve aciklamasi (13.13): model onerir, sahibi gorur ve onaylar; bossa kuralla kurulur
    seo_title: Annotated[str | None, Field(max_length=120)] = None
    seo_description: Annotated[str | None, Field(max_length=300)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)

    @field_validator("seo_title", "seo_description")
    @classmethod
    def _seo(cls, v: str | None, info) -> str | None:
        if not v or not v.strip():
            return None
        return seo.check_title(v) if info.field_name == "seo_title" else seo.check_description(v)

    @field_validator("business_name")
    @classmethod
    def _bn(cls, v: str) -> str:
        v = " ".join(v.split())
        _check_text(v)
        if redact(v) != v:
            raise ValueError("işletme adında telefon veya e-posta olamaz")
        return v

    @field_validator("intro")
    @classmethod
    def _intro(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split())
        if not v:
            return None
        _check_text(v)
        if redact(v) != v:
            raise ValueError("tanıtımda telefon veya e-posta olamaz")
        return v

    @field_validator("license_no")
    @classmethod
    def _license(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split())
        if not v:
            return None
        _check_text(v)
        if not re.search(r"\d", v) or not re.fullmatch(r"[\w .,/()-]{2,60}", v):
            raise ValueError("sicil numarasında en az bir sayı olmalı")
        return v

    @field_validator("meet_url")
    @classmethod
    def _meet(cls, v: str | None) -> str | None:
        return meet_url(v)

    @field_validator("business_type")
    @classmethod
    def _bt(cls, v: str) -> str:
        if v != OTHER_TYPE and not KEY_RE.match(v):
            raise ValueError("işletme türü geçersiz")
        return v

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d not in range(1, 8) for d in v):
            raise ValueError("gün 1 (Pazartesi) ile 7 (Pazar) arası olmalı")
        return sorted(set(v))

    @model_validator(mode="after")
    def _hours(self):
        o, c = _mins(self.open), _mins(self.close)
        if c - o < 30:
            raise ValueError("kapanış açılıştan en az 30 dakika sonra olmalı")
        if self.break_:
            b0, b1 = _mins(self.break_.from_), _mins(self.break_.to)
            if not (o < b0 < b1 < c):
                raise ValueError("ara, çalışma saatlerinin içinde olmalı")
        names = [fold(s.name) for s in self.services]
        if len(set(names)) != len(names):
            raise ValueError("aynı hizmet iki kez yazılmış")
        self.capabilities = list(dict.fromkeys(self.capabilities))
        self._check_resources({s.name for s in self.services})
        kinds = [d.kind for d in self.delivery]
        if len(set(kinds)) != len(kinds):
            raise ValueError("aynı teslim şekli iki kez yazılmış")
        if "order" in self.capabilities and not self.delivery:
            self.delivery = [Delivery(kind="pickup")]
        if "rental" in self.capabilities and not self.rentable():
            raise ValueError("kiralama açık: en az bir şeyin yanına kiralık adedini yaz ya da kiralamayı kapat")
        if "booking" in self.capabilities:
            items = self.bookable()
            if not items:
                raise ValueError("randevu için en az bir hizmetin süresini seç")
            if max(x["minutes"] for x in items) > c - o:
                raise ValueError("bir hizmetin süresi çalışma saatlerinden uzun")
            asked = [fold(q.label) for q in self.questions]
            if len(set(asked)) != len(asked):
                raise ValueError("aynı soru iki kez yazılmış")
            timed = {s.name for s in self.services if s.bookable()}
            self.online = [n for n in dict.fromkeys(self.online) if n in timed]   # adi degisen ya da kalkan hizmet dusurulur
            if self.online and not self.meet_url:
                raise ValueError("çevrim içi hizmet için görüşme bağlantını yaz")
            if self.deposit and not self.deposit_account:
                raise ValueError("kapora için IBAN ve alıcı adını yaz")
            names = {x["name"] for x in items}
            for e in self.extras:
                e.only = [n for n in dict.fromkeys(e.only) if n in timed]
            if len({fold(e.name) for e in self.extras}) != len(self.extras):
                raise ValueError("aynı ek hizmet iki kez yazılmış")
            if len({d.date for d in self.special}) != len(self.special):
                raise ValueError("aynı özel gün iki kez yazılmış")
            self.special = sorted((d for d in self.special if d.date >= datetime.now(TZ).date()), key=lambda d: d.date)
            for r in self.resources:
                r.prices = {k: v for k, v in r.prices.items() if k in names and r.can([k])}
        city = self.place.city
        if city not in IL.values():
            raise ValueError("il bulunamadı")
        if tr_areas.available():
            d = tr_areas.canonical_district(city, self.place.district)
            if not d:
                raise ValueError("ilçe bulunamadı")
            self.place.district = d
            if self.place.neighborhood:
                n = tr_areas.canonical_neighborhood(city, d, self.place.neighborhood)
                if not n:
                    raise ValueError("mahalle bulunamadı")
                self.place.neighborhood = n
        return self

    def _check_resources(self, services: set[str]) -> None:
        names = [fold(r.name) for r in self.resources]
        if len(set(names)) != len(names):
            raise ValueError("ekipte aynı ad iki kez yazılmış")
        taken: set[str] = set()
        for r in self.resources:
            bad = [x for x in r.skills if x not in services]
            if bad:
                raise ValueError(f"{r.name}: listede olmayan hizmet: {bad[0]}")
            r.skills = list(dict.fromkeys(r.skills))
            if not r.key or r.key in taken:   # anahtar sabit kalir: eski randevular ayni kisiye bagli kalir
                r.key = res_key(r.name, taken)
            taken.add(r.key)
        if "booking" in self.capabilities and self.resources:
            items = [x["name"] for x in self.bookable()]
            if not any(r.can([n]) for r in self.resources for n in items):
                raise ValueError("ekipten hiç kimse randevulu hizmetleri vermiyor")

    def limit(self) -> None:
        """Turun kisitlari (107, app/limits.py): fiyatin kapali oldugu meslekte fiyat alanlari kayda girmez, metinde de
        yazilamaz; sicil numarasi yalniz isteyen turde durur. Kaydeden ve gosteren her yol buradan gecer."""
        if self.business_type == OTHER_TYPE:
            self.business_type = limits.find_type(self.business_name, [s.name for s in self.services]) or OTHER_TYPE
        if not catalog_license(self.business_type):
            self.license_no = None
        if "price" not in closed_in(self.business_type):
            return
        for s in self.services:
            s.price_try = None
            for v in s.variants:
                v.price_try = None
        for e in self.extras:
            e.price_try = None
        for r in self.resources:
            r.prices = {}
        for d in self.delivery:
            d.fee_try = None
        self.rates, self.deposit, self.deposit_account = [], None, None
        if bad := limits.money_text(self.business_name, self.intro, self.seo_title, self.seo_description, *(x.name for s in self.services for x in (s, *s.variants)),
                                    *(e.name for e in self.extras)):
            raise FlowError(f"{limits.NO_PRICE} Şu yazıyı değiştir: “{bad[:80]}”", 422)

    def bookable(self) -> list[dict]:
        return [x for s in self.services for x in s.bookable()]

    def offerings(self) -> list[dict]:
        """Sayfada gorunen sunulanlar (ad, birim, fiyat, sure, secenekler)."""
        out = []
        for s in self.services:
            d = s.model_dump(exclude_none=True)
            if not d.get("variants"):
                d.pop("variants", None)
            else:
                d["variants"] = [v.model_dump(exclude_none=True) for v in s.variants]
            if not d.get("specs"):
                d.pop("specs", None)
            d.pop("when", None)
            if s.when and (w := s.when.config()):
                d["when"] = w
            out.append(d)
        return out

    def images(self) -> dict[str, str]:
        """Sayfanin basindaki gorseller."""
        return {k: v for k, v in (("logo", self.logo), ("cover", self.cover)) if v}

    def order_config(self) -> dict | None:
        """Veritabaninin siparis denetimi (core.request_order) icin: yalniz siparis aciksa."""
        if "order" not in self.capabilities:
            return None
        return {"items": [x for s in self.services for x in s.orderable()][:60],
                "delivery": [d.model_dump(exclude_none=True) for d in self.delivery]}

    def rentable(self) -> list[dict]:
        return [x for s in self.services for x in s.rentable()]

    def rental_config(self) -> dict | None:
        """Veritabaninin kiralama denetimi (core.request_rental) icin: yalniz kiralama aciksa."""
        if "rental" not in self.capabilities:
            return None
        return {"items": self.rentable(), "horizon_days": max(self.horizon_days, 30),
                "min_notice": self.min_notice, "max_days": RENT_MAX_DAYS,
                **({"cancel_notice": self.cancel_notice} if self.cancel_notice else {})}

    def booking_config(self) -> dict | None:
        """Veritabaninin randevu denetimi (core.request_booking) icin: yalniz randevu aciksa."""
        if "booking" not in self.capabilities:
            return None
        # Kayit herkese acik dugumde durur: gizlenen iletisim ve gorseller buraya girmez, acilanlar kendi alanindadir
        return {**{k: v for k, v in self.config().items() if k not in ("contact", "logo", "cover", "meet_url", "deposit_account", "license_no")}, "services": self.bookable()}

    def config(self) -> dict:
        """Kurulum formunun kaydi (formu yeniden doldurur)."""
        out = {
            "business_type": self.business_type, "services": self.offerings(), "capabilities": self.capabilities,
            **({"intro": self.intro} if self.intro else {}),
            "days": self.days, "open": self.open, "close": self.close, "step": self.step,
            "capacity": len(self.resources) if self.resources else self.capacity,
            "horizon_days": self.horizon_days, "min_notice": self.min_notice, "search": self.search,
            **({"license_no": self.license_no} if self.license_no else {}),
            **({"seo_title": self.seo_title} if self.seo_title else {}),
            **({"seo_description": self.seo_description} if self.seo_description else {}),
        }
        if self.cancel_notice:
            out["cancel_notice"] = self.cancel_notice
        if self.auto:
            out["auto"] = True
        if self.questions:
            out["questions"] = [q.model_dump(exclude_defaults=True) for q in self.questions]
        if self.online:
            out["online"] = self.online
        if self.meet_url:
            out["meet_url"] = self.meet_url
        if self.extras:
            out["extras"] = [e.model_dump(exclude_none=True, exclude_defaults=True) for e in self.extras]
        if self.special:
            out["special"] = [d.model_dump(mode="json") for d in self.special]
        if self.rates:
            out["rates"] = [x.model_dump(by_alias=True) for x in self.rates]
        out |= {k: v for k in ("gap", "repeat_max", "waitlist") if (v := getattr(self, k))}
        if self.deposit:
            out["deposit"] = self.deposit.model_dump()
        if self.deposit_account:
            out["deposit_account"] = self.deposit_account.model_dump()
        if self.delivery:
            out["delivery"] = [d.model_dump(exclude_none=True) for d in self.delivery]
        if self.resources:
            out["resources"] = [r.model_dump(exclude_none=True, exclude_defaults=True) | {"key": r.key, "name": r.name}
                                for r in self.resources]
        if self.break_:
            out["break"] = {"from": self.break_.from_, "to": self.break_.to}
        if self.contact and (self.contact.phone or self.contact.address):
            out["contact"] = self.contact.model_dump(exclude_none=True)
        return out | self.images()


# Kurulum formunun alanlari, hata iletisinde gecen adlariyla (setup_error)
_FIELD_TR = {"business_name": "Sayfa adı", "intro": "Tanıtım", "services": "Sundukların", "capabilities": "Ne yapılabilsin", "days": "Günler",
             "open": "Açılış saati", "close": "Kapanış saati", "break": "Ara", "resources": "Ekip", "delivery": "Teslim", "place": "Konum",
             "contact": "İletişim", "phone": "telefon", "address": "açık adres", "name": "ad", "minutes": "süre", "unit": "birim",
             "price_try": "fiyat", "stock": "stok", "rent_units": "kiralık adedi", "variants": "seçenekler", "specs": "özellikler",
             "label": "özellik adı", "v": "değer", "fee_try": "teslim ücreti", "title": "unvan", "skills": "yaptığı işler",
             "license_no": "Sicil numarası", "seo_title": "Arama başlığı", "seo_description": "Arama açıklaması", "logo": "Logo", "cover": "Kapak görseli", "photo": "görsel",
             "questions": "Müşteriye sorular", "options": "seçenekler", "meet_url": "Görüşme bağlantısı", "online": "Çevrim içi hizmetler",
             "prices": "kişinin fiyatı", "extras": "Ek hizmetler", "special": "Özel günler", "rates": "Saate göre fiyat", "percent": "yüzde",
             "seats": "kişi sayısı", "date": "tarih", "from": "başlangıç", "to": "bitiş", "gap": "Randevu arası", "repeat_max": "Düzenli randevu", "deposit": "Kapora", "value": "tutar",
             "deposit_account": "Kapora hesabı", "iban": "IBAN", "holder": "alıcı adı", "cancel_notice": "İptal süresi", "auto": "Kendiliğinden onay"}


def setup_error(x: dict, raw: dict) -> str:
    """Form denetiminin tek hatasi, neyin duzeltilecegini soyleyerek. Kuralin kendi cumlesi varsa odur."""
    msg = str(x.get("msg", ""))
    if x.get("type") == "value_error":
        return msg.removeprefix("Value error, ")
    names, at = [], raw
    for p in x.get("loc") or ():
        at = at[p] if isinstance(at, list) and isinstance(p, int) and p < len(at) else at.get(p) if isinstance(at, dict) else None
        if isinstance(p, int):
            if isinstance(at, dict) and (n := at.get("name") or at.get("label")):
                names[-1:] = [str(n)[:40]]
        elif p in _FIELD_TR:
            names.append(_FIELD_TR[p])
    ctx = x.get("ctx") or {}
    why = {"string_too_short": "eksik ya da çok kısa", "missing": "eksik", "too_short": "boş olamaz",
           "string_too_long": f"en çok {ctx.get('max_length')} karakter olabilir", "too_long": f"en çok {ctx.get('max_length')} tane olabilir",
           "greater_than_equal": f"en az {ctx.get('ge')} olmalı", "less_than_equal": f"en çok {ctx.get('le')} olabilir"}.get(x.get("type"), "geçerli değil")
    return f"{', '.join(names) or 'Form'}: {why}"


async def resolve_type(conn: AsyncConnection, owner_id: UUID, text: str, hint: str | None = None) -> str:
    """Isletme turu: once katalog (model cagrilmaz; cumle, yoksa modelin verdigi konu), uyan yoksa model
    turu o anda kurar."""
    bt = guess_type(text)
    if bt == OTHER_TYPE and hint:
        bt = guess_type(hint)
    if bt == OTHER_TYPE and says_trade(text) and (
            t := await build_type(conn, owner_id, None, text, route=KIND, business=True, candidates=type_candidates(text))):
        bt = t.key
    return bt


MAX_SUGGEST = 6


def type_candidates(text: str) -> list[Type]:
    """Isletmenin adindan ve tanitimindan yakin turler (katalogdan, model cagrilmaz), en iyi uyan once. Urun
    turleri (konut, gömlek) ve yalniz ust kategori olanlar ("Teknik servis") isletme turu degildir."""
    out = [t for t in matches(text) if (t.words or t.business_words) and not (t.fields and "sell_asset" in t.routes)
           and not is_generic(t.label)]
    return out[:MAX_SUGGEST]


async def type_suggest(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, name: str, intro: str = "",
                       own: str = "", items: list[str] | None = None) -> dict:
    """Sayfanin adina ve tanitimina gore isletme turu onerileri. Kural katalogdan yakin turleri bulur; model
    bunlardan birini secer ya da uymuyorsa yeni turu tanimlar (L1; cekirdek denetler). own: isletmenin kendi
    yazdigi tur adi. Ozel nitelikli rolde ya da model yokken yalniz kuralin buldugu turler gelir, secimi kullanici
    yapar. items: sayfada sunulanlarin adlari. Rol ve kisi sayfasinda ad bir insanin adi olabilir: tur bulmaya
    girmez, modele de gitmez. Hicbir sey yazilmaz."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    name, intro, own = (" ".join((x or "").split()) for x in (name, intro, own))
    if is_role_page(r["constraints"] or {}, r["role_name"]):
        name = ""
    said = ", ".join(" ".join(x.split())[:40] for x in (items or [])[:8] if x.strip())
    text = ". ".join(x for x in (own, name, intro, said) if x)
    if len(text) < 2:
        raise FlowError("önce sayfanın adını ya da ne yaptığını yaz", 422)
    found = type_candidates(own) or type_candidates(text) if own else type_candidates(text)
    pick = None
    if not r["role_sensitive"]:
        pick = await build_type(conn, owner_id, intent_id, text, hint=own or None, route=KIND, business=True,
                                candidates=found)
    if pick is not None:
        found = [pick, *[t for t in found if t.key != pick.key]][:MAX_SUGGEST]
    await pagelearn.warm(conn, [t.key for t in found])
    return {"types": [type_choice(t, text) for t in found], "pick": pick.key if pick else None}


def item_nature(name: str | None, kind: Type | None = None, page: Type | None = None) -> bool | None:
    """Kalem hizmet mi (True), urun mu (False)? Hepsi veriden gelir, model cagrilmaz: hizmet sozcukleri, sayfanin turundeki
    kayit, kalemin kendi turu (alinip satiliyorsa urun: gomlek, otomobil; alanlari olan oburleri hizmettir: protez tirnak),
    ve urun satmayan bir turun hazir sunulani. Hicbiri soylemiyorsa None: formda kullanici isaretler."""
    if is_service(name):
        return True
    if (goods := offer_goods(name, page)) is not None:
        return not goods
    if kind and any(actions.is_listing(x) for x in kind.routes):
        return False
    if kind and fields_for(kind.key):
        return True
    if page and fold(name) in {fold(n) for n, _ in offers_for(page)} and not _sells_goods(page, name):
        return True
    return None


def _sells_goods(t: Type, name: str | None) -> bool:
    """Bu tur ya da kalem icin urun modulleri (siparis, kiralama) onerilir miydi?"""
    caps = modules.suggest(t.capabilities, f"{fold(t.label)} {' '.join(t.business_words)} {fold(name)}")
    return any(m.goods for c in caps if (m := modules.get(c)))


def type_choice(t: Type, text: str = "") -> dict:
    hours = pagelearn.get(t.key).hours
    return {"key": t.key, **({"hours": hours} if hours else {}), "label": ({"i": "İ", "ı": "I"}.get(t.label[:1]) or t.label[:1].upper()) + t.label[1:],
            "services": [{"name": n, "minutes": m, **({} if (s := item_nature(n, kind_for(n), t)) is None else {"service": s}),
                          **({"unit": u} if (u := item_unit(n, t, kind_for(n))) else {})} for n, m in offers_for(t)],
            "suggested": suggested_caps(t.key, text), **({"limits": x} if (x := limits.of_type(t.key)) else {})}


def suggested_caps(bt: str | None, text: str = "") -> list[str]:
    """Bu tur ve cumle icin onerilen sayfa yetenekleri (model cagrilmaz): turun katalogdaki yetenekleri ya da ayni turdeki
    isletmelerin cogunun actiklari, ve cumledeki sozcukler. Tur bilinmiyor ve cumlede ipucu yoksa randevu + mesaj."""
    t = get_type(bt)
    learned = [c for c in pagelearn.get(bt).caps if c in CAPABILITIES]
    if learned:
        return modules.suggest(frozenset(learned), fold(text))
    words = " ".join(filter(None, [fold(text), fold(t.label) if t else "", " ".join(t.business_words) if t else "",
                                   (bt or "").replace("_", " ")]))
    caps = modules.suggest(t.capabilities if t else frozenset(), words)
    if caps == [k for k in caps if modules.get(k) and modules.get(k).last] and not t:
        return ["booking", *caps]
    return caps


def defaults(text: str, place: dict | None, bt: str | None = None) -> dict:
    """Bos form: isletme turu cumleden; cumlede gecen hizmet (yoksa turun ilk hizmeti) secili. Gun ve
    saatler ayni turdeki isletmelerden ogrenilen, yoksa sayfa kurma isleminin kaydindaki (081).
    Acik yetenekler turun ve cumlenin onerisi (modul kaydi); kullanici kurulum kartinda degistirir."""
    bt = bt or guess_type(text)
    t = get_type(bt)
    svc = offers_for(t) if t else ()
    said = [(n, m) for n, m in svc if fold(n) in fold(text)]
    caps = suggested_caps(bt, text)
    picked = [{"name": n, "minutes": m, **({"unit": u} if (u := item_unit(n, t, kind_for(n))) else {}),
               **({"rent_units": 1} if "rental" in caps else {})} for n, m in (said or svc)[:1]]
    return {"business_name": "", "business_type": bt, "services": picked, "capabilities": caps,
            **page_hours(bt), "break": None,
            "place": {k: v for k, v in (place or {}).items() if k in ("city", "district", "neighborhood") and v}}


def page_hours(bt: str | None = None) -> dict:
    """Bos formun gun, saat ve randevu ayarlari."""
    x = pagelearn.get(bt)
    return {**actions.page_setup().hours, **x.hours, **({"step": x.step} if x.step else {})}


def page_units(bt: str | None = None) -> list[str]:
    """Fiyat birimleri: ayni turdeki isletmelerin kullandiklari once."""
    return list(dict.fromkeys([*pagelearn.get(bt).units, *actions.page_setup().units]))


def catalog(current_type: str | None = None, text: str = "") -> list[dict]:
    """Formdaki isletme turleri: bu isletmenin turu + sayfanin adina ve tanitimina uyanlar + Diger. Sabit liste
    yoktur; form ad ya da tanitim degistikce type_suggest ile yeniden sorar."""
    t = get_type(current_type)
    ts = [t] if t and not is_generic(t.label) else []
    ts += [x for x in type_candidates(text) if x not in ts]
    return [type_choice(x) for x in ts] + [{"key": OTHER_TYPE, "label": OTHER_LABEL, "services": []}]


def role_type_guess(label: str) -> str:
    """Rolun adindan tur (katalogdan, model cagrilmaz): tum turlerin business_words kokleri, en uzun kazanir.
    "Meclis üyeliği" -> meclis_uyesi, "Muhtarlık" -> muhtar. Bulunamazsa 'diger'."""
    t = f" {fold(label)} "
    best, best_key = None, OTHER_TYPE
    for st in current_catalog().types.values():
        for stem in st.business_words:
            if f" {stem}" in t:
                score = (len(stem), -st.guess_rank)
                if best is None or score > best:
                    best, best_key = score, st.key
    return best_key


async def role_type(conn: AsyncConnection, owner_id: UUID, role: dict) -> str:
    """Rol sayfasinin turu: once katalog; yoksa (ozel nitelikli olmayan rolde) model turu o anda kurar.
    Kisisel rolde ve ozel nitelikli rolde model cagrilmaz."""

    bt = role_type_guess(role.get("label") or "")
    if bt == OTHER_TYPE and role.get("key") != PERSONAL and not role.get("sensitive"):
        t = await build_type(conn, owner_id, None, str(role.get("label") or ""), route=KIND, business=True)
        bt = t.key if t else OTHER_TYPE
    return bt


def role_draft(place: dict | None, bt: str) -> dict:
    """Rol sayfasinin bos formu: turun konulari/sunulanlari, turun yetenekleri (randevu yoksa yalniz mesaj)."""
    t = get_type(bt)
    d = defaults("", place, bt)
    return {**d, "business_name": "", "capabilities": role_caps(t)}


def role_caps(t: Type | None) -> list[str]:
    """Rol sayfasinda onerilen yetenekler: tur randevuya uygunsa randevu + mesaj, degilse yalniz mesaj."""
    return ["booking", "quote"] if t and "booking" in t.capabilities else ["quote"]


def page_types(current_type: str | None, *, role: bool, text: str = "") -> list[dict]:
    """Formdaki tur onerileri. Isletme sayfasi: addan ve tanitimdan bulunanlar. Rol sayfasi: yalniz rolun turu ve alt turleri
    (kuafor listesi rol sayfasinda cikmaz); tek tur varsa form tur sorusunu hic gostermez."""
    if not role:
        return catalog(current_type, text)
    t = get_type(current_type)
    if not t:
        return []
    kids = [x for x in current_catalog().types.values() if t.key in x.parents and x.offerings]
    return [{**type_choice(x), "label": x.label, "suggested": role_caps(x)} for x in [t, *kids]] + [{"key": OTHER_TYPE, "label": OTHER_LABEL, "services": []}]


def page_profile(role: bool, role_label: str | None, bt: str | None, *, personal: bool = False,
                 find_type: bool = False) -> dict:
    """Formun sozleri: isletme sayfasi musteri ve hizmet konusur; rol sayfasi rolun diliyle (turun
    'audience' adi varsa o: Vatandaslar, Uyeler...) ve konular/talepler uzerinden. personal: kisinin kendi sayfasi
    (gorev yeri ve ekip sorulmaz). find_type: turu belli olmayan rol sayfasinda tur, yazilanlardan bulunur."""
    t = get_type(bt)
    if not role:
        return {"role": False, "find_type": True, "team": True, "audience": "Müşterilerin",
                "name_hint": "Sayfanın adı (örn: Selin Kuaför, Usta Tesisat)",
                "booking_label": "Randevu alınsın", "order_label": "Sipariş verilebilsin",
                "rental_label": "Gün seçip kiralayabilsin",
                "quote_label": "Mesaj / teklif isteği bıraksın", "modules": modules.form_options(role=False),
                "offer_title": "Hizmetlerin ve ürünlerin",
                "offer_help": "Sunduklarını işaretle; istersen fiyatını ve birimini yaz, seçenek ekle. Fiyatı yalnız sen belirlersin.",
                "add_hint": "Listede yoksa hizmet ya da ürün yaz",
                "hours_title": "Çalışma saatleri ve randevu", "place_label": "İşletmenin yeri",
                "sub": "Birkaç seçim yeter. Müşterilerin sayfanda sunduklarını görür; saat seçip randevu ister ya da mesaj bırakır. Her isteği sen yanıtlarsın."}
    who = (t.audience if t and t.audience else "Sayfana gelenler")
    label = role_label or "rolün"
    return {"role": True, "find_type": find_type, "team": not personal, "audience": who,
            "name_hint": ("Sayfanın adı (örn: Ayşe Yılmaz)" if personal else f"Sayfanın adı (örn: Ayşe Yılmaz · {label})")[:80],
            "booking_label": "Görüşme randevusu isteyebilsin", "order_label": "Sipariş verilebilsin",
            "rental_label": "Gün seçip kiralayabilsin",
            "quote_label": "Mesaj / istek bırakabilsin", "modules": modules.form_options(role=True),
            "offer_title": "Sundukların ve konuların" if personal else "Konuların",
            "offer_help": "Sana hangi konularda ulaşılsın? İşaretle ya da kendin ekle. Ücretli bir şey sunuyorsan fiyatını yalnız sen yazarsın.",
            "add_hint": "Hizmet, ürün ya da konu yaz" if personal else "Listede yoksa konu yaz",
            "hours_title": "Görüşme saatleri",
            "place_label": "Bulunduğun yer" if personal else "Görev yerin / bölgen",
            "sub": f"{label} sayfan. {who} {'sunduklarını' if personal else 'konularını'} görür, sana mesaj ya da istek bırakır; istersen görüşme randevusu da açabilirsin. Her isteği sen yanıtlarsın."}


# ---------------------------------------------------------------------------
# Is (niyet) tarafi: isletme sahibinin "Randevu sayfasi" isi
# ---------------------------------------------------------------------------
def offer_draft(draft: dict, caps: list[str] | None, items: list[str] | None) -> dict:
    """Modelin anladigini forma isler: neler yapilacagi (randevu/siparis/mesaj) ve sayilan hizmet/urunler.
    Model yalniz onerir; kullanici formda degistirir. Fiyat hicbir zaman buradan gelmez."""
    caps = [c for c in (caps or []) if c in CAPABILITIES]
    if caps:
        draft["capabilities"] = list(dict.fromkeys(caps if "quote" in caps else [*caps, "quote"]))
    if items:
        timed = "booking" in draft["capabilities"]
        have = {fold(x["name"]) for x in draft["services"]}
        t = get_type(draft["business_type"])
        known = {fold(n): (n, m) for n, m in (offers_for(t) if t else ())}
        for name in items[:8]:
            k = fold(name)
            if k in have:
                continue
            n, m = known.get(k, (name, actions.page_setup().item_minutes))
            u = item_unit(n, t, kind_for(n))
            draft["services"].append({"name": n, "minutes": m if timed else None, **({"unit": u} if u else {})})
            have.add(k)
    if "rental" in draft["capabilities"]:
        for x in draft["services"]:   # kiralik: her biri 1 adetle baslar, isletme formda degistirir
            x.setdefault("rent_units", 1)
    return draft


async def start(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, text: str,
                place: dict | None = None, *, role: dict | None = None, caps: list[str] | None = None,
                items: list[str] | None = None, hint: str | None = None, known: dict | None = None) -> dict:
    """Sayfa isini acar. known: rehberden ustlenilen isletme (tur, ad, telefon, adres); tur sorulmaz, model cagrilmaz. Rol verilmezse 'İşletme' olarak onerilir/eslesir (isletme cumlesinden: tur katalogda
    yoksa tek model cagrisi). Rol verilirse (panelden "Sayfam") o rolun sayfasi olur; hassas rolde model cagrilmaz."""
    s = get_settings()
    r = role or await resolve_role(conn, owner_id, "İşletme", personal_edge=role_edge_id)
    if role is None:
        bt = known["type"] if known else await resolve_type(conn, owner_id, text, hint)
        if bt == OTHER_TYPE and not says_trade(text):
            caps = items = None   # cumle ne yapildigini soylemiyor: modelin yazdigi hizmetler tahmindir, forma girmez
        await pagelearn.warm(conn, [bt])
        draft = offer_draft(defaults(text, place, bt), caps, items)
        if known:
            from app.places.guide import known_draft

            draft = known_draft(draft, known)
    else:
        bt = await role_type(conn, owner_id, role)
        await pagelearn.warm(conn, [bt])
        draft = role_draft(place, bt)
    cons = {"first_message": text, "route": KIND, "facts": {}, "answers": [], "round": 0,
            "sensitive_flag": bool(r.get("sensitive")), "booking_draft": draft,
            **({"page": "role"} if role is not None else {})}
    cur = await conn.execute(
        """INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
           VALUES (%s,%s,%s,'awaiting_user',%s,%s,%s,%s) RETURNING *""",
        (owner_id, r["edge_id"], KIND, PHASE_SETUP, f"Sayfa: {text[:180]}", Jsonb(cons),
         datetime.now(timezone.utc) + timedelta(days=max(s.intent_ttl_days, LIVE_DAYS))),
    )
    row = await cur.fetchone()
    await _event(conn, owner_id, row["id"], "booking_page_started", {"type": cons["booking_draft"]["business_type"]})
    return row


async def page_for_role(conn: AsyncConnection, owner_id: UUID, role_key: str, personal_edge: UUID | None) -> UUID:
    """Rolun sayfasi (panelde "Sayfam"): varsa acik olani, yoksa yenisini acar. Her rolun tek sayfasi olur."""
    from app.agent.roles import PERSONAL_LABEL, user_roles

    rows = await user_roles(conn, owner_id)
    if role_key == PERSONAL and personal_edge is not None:
        role = {"edge_id": personal_edge, "key": PERSONAL, "label": PERSONAL_LABEL, "sensitive": False}
    else:
        row = next((x for x in rows if x["name"] == role_key and x["status"] == "active"), None)
        if row is None:
            raise FlowError("rol bulunamadı (önerilen rolü önce onayla)", 404)
        role = {"edge_id": row["edge_id"], "key": row["name"], "label": row["label"], "sensitive": row["sensitive"]}
    cur = await conn.execute(
        """SELECT id FROM core.intents
            WHERE owner_id = %s AND role_edge_id = %s AND kind = %s
              AND state NOT IN ('closed','failed','expired','cancelled') AND ttl_expires_at > now()
            ORDER BY (phase = %s) DESC, updated_at DESC LIMIT 1""", (owner_id, role["edge_id"], KIND, PHASE_LIVE))
    if found := await cur.fetchone():
        return found["id"]
    row = await start(conn, owner_id, personal_edge, f"{role['label']} {'sayfam' if role['key'] == PERSONAL else 'sayfası'}", None, role=role)
    return row["id"]


def role_ref(edge_id: UUID | str | None) -> str | None:
    """Ayni rolun herkese acik kayitlarini bir araya getiren isaret (rol kenarinin kimligi acik edilmez)."""
    return hashlib.sha256(f"n3-role:{edge_id}".encode()).hexdigest()[:16] if edge_id else None


async def convert(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, place: dict | None = None,
                  caps: list[str] | None = None, items: list[str] | None = None, hint: str | None = None,
                  ask_model: bool = True) -> None:
    """Talep olarak acilmis ama kullanicinin kendi isini sundugu anlasilan isi isletme sayfasina cevirir (sohbette
    "hizmet veriyorum" dedi ya da is sayfasindan istedi). Acilmis teklif baglantilari iptal edilir, yayindaki talep
    kalkar. caps / items / hint: modelin anladigi (start ile ayni kural). ask_model=False: tur yalniz katalogdan."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] == KIND:
        return
    c = dict(r["constraints"] or {})
    place = c.get("place") or _answer_place(c.get("answers", [])) or place
    first = " ".join([c.get("first_message") or r["goal_summary"], *(c.get("said") or [])])[:1000]
    bt = await resolve_type(conn, owner_id, first, hint) if ask_model else guess_type(first)
    if bt == OTHER_TYPE and not says_trade(first):
        caps = items = None
    await pagelearn.warm(conn, [bt])
    c.update({"route": KIND, "booking_draft": offer_draft(defaults(first, place, bt), caps, items),
              "converted_from": r["kind"]})
    c.pop("current_card_id", None)
    from app.agent.match import archive_for_intent

    await archive_for_intent(conn, owner_id, intent_id)
    c.pop("listing_id", None)
    await conn.execute(
        """UPDATE core.auth_tokens SET revoked_at = now()
            WHERE owner_id = %s AND intent_id = %s AND token_type = 'magic_link' AND used_at IS NULL
              AND revoked_at IS NULL""", (owner_id, intent_id))
    role = await resolve_role(conn, owner_id, "İşletme", personal_edge=None)
    await conn.execute(
        """UPDATE core.intents SET kind = %s, phase = %s, state = 'awaiting_user', constraints = %s, role_edge_id = %s,
                  ttl_expires_at = greatest(ttl_expires_at, now() + make_interval(days => %s))
            WHERE id = %s AND owner_id = %s""",
        (KIND, PHASE_SETUP, Jsonb(c), role["edge_id"], LIVE_DAYS, intent_id, owner_id))
    await _event(conn, owner_id, intent_id, "booking_page_converted", {"from": r["kind"]})


def suggests_offer(r: dict) -> bool:
    """Is sayfasi: bu talep aslinda isletmenin randevu vermesi mi (eski, yanlis yola girmis isler)."""
    c = r.get("constraints") or {}
    return r.get("kind") != KIND and is_offer_booking(c.get("first_message") or "")


def _answer_place(answers: list[dict]) -> dict | None:
    for a in answers:
        raw = a.get("raw")
        if isinstance(raw, dict) and raw.get("area_id"):
            return {"city": raw["area_id"], "district": raw.get("district"), "neighborhood": raw.get("neighborhood")}
    return None


async def _intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    cur = await conn.execute(
        """SELECT i.*, e.attributes AS role_attrs, r.name AS role_name, r.attributes ->> 'label' AS role_label,
                  coalesce((r.attributes ->> 'sensitive')::boolean, false) AS role_sensitive
             FROM core.intents i
             LEFT JOIN core.edges e ON e.id = i.role_edge_id AND e.owner_id = i.owner_id
             LEFT JOIN core.nodes r ON r.id = e.target_id
            WHERE i.id = %s AND i.owner_id = %s FOR UPDATE OF i""", (intent_id, owner_id))
    r = await cur.fetchone()
    if not r or r["state"] in ("closed", "failed", "expired", "cancelled"):
        raise FlowError("iş bulunamadı", 404)
    return r


async def _live_listing(conn: AsyncConnection, owner_id: UUID, c: dict) -> dict | None:
    lid = c.get("listing_id")
    if not lid:
        return None
    cur = await conn.execute(
        """SELECT id, attributes FROM core.nodes WHERE id = %s AND owner_id = %s AND kind = 'listing'
              AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz > now()""", (lid, owner_id))
    return await cur.fetchone()


async def _ended_listing(conn: AsyncConnection, owner_id: UUID, c: dict) -> dict | None:
    """Suresi bitmis (kaldirilmamis) sayfa kaydi: yeniden yayin ayni kaydi, ayni adresi kullanir."""
    if not c.get("listing_id"):
        return None
    cur = await conn.execute(
        """SELECT id, attributes FROM core.nodes WHERE id = %s AND owner_id = %s AND kind = 'listing'
              AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz <= now()""", (c["listing_id"], owner_id))
    return await cur.fetchone()


async def _paid_ahead(conn: AsyncConnection, owner_id: UUID, c: dict) -> datetime:
    """Kaldirilan sayfanin erken yenilemeyle kazandigi son gun: odenen sure yeniden yayinda kaybolmaz."""
    cur = await conn.execute("SELECT (attributes ->> 'expires_at')::timestamptz AS at FROM core.nodes WHERE id = %s AND owner_id = %s",
                             (c.get("listing_id"), owner_id))
    r = await cur.fetchone()
    return (r and r["at"]) or datetime.min.replace(tzinfo=timezone.utc)


def _keep_until(expires_at: str) -> datetime:
    """Isin omru: sayfa bittikten sonra da sahibi yenileyebilsin."""
    return datetime.fromisoformat(expires_at) + timedelta(days=ENDED_DAYS)


async def renewal(conn: AsyncConnection, intent_id: UUID, c: dict, live: dict | None, ended: dict | None) -> dict | None:
    """Sahibine yenileme cagrisi: suresi doldu ya da dolmak uzere. Baska zamanda None."""
    at = live or ended
    if at is None:
        return None
    until = datetime.fromisoformat(at["attributes"]["expires_at"])
    left = until - datetime.now(timezone.utc)
    if live and left > timedelta(days=RENEW_DAYS):
        return None
    return {"state": "soon" if live else "ended", "until": until.isoformat(), "days_left": max(0, left.days),
            "open_until": (until + timedelta(days=ENDED_DAYS)).isoformat(), "days": LIVE_DAYS,
            "fee": await fees.view(conn, KIND, intent_id, c, LIVE_DAYS, renew=live is not None)}


async def renew(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, expected_kurus: int | None, *, accept_terms: bool = False) -> dict:
    """Sayfanin suresini uzatir. Yayindayken kalan sureye eklenir; bittiyse son kayitli haliyle ayni adreste yeniden acilir.
    Ucreti varsa krediden duser (yetmiyorsa biten sayfanin ucreti tek basina odenebilir: prepare_payment)."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    c = dict(r["constraints"] or {})
    live, ended = await _live_listing(conn, owner_id, c), await _ended_listing(conn, owner_id, c)
    if await renewal(conn, intent_id, c, live, ended) is None:
        raise FlowError("Sayfanın süresini uzatmak için henüz erken." if live else "Yenilenecek bir sayfa yok.", 409)
    if ended:
        setup = Setup.model_validate(overlay_stock(c["booking"], ended["attributes"]))
        out = await save(conn, owner_id, intent_id, setup, publish=True, accept_terms=accept_terms,
                         expected={(actions.paid_step(KIND) or {}).get("price"): expected_kurus} if expected_kurus else None)
        if not out["published"]:        # belge kontrolu bekleniyor (138)
            return out
        if c.get("booking_edit"):       # bekleyen degisiklikleri yenileme yayina almaz, atmaz da
            await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                               (Jsonb({"booking_edit": c["booking_edit"]}), intent_id, owner_id))
        until = (await _live_listing(conn, owner_id, {"listing_id": out["listing_id"]}))["attributes"]["expires_at"]
    else:
        await fees.settle(conn, KIND, intent_id, c, LIVE_DAYS, expected_kurus, renew=True)
        until = (datetime.fromisoformat(live["attributes"]["expires_at"]) + timedelta(days=LIVE_DAYS)).isoformat()
        await conn.execute("UPDATE core.nodes SET attributes = attributes || %s WHERE id = %s AND owner_id = %s",
                           (Jsonb({"expires_at": until}), live["id"], owner_id))
        await conn.execute("UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, %s) WHERE id = %s AND owner_id = %s",
                           (_keep_until(until), intent_id, owner_id))
    await _event(conn, owner_id, intent_id, "page_renewed", {"listing_id": str((live or ended)["id"]), "until": until})
    return {"published": True, "until": until}


def share_url(listing_id: UUID | str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/is/{listing_id}"


def own_link(url: str) -> str:
    """Sahibin kendi paylastigi bag: k=p isareti kaynagi "kendi linkin" yapar (056)."""
    return url + ("&" if "?" in url else "?") + "k=p"


def is_role_page(c: dict, role_name: str | None) -> bool:
    """Rolun sayfasi mi (panelden "Sayfanı kur"), isletme sayfasi mi? Eski taslaklarda isaret yoktu:
    "<rol> sayfası" ile acilan ve rolu Isletme olmayan is rol sayfasidir."""
    from app.agent.roles import slugify

    if c.get("page") == "role":
        return True
    return str(c.get("first_message", "")).endswith(" sayfası") and role_name != slugify("İşletme")


def shows_contact(r: dict) -> bool:
    """Isletme, yari kurum ya da kurum sayfasi mi (13.11 v1.40)? Oyleyse telefonu gorunur; kisinin rol sayfasinda ve ozel
    nitelikli rolde kural degismez."""
    return not r["role_sensitive"] and not is_role_page(r["constraints"] or {}, r["role_name"])


def _contact_gap(contact: dict | None, r: dict) -> str | None:
    """Telefonsuz isletme sayfasi yayinlanmaz. Onceden gizlenmis numara kendiliginden acilmaz: sahibi formda gorup yayinlar."""
    if not shows_contact(r):
        return None
    if not (contact or {}).get("phone"):
        return "Yayınlamak için müşterinin arayacağı telefonu yaz (“Konum ve iletişim” adımında)."
    if contact.get("show_phone") is False:
        return "İşletme sayfasında telefon görünür. “Konum ve iletişim” adımında numaranı kontrol edip yayınla."
    return None


async def owner_view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    from app.agent.match import received

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    c = r["constraints"] or {}
    live = await _live_listing(conn, owner_id, c)
    ended = None if live else await _ended_listing(conn, owner_id, c)
    terms_ok = ((r["role_attrs"] or {}).get("booking_terms") or {}).get("v") == TERMS_VERSION
    role_label = display(r["role_name"] or "personal", r["role_label"])
    is_role = is_role_page(c, r["role_name"])
    # yayindaki sayfanin bekleyen taslagi varsa form onu doldurur (canli sayfa yayina alinana kadar degismez)
    edit = draft_stock(c["booking_edit"], c.get("booking") or {}, live["attributes"]) \
        if live and c.get("booking_edit") else None
    setup = edit or c.get("booking") or c.get("booking_draft") or defaults(c.get("first_message", ""), None)
    if is_role and not c.get("booking") and setup.get("business_type") == OTHER_TYPE and not setup.get("services"):
        # eski rol taslagi (kuafor formuyla acilmisti): rolun turu katalogdan (model cagrilmaz)
        setup = role_draft(setup.get("place"), role_type_guess(role_label))
    bt = setup.get("business_type")
    from app.agent.orders import business_orders
    from app.agent.reviews import for_business
    from app.places import guide
    from app.screens.setup import setup_steps

    if not edit:   # taslakta stok draft_stock ile geldi
        setup = overlay_stock(setup, (live or ended or {}).get("attributes"))
    # rolun turu belli degilse (Kisisel gibi) tur, isletmede oldugu gibi sunulanlardan ve tanitimdan bulunur
    find = is_role and not r["role_sensitive"] and (r["role_name"] in (None, PERSONAL) or bt == OTHER_TYPE)
    profile = page_profile(is_role, role_label, bt, personal=r["role_name"] in (None, PERSONAL), find_type=find)
    t = get_type(bt)
    said = ". ".join([*([] if is_role else [setup.get("business_name") or ""]), setup.get("intro") or "",
                      *[x.get("name") or "" for x in setup.get("services") or []]])
    await pagelearn.warm(conn, [bt, *[x.key for x in type_candidates(said)]])
    kinds = {}
    for k in dict.fromkeys([bt, *[x.get("kind") for x in setup.get("services") or []]]):
        if k and (info := await kind_info(conn, k)):
            kinds[k] = info
    return {
        "setup": setup,
        # kalem turleri (045): bu sayfadaki turlerin alanlari ve secilebilecek turler (katalogdan)
        "kinds": kinds, "kind_choices": kind_choices(),
        # kalem hizmet mi urun mu (adindan): hizmette stok ve kiralik adet sorulmaz; hepsi hizmetse siparis de onerilmez
        "natures": {x["name"]: n for x in setup.get("services") or []
                    if (n := item_nature(x.get("name"), get_type(x.get("kind")) or kind_for(x.get("name")), t)) is not None},
        "saved": bool(c.get("booking")),
        "profile": profile,
        # kurulum kisa kart adimlari (modul kaydindan) ve bu tur icin onerilen yetenekler
        "steps": setup_steps(setup, profile, type_label=t.label if t else None, delivery_labels=DELIVERY_LABELS,
                             published=live is not None),
        "suggested": role_caps(t) if is_role else suggested_caps(bt, "" if c.get("booking") else c.get("first_message", "")),
        "catalog": page_types(bt, role=is_role and not find, text=said),
        "days": DAY_NAMES, "minutes": list(MINUTES),
        "units": page_units(bt), "hours": page_hours(bt),
        "published": live is not None, "fees": await fees_view(conn, intent_id, c, live),
        "renew": await renewal(conn, intent_id, c, live, ended),
        # bekleyen taslak: canli sayfaya gore degisenler (kalem kalem); yayina alinana kadar musteri eskisini gorur
        "draft": {"changes": changes(overlay_stock(c.get("booking") or {}, live["attributes"]), edit)} if edit else None,
        "url": seo.url_for(live["id"], (live["attributes"] or {}).get("title"), live["attributes"]) if live else None,
        # paylas/kopyala icin: "kendi linkin" isareti (056); bu linkten gelen kisi icin tanitim ucreti dogmaz
        "share_url": own_link(seo.url_for(live["id"], (live["attributes"] or {}).get("title"), live["attributes"]))
        if live else None,
        "listing_id": str(live["id"]) if live else None,
        "until": (live["attributes"] or {}).get("expires_at") if live else None,
        "license": await licenses.page_state(conn, owner_id, bt),      # yayini belge onayina bagli meslekte belgenin durumu (138)
        "terms_needed": not terms_ok, "terms": page_terms(shows_contact(r), bool(r["role_sensitive"])),
        "contact_open": shows_contact(r),    # isletme sayfasi: telefon zorunlu ve gorunur (13.11)
        "role_label": role_label,
        "link_only": bool(r["role_sensitive"]),   # ozel nitelikli rol: yalniz baglantiyla, eslesmede yok
        # arama motoru onayi (13.13): yayindaki sayfada acik mi (onaydan once yayinlanan sayfa: kapali)
        "search_on": ((live["attributes"] or {}).get("search") is True) if live else None,
        "requests": await business_bookings(conn, owner_id, UUID(str(live["id"])) if live else None)
        if live or c.get("listing_id") else [],
        "inquiries": await received(conn, owner_id, intent_id) if c.get("listing_id") else [],
        "orders": await business_orders(conn, owner_id, UUID(str(live["id"])) if live else None)
        if live or c.get("listing_id") else [],
        "delivery_kinds": [{"kind": k, "label": v} for k, v in DELIVERY_LABELS.items()],
        "guide": await guide.of_job(conn, intent_id),
        "reviews": await for_business(conn, owner_id, UUID(str(live["id"])) if live else None),
        "area_source": tr_areas.SOURCE if tr_areas.available() else None,
        # yonetim kaldirdiysa gerekce ve itiraz durumu (017)
        "moderation": (await _moderation(conn, c.get("listing_id"))) if not live else None,
    }


async def _moderation(conn: AsyncConnection, listing_id: str | None) -> dict | None:
    from app.admin import moderation

    m = await moderation(conn, listing_id)
    return {**m, "listing_id": str(listing_id)} if m else None


# ---------------------------------------------------------------------------
# Ucretli form (082): randevu ve kiralama formu ayri bir fiyat kalemidir. Hangi modullerin formu oldugu islem kaydinda
# (adimin `opens` alani), tutari fiyat sozlugundedir. Fiyat acik degilse form ucretsiz acilir. Odenmediyse sayfa yine
# yayindadir; formun ayari `form_locked` altinda durur ve hicbir okuyucu onu gormez.
# ---------------------------------------------------------------------------
FORM_CLOSED = "Bu sayfada şu an randevu alınmıyor."


def form_modules() -> tuple[str, ...]:
    return tuple((actions.opening_step(KIND) or {}).get("opens") or ())


def lock_form(attrs: dict) -> dict:
    """Sayfanin formu kapali hali. Formu olmayan sayfa oldugu gibi doner."""
    keys = form_modules()
    part = {k: attrs[k] for k in keys if k in attrs}
    if not part:
        return attrs
    return {**{k: v for k, v in attrs.items() if k not in keys and k != "form_until"},
            "capabilities": [c for c in attrs.get("capabilities") or [] if c not in keys],
            "form_locked": {**part, "capabilities": attrs.get("capabilities") or list(part)}}


def open_attrs(attrs: dict) -> dict:
    """Kaydin su an gecerli hali: odenen suresi biten form kapali sayilir."""
    until = attrs.get("form_until")
    return lock_form(attrs) if until and datetime.fromisoformat(until) <= datetime.now(timezone.utc) else attrs


def form_open(attrs: dict | None) -> bool:
    a = open_attrs(attrs or {})
    return any(k in a for k in form_modules())


async def form_until(conn: AsyncConnection, intent_id: UUID, c: dict, attrs: dict, live: dict | None,
                     expected_kurus: int | None = None) -> tuple[bool, str | None]:
    """Yazilacak sayfanin formu acik mi ve ne zamana kadar (None: sayfa yayinda kaldikca). Tutar onaylandiysa ve kredi
    yetiyorsa ucret burada, sayfayla ayni islemde duser. Acik form, sayfa duzenlenince kapanmaz."""
    step = actions.opening_step(KIND)
    if step is None or not any(k in attrs for k in form_modules()):
        return True, None
    if live and form_open(live["attributes"]):
        return True, live["attributes"].get("form_until")
    v = await fees.view(conn, KIND, intent_id, c, LIVE_DAYS, step)
    if v["state"] == "due" and expected_kurus is None:
        return False, None
    until = await fees.settle(conn, KIND, intent_id, c, LIVE_DAYS, expected_kurus, step)
    return True, until.isoformat() if until else None


async def fees_view(conn: AsyncConnection, intent_id: UUID, c: dict, live: dict | None) -> dict:
    """Yayin adimindaki ucretler: sayfa (yayindaysa None) ve form. Formun `opens` alani hangi yetenekler icin oldugudur."""
    step = actions.opening_step(KIND)
    form = None
    if step is not None:
        if live and form_open(live["attributes"]):
            form = {"state": "open", "short": step.get("short"), "until": live["attributes"].get("form_until")}
        else:
            form = await fees.view(conn, KIND, intent_id, c, LIVE_DAYS, step)
            # yayindaki sayfada formun kapali durdugu (musteri gormuyor)
            form["locked"] = bool(live) and ("form_locked" in live["attributes"] or any(k in live["attributes"] for k in form_modules()))
        form["opens"] = list(form_modules())
    return {"page": None if live else await fees.view(conn, KIND, intent_id, c, LIVE_DAYS), "form": form}


async def quote_fees(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, business_type: str | None) -> dict:
    """Formda secili ture gore guncel ucretler (kaydetmeden)."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    c = dict(r["constraints"] or {})
    live = await _live_listing(conn, owner_id, c)
    if business_type:
        c["booking"] = {**(c.get("booking") or {}), "business_type": business_type}
    return await fees_view(conn, intent_id, c, live)


async def _payable(conn: AsyncConnection, owner_id: UUID, r: dict) -> tuple[dict | None, dict, dict | None, str | None]:
    """Dogrudan odenecek ucret: yayinda degilse sayfanin, yayindaysa kapali formun. (ucret, adim, yayindaki kayit, engel)"""
    c = r["constraints"] or {}
    live = await _live_listing(conn, owner_id, c)
    if not c.get("booking"):
        return None, {}, live, "Önce sayfanı kur ve kaydet."
    if live is None and (gap := _contact_gap(c["booking"].get("contact"), r)):
        return None, {}, live, gap
    if live is None and (st := await licenses.page_state(conn, owner_id, c["booking"].get("business_type"))) and st["state"] != "active":
        return None, {}, live, st["say"]
    if live is None:
        f = await fees.view(conn, KIND, r["id"], c, LIVE_DAYS)
        return f, actions.paid_step(KIND) or {}, live, None
    step = actions.opening_step(KIND)
    if step is None or form_open(live["attributes"]) or not lock_form(live["attributes"]).get("form_locked"):
        return None, {}, live, None
    return await fees.view(conn, KIND, r["id"], c, LIVE_DAYS, step), step, live, None


async def pay_view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Ucret odeme ekrani (match.pay_view'in sayfa hali)."""
    r = await _intent(conn, owner_id, intent_id)
    c = r["constraints"] or {}
    f, _, live, why = await _payable(conn, owner_id, r)
    s = c.get("booking") or {}
    p = s.get("place") or {}
    fields = [{"label": "Sunduklarım", "value": ", ".join(x["name"] for x in s.get("services") or [])[:200]},
              {"label": "Konum", "value": " / ".join(x for x in (p.get("city"), p.get("district"), p.get("neighborhood")) if x)}]
    terms_ok = ((r["role_attrs"] or {}).get("booking_terms") or {}).get("v") == TERMS_VERSION
    role = display(r["role_name"] or "personal", r["role_label"])
    return {"on": live is not None and f is None, "blocked": why, "fee": f, "terms_needed": not terms_ok,
            "terms": page_terms(shows_contact(r), bool(r["role_sensitive"])), "role_label": role,
            "preview": {"title": s.get("business_name"), "role_label": role, "fields": [x for x in fields if x["value"]]}}


async def prepare_payment(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, accept_terms: bool, expected_kurus: int) -> dict:
    """Ucretin kartla ya da havaleyle odenmesinden once (076, 082). Sayfanin ucretinde yayinlanacak kayit ise yazilir; odeme
    gelince cekirdek tam onu yayinlar. Formun ucretinde yayindaki sayfanin kapali formu acilir (o anki kayitli haliyle)."""
    r = await _intent(conn, owner_id, intent_id)
    c = r["constraints"] or {}
    f, step, live, why = await _payable(conn, owner_id, r)
    if why:
        raise FlowError(why, 409)
    fees.check_payable(f, expected_kurus)
    if live is None:
        await _republish_ok(conn, c)
    await _accept_terms(conn, owner_id, r, accept_terms)
    snap = {"price_key": f["price_key"], "days": LIVE_DAYS}
    if live is not None:
        # Sayfanin yayini ucretsizse formun odenen suresi boyunca sayfa da yayinda kalir
        snap |= {"what": "form", "extend": await _page_free(conn, c)}
        if "form_locked" not in live["attributes"]:       # suresi bitmis form: ayari yerinde duruyor
            await _write_lock(conn, owner_id, live["id"])
    else:
        ended = await _ended_listing(conn, owner_id, c)
        snap |= await _page_snap(conn, r, c, Setup.model_validate(overlay_stock(c["booking"], (ended or {}).get("attributes"))))
        if ended:
            snap["listing_id"] = str(ended["id"])     # odeme gelince ayni sayfa yeniden acilir
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                       (Jsonb({"on_payment": snap}), intent_id, owner_id))
    return {**await fees.order(conn, f, intent_id, c), "label": step.get("short") or f["short"]}


async def _page_snap(conn: AsyncConnection, r: dict, c: dict, setup: Setup) -> dict:
    """Odeme gelince cekirdegin yayinlayacagi sayfa (core.paid_publish). Formun ucreti ayridir: odenmediyse kapali yazilir."""
    attrs = _listing_attrs(setup, r, None)
    is_open, until = await form_until(conn, r["id"], c, attrs, None)
    if is_open and until:
        attrs["form_until"] = until
    return {"name": setup.business_name, "attributes": attrs if is_open else lock_form(attrs), "city": setup.place.city,
            "district": setup.place.district, "phase": PHASE_LIVE}


async def open_form(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, expected_kurus: int | None) -> dict:
    """Yayindaki sayfanin kapali formunu acar: ucret krediden duser (ya da su an ucretsiz / odenmis)."""
    r = await _intent(conn, owner_id, intent_id)
    c = r["constraints"] or {}
    f, step, live, why = await _payable(conn, owner_id, r)
    if why or live is None or f is None:
        raise FlowError(why or "Açılacak bir form yok.", 409)
    until = await fees.settle(conn, KIND, intent_id, c, LIVE_DAYS, expected_kurus, step)
    a = lock_form(live["attributes"])
    a = {**{k: v for k, v in a.items() if k != "form_locked"}, **a["form_locked"], **({"form_until": until.isoformat()} if until else {})}
    if until and until > datetime.fromisoformat(a["expires_at"]) and await _page_free(conn, c):
        a["expires_at"] = until.isoformat()
    await conn.execute("UPDATE core.nodes SET attributes = %s WHERE id = %s AND owner_id = %s", (Jsonb(a), live["id"], owner_id))
    await apply_leaves(conn, live["id"])
    await conn.execute("UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, %s), constraints = constraints - 'on_payment' "
                       "WHERE id = %s AND owner_id = %s", (_keep_until(a["expires_at"]), intent_id, owner_id))
    await _event(conn, owner_id, intent_id, "page_form_opened", {"listing_id": str(live["id"]), "until": a.get("form_until")})
    return {"open": True, "until": a.get("form_until")}


async def _page_free(conn: AsyncConnection, c: dict) -> bool:
    q = await fees.quote(conn, KIND, c)
    return q is None or not q["priced"]       # ucretsiz hak (090) da ucret sayilir: sure onunla uzatilmaz


async def _write_lock(conn: AsyncConnection, owner_id: UUID, listing_id: UUID) -> None:
    """Yazilmis kaydin formunu kapatir (izinler islendikten sonraki haliyle)."""
    cur = await conn.execute("SELECT attributes FROM core.nodes WHERE id = %s AND owner_id = %s FOR UPDATE", (listing_id, owner_id))
    a = lock_form((await cur.fetchone())["attributes"])
    await conn.execute("UPDATE core.nodes SET attributes = %s WHERE id = %s AND owner_id = %s", (Jsonb(a), listing_id, owner_id))


async def _republish_ok(conn: AsyncConnection, c: dict) -> None:
    from app.admin import moderation

    if c.get("listing_id") and await moderation(conn, c["listing_id"]):   # yonetim kaldirdi: yeni sayfa acip atlatilamaz
        raise FlowError("Sayfan inceleme sonucu yayından kaldırıldı. Yeniden yayınlamak için itiraz et.", 403)


async def _accept_terms(conn: AsyncConnection, owner_id: UUID, r: dict, accept: bool) -> None:
    """Sayfa sartlari rol basina bir kez onaylanir."""
    if ((r["role_attrs"] or {}).get("booking_terms") or {}).get("v") == TERMS_VERSION:
        return
    if not accept:
        raise FlowError("önce işletme sayfası şartlarını onayla", 412)
    if r["role_edge_id"]:
        stamp = {"booking_terms": {"v": TERMS_VERSION, "at": datetime.now(timezone.utc).isoformat()}}
        await conn.execute("UPDATE core.edges SET attributes = attributes || %s WHERE id = %s AND owner_id = %s",
                           (Jsonb(stamp), r["role_edge_id"], owner_id))
    await _event(conn, owner_id, r["id"], "booking_terms_accepted", {"version": TERMS_VERSION})


async def save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, setup: Setup, *, publish: bool,
               accept_terms: bool, draft: bool = False, expected: dict[str, int] | None = None) -> dict:
    """draft: yayindaki sayfada degisiklik taslaga yazilir (constraints.booking_edit), canli sayfa degismez;
    "Yayina al" (publish) taslagi canliya gecirir. Yayinda olmayan sayfa zaten taslaktir: draft fark etmez.
    expected: kullanicinin gorup onayladigi ucretler ({fiyat kalemi: kurus}). Sayfanin ucreti onaylanmadan yayin olmaz;
    formun ucreti onaylanmadiysa sayfa formu kapali yayinlanir."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    # Ozel nitelikli rol (siyasi gorev, dernek...): sayfa yalniz baglantiyla acilir; aramada ve eslesmede
    # cikmaz (attributes.unlisted). Model cagrilmaz (tur secimi yalniz katalogdan).
    if setup.business_type != OTHER_TYPE and not await fetch_type(conn, setup.business_type):
        raise FlowError("işletme türü bulunamadı", 422)
    setup.limit()
    await check_specs(conn, setup)
    await check_images(conn, owner_id, intent_id, setup)
    c = dict(r["constraints"] or {})
    cfg = {**setup.config(), "business_name": setup.business_name, "place": setup.place.model_dump(exclude_none=True)}
    if draft and not publish and (live := await _live_listing(conn, owner_id, c)) is not None:
        c["booking_edit"] = cfg
        await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent_id))
        await _event(conn, owner_id, intent_id, "booking_draft_saved", {"services": len(setup.services)})
        return {"saved": True, "published": True, "draft": {"changes": changes(
            overlay_stock(c.get("booking") or {}, live["attributes"]), cfg)}}
    c["booking"] = cfg
    c.pop("booking_draft", None)
    c.pop("booking_edit", None)   # canliya yazilan kayit bekleyen taslagi da kapatir
    c["place"] = {**setup.place.model_dump(exclude_none=True), "by": "user"}
    live = await _live_listing(conn, owner_id, c)
    out = {"saved": True, "published": live is not None}
    if publish and not live:
        await _republish_ok(conn, c)
    # Belge dogrulanmadan yayinlanamayan meslek (138): numara kontrole gider, sayfa taslakta bekler
    if setup.license_no and (wait := await licenses.gate(conn, owner_id, setup.business_type, setup.license_no, live=live is not None)):
        if live:
            raise FlowError(wait, 422)
        out["waiting"], publish = wait, False

    if publish or live:
        if (lic := catalog_license(setup.business_type)) and not setup.license_no:
            raise FlowError(f"Yayınlamak için {lic['label'][:1].lower() + lic['label'][1:]} gerekli. “Sayfa” adımında yaz.", 422)
        if gap := _contact_gap(setup.contact.model_dump() if setup.contact else None, r):
            raise FlowError(gap, 422)
        await _accept_terms(conn, owner_id, r, accept_terms)
        attrs = _listing_attrs(setup, r, live)
        want = expected or {}
        if not live and (paid := await fees.settle(conn, KIND, intent_id, c, LIVE_DAYS,
                                                   want.get((actions.paid_step(KIND) or {}).get("price")))):
            attrs["expires_at"] = max(paid, await _paid_ahead(conn, owner_id, c)).isoformat()
        is_open, until = await form_until(conn, intent_id, c, attrs, live, want.get((actions.opening_step(KIND) or {}).get("price")))
        if until:
            attrs["form_until"] = until
            if datetime.fromisoformat(until) > datetime.fromisoformat(attrs["expires_at"]) and await _page_free(conn, c):
                attrs["expires_at"] = until
        was = ((live or {}).get("attributes") or {}).get("search") is True
        if attrs["search"] != was:
            await _event(conn, owner_id, intent_id, "search_consent", {"on": attrs["search"]})
        if (shows := sorted(attrs.get("contact") or {})) != sorted(((live or {}).get("attributes") or {}).get("contact") or {}):
            await _event(conn, owner_id, intent_id, "contact_consent", {"shows": shows})     # neyin acildigi; numara yazilmaz
        at = live or await _ended_listing(conn, owner_id, c)       # biten sayfa ayni adreste yeniden acilir
        if at:
            await conn.execute(
                "UPDATE core.nodes SET name = %s, attributes = %s, city = %s, district = %s WHERE id = %s AND owner_id = %s",
                (setup.business_name, Jsonb(attrs), setup.place.city, setup.place.district, at["id"], owner_id))
            lid = at["id"]
            from app.stock import (
                note_edit,  # formdan elle degisen stok harekete yazilir (020)
            )

            await note_edit(conn, lid, ((at["attributes"] or {}).get("order") or {}).get("items"))
        else:
            cur = await conn.execute(
                """INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes, city, district)
                   VALUES (%s,'listing',%s,'public','active','user',%s,%s,%s) RETURNING id""",
                (owner_id, setup.business_name, Jsonb(attrs), setup.place.city, setup.place.district))
            lid = (await cur.fetchone())["id"]
            c["listing_id"] = str(lid)
        await apply_leaves(conn, lid)
        if not is_open:
            await _write_lock(conn, owner_id, lid)
        await conn.execute(
            """UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, %s) WHERE id = %s""",
            (_keep_until(attrs["expires_at"]), intent_id))
        await _event(conn, owner_id, intent_id, "booking_page_published",
                     {"listing_id": str(lid), "services": len(setup.services)})
        out.update({"published": True, "url": seo.url_for(lid, setup.business_name, attrs), "listing_id": str(lid),
                    "form_locked": not is_open})
        if seo.indexable(attrs) or was:   # aramaya acik sayfa yayinda ya da degisti / aramadan cekildi (IndexNow)
            from app import indexnow
            indexnow.notify([out["url"]])
        if setup.business_type != OTHER_TYPE:
            await use_type(conn, setup.business_type)   # farkli isletmeler kullandikca ortak listeye gecer
            if not r["role_sensitive"]:
                await pagelearn.observe(conn, setup.business_type, cfg)
        if not r["role_sensitive"]:
            await observe_specs(conn, setup)   # kalem degerleri turun secenekleri olarak buyur (010)
    elif (snap := c.get("on_payment")) and snap.get("what") != "form":
        c["on_payment"] = {**snap, **await _page_snap(conn, r, c, setup)}      # odeme beklerken kaydedilen son hal yayinlanir
    await conn.execute(
        "UPDATE core.intents SET constraints = %s, phase = %s, state = %s WHERE id = %s",
        (Jsonb(c), PHASE_LIVE if out["published"] else PHASE_SETUP,
         "awaiting_external" if out["published"] else "awaiting_user", intent_id))
    if out["published"]:
        await sync_meet(conn, UUID(str(c["listing_id"])))
    return out


async def discard(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Bekleyen taslagi atar: form yeniden canli sayfanin kaydiyla dolar."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    c = dict(r["constraints"] or {})
    if c.pop("booking_edit", None) is not None:
        await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent_id))
        await _event(conn, owner_id, intent_id, "booking_draft_discarded", {})
    return {"discarded": True}


async def preview(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, setup: Setup) -> dict:
    """Musterinin gorecegi sayfa (kaydedilmemis formdan): yayindaki sayfayla ayni yoldan kurulur, hicbir sey
    yazilmaz. Yayinda degilse kayit kimligi yerine isin kimligi kullanilir (istek gonderilemez, yalniz gorunum)."""
    from app.agent.match import listing_face

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    c = r["constraints"] or {}
    if setup.business_type != OTHER_TYPE:
        await fetch_type(conn, setup.business_type)
    setup.limit()
    live = await _live_listing(conn, owner_id, c)
    attrs = _listing_attrs(setup, r, live)
    if live and not (await form_until(conn, intent_id, c, attrs, live))[0]:
        attrs = lock_form(attrs)      # formun ucreti odenmedi: musteri de gormuyor (082)
    n = {"id": live["id"] if live else intent_id, "owner_id": owner_id, "name": setup.business_name,
         "attributes": attrs, "created_at": r["created_at"]}
    x = await listing_face(conn, n)
    x["preview"] = True
    return {"listing": x, "published": live is not None}


def _stocks(cfg: dict) -> dict[str, int | None]:
    out = {}
    for x in cfg.get("services") or []:
        out[x["name"]] = x.get("stock")
        for v in x.get("variants") or []:
            out[f"{x['name']} · {v['name']}"] = v.get("stock")
    return out


def draft_stock(edit: dict, base: dict, live_attrs: dict | None) -> dict:
    """Taslaga yayindaki guncel stok (siparisler dustu); yalniz sahibinin taslakta degistirmedigi kalemlerde.
    Taslakta elle yazilan stok korunur, yayina alininca harekete yazilir (020)."""
    ov, was, mine = _stocks(overlay_stock(edit, live_attrs)), _stocks(base), _stocks(edit)
    keep = {k for k, v in mine.items() if k in was and was[k] != v or k not in was}
    out = []
    for x in edit.get("services") or []:
        x = dict(x)
        if x.get("variants"):
            x["variants"] = [{**v, **({"stock": ov[f"{x['name']} · {v['name']}"]}
                                     if f"{x['name']} · {v['name']}" not in keep
                                     and ov.get(f"{x['name']} · {v['name']}") is not None else {})}
                             for v in x["variants"]]
        elif x["name"] not in keep and ov.get(x["name"]) is not None:
            x["stock"] = ov[x["name"]]
        out.append(x)
    return {**edit, "services": out}


def _money(v) -> str:
    return f"{int(v):,}".replace(",", ".") + " TL" if isinstance(v, (int, float)) else "fiyat yok"


def _item_line(d: dict) -> str:
    parts = [f"{d['minutes']} dk" if d.get("minutes") else None,
             _money(d["price_try"]) + (f" / {d['unit']}" if d.get("unit") else "") if d.get("price_try") is not None else None,
             f"stok {d['stock']}" if d.get("stock") is not None else None]
    return " · ".join(p for p in parts if p) or "ayrıntı yok"


def deposit_text(d: dict | None) -> str | None:
    return None if not d else f"tutarın %{d['value']}'i" if d["kind"] == "percent" else _money(d["value"])


def changes(old: dict, new: dict) -> list[dict]:
    """Taslakla canli sayfa arasindaki farklar, musterinin gordugu dilde: [{op: "~"|"+"|"-", label, detail}].
    Kalemler adiyla eslesir; alan adlari kodda sabit, sektor adi yok (kalemler isletmenin kendi yazdigi)."""
    out: list[dict] = []

    def ch(label: str, detail: str, op: str = "~") -> None:
        out.append({"op": op, "label": label, "detail": detail})

    if old.get("business_name") != new.get("business_name"):
        ch("İşletme adı", f"{old.get('business_name') or '-'} → {new.get('business_name') or '-'}")
    if (old.get("intro") or "") != (new.get("intro") or ""):
        ch("Tanıtım yazısı", "eklendi" if not old.get("intro") else "kaldırıldı" if not new.get("intro") else "değişti")
    if old.get("business_type") != new.get("business_type"):
        to = get_type(new.get("business_type"))
        ch("İşletme türü", to.label if to else OTHER_LABEL)
    o_caps, n_caps = set(old.get("capabilities") or []), set(new.get("capabilities") or [])
    for k in [k for k in CAPABILITIES if k in n_caps - o_caps]:
        ch("Ne sunuyorsun", f"{(modules.get(k).label if modules.get(k) else k)} açıldı", "+")
    for k in [k for k in CAPABILITIES if k in o_caps - n_caps]:
        ch("Ne sunuyorsun", f"{(modules.get(k).label if modules.get(k) else k)} kapandı", "-")
    hours = lambda x: (x.get("open"), x.get("close"), json.dumps(x.get("break"), sort_keys=True))
    if sorted(old.get("days") or []) != sorted(new.get("days") or []) or hours(old) != hours(new):
        br = new.get("break")
        ch("Çalışma saatleri", f"{days_text(new.get('days') or [])} · {new.get('open')}-{new.get('close')}"
           + (f" (ara {br['from']}-{br['to']})" if isinstance(br, dict) else ""))
    po, pn = old.get("place") or {}, new.get("place") or {}
    if po != pn:
        ch("Konum", " / ".join(x for x in (pn.get("city"), pn.get("district"), pn.get("neighborhood")) if x))
    co, cn = (Contact.model_validate(x.get("contact") or {}).shown() for x in (old, new))
    for k, label in (("phone", "Telefon"), ("address", "Açık adres")):
        if co.get(k) != cn.get(k):
            ch(label, (phone_text(cn[k]) if k == "phone" else cn[k]) if cn.get(k) else "sayfada görünmeyecek", "~" if cn.get(k) and co.get(k) else "+" if cn.get(k) else "-")
    for k, label in (("logo", "Logo"), ("cover", "Kapak görseli")):
        if old.get(k) != new.get(k):
            ch(label, "kaldırıldı" if not new.get(k) else "değişti" if old.get(k) else "eklendi", "-" if not new.get(k) else "~" if old.get(k) else "+")
    olds = {fold(x["name"]): x for x in old.get("services") or []}
    news = {fold(x["name"]): x for x in new.get("services") or []}
    for k, x in news.items():
        if k not in olds:
            ch(x["name"], _item_line(x), "+")
            continue
        y = olds[k]
        diffs = []
        if y.get("price_try") != x.get("price_try"):
            diffs.append(f"{_money(y.get('price_try'))} → {_money(x.get('price_try'))}")
        if y.get("minutes") != x.get("minutes"):
            diffs.append(f"{y.get('minutes') or '-'} dk → {x.get('minutes') or '-'} dk")
        if y.get("stock") != x.get("stock"):
            diffs.append(f"stok {y.get('stock') if y.get('stock') is not None else 'sınırsız'} → "
                         f"{x.get('stock') if x.get('stock') is not None else 'sınırsız'}")
        if y.get("unit") != x.get("unit"):
            diffs.append(f"birim {x.get('unit') or '-'}")
        if (y.get("variants") or []) != (x.get("variants") or []):
            diffs.append("seçenekler değişti")
        if y.get("photo") != x.get("photo"):
            diffs.append("görsel " + ("kaldırıldı" if not x.get("photo") else "değişti" if y.get("photo") else "eklendi"))
        if (y.get("specs") or []) != (x.get("specs") or []) or y.get("kind") != x.get("kind") \
                or y.get("rent_units") != x.get("rent_units"):
            diffs.append("özellikler değişti")
        if (y.get("seats") or 1) != (x.get("seats") or 1):
            diffs.append(f"aynı saatte {x.get('seats') or 1} kişi")
        if (y.get("when") or {}) != (x.get("when") or {}):
            diffs.append("verildiği gün ve saat değişti")
        if diffs:
            ch(x["name"], " · ".join(diffs))
    for k, y in olds.items():
        if k not in news:
            ch(y["name"], "sayfadan kalkacak", "-")
    if [fold(x["name"]) for x in old.get("services") or [] if fold(x["name"]) in news] != \
            [k for k in news if k in olds]:
        ch("Sunulanların sırası", "değişti")
    if (old.get("delivery") or []) != (new.get("delivery") or []):
        ch("Teslim şekilleri", ", ".join(DELIVERY_LABELS.get(d["kind"], d["kind"]) for d in new.get("delivery") or []) or "yok")
    team = lambda x: [(r.get("name"), r.get("title"), tuple(r.get("skills") or ()), tuple(r.get("days") or ()),
                       r.get("open"), r.get("close"), tuple(sorted((r.get("prices") or {}).items()))) for r in x.get("resources") or []]
    if team(old) != team(new):
        ch("Ekip", ", ".join(r["name"] for r in new.get("resources") or []) or "kimse yok")
    if (old.get("extras") or []) != (new.get("extras") or []):
        ch("Ek hizmetler", ", ".join(e["name"] for e in new.get("extras") or []) or "yok")
    if (old.get("special") or []) != (new.get("special") or []):
        ch("Özel günler", ", ".join(f"{date.fromisoformat(d['date']):%d.%m.%Y}" for d in new.get("special") or []) or "yok")
    if (old.get("rates") or []) != (new.get("rates") or []):
        ch("Saate göre fiyat", ", ".join(f"{x['from']}-{x['to']} %{x['percent']:+d}" for x in new.get("rates") or []) or "yok")
    if (old.get("repeat_max") or 0) != (new.get("repeat_max") or 0):
        ch("Düzenli randevu", f"en çok {new['repeat_max']}" if new.get("repeat_max") else "kapalı")
    if bool(old.get("waitlist")) != bool(new.get("waitlist")):
        ch("Bekleme listesi", "açık" if new.get("waitlist") else "kapalı")
    if (old.get("deposit"), old.get("deposit_account") if old.get("deposit") else None) != \
            (new.get("deposit"), new.get("deposit_account") if new.get("deposit") else None):
        ch("Kapora", deposit_text(new.get("deposit")) or "yok")
    if (old.get("gap") or 0) != (new.get("gap") or 0):
        ch("Randevu arası", f"{new.get('gap') or 0} dk")
    keys = ("step", "capacity", "horizon_days", "min_notice")
    if any(old.get(k) != new.get(k) for k in keys) or (old.get("cancel_notice") or 0) != (new.get("cancel_notice") or 0):
        ch("Randevu ayarları", "değişti")
    if bool(old.get("auto")) != bool(new.get("auto")):
        ch("Kendiliğinden onay", "açık" if new.get("auto") else "kapalı")
    if (old.get("questions") or []) != (new.get("questions") or []):
        ch("Müşteriye sorular", ", ".join(q["label"] for q in new.get("questions") or []) or "yok")
    if (old.get("online") or [], old.get("meet_url")) != (new.get("online") or [], new.get("meet_url")):
        ch("Çevrim içi görüşme", ", ".join(new.get("online") or []) or "yok")
    if bool(old.get("search", True)) != bool(new.get("search", True)) or \
            (old.get("seo_title"), old.get("seo_description")) != (new.get("seo_title"), new.get("seo_description")):
        ch("Aramada görünme", "açık" if new.get("search", True) else "kapalı")
    return out


# ---------------------------------------------------------------------------
# Kalem turu ve ozellikleri (045): alanlar katalogdan, cevaplar kalemde
# ---------------------------------------------------------------------------
_NUM_TR = re.compile(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$")   # 1.250 / 12.500,5
_NUM = re.compile(r"^\d{1,9}(?:[.,]\d{1,3})?$")


def _number(v: str) -> str | None:
    t = v.replace(" ", "")
    if _NUM_TR.match(t):
        t = t.replace(".", "").replace(",", ".")
    elif _NUM.match(t):
        t = t.replace(",", ".")
    else:
        return None
    return t.rstrip("0").rstrip(".") if "." in t else t


def apply_fields(svc: Service, fields: list) -> None:
    """Kalemin ozelliklerini turun alanlarina gore duzeltir: alan etiketi ve birimi katalogdan, sayi alani
    sayi. Seceneklerden birden cogu secilebilir: bir hizmet hem uzun hem kisa, hem mavi hem kirmizi yapilir. Turde olmayan alan isletmenin kendi alani olur (silinmez)."""
    by = {f.id: f for f in fields}
    for sp in svc.specs:
        f = by.get(sp.k) if sp.k else None
        if not f:
            sp.k = None
            continue
        sp.label, sp.unit = f.label, f.unit
        if f.type == "multi":
            sp.v = sp.v if isinstance(sp.v, list) else [sp.v]
            continue
        if isinstance(sp.v, list) and len(sp.v) == 1:
            sp.v = sp.v[0]
        if f.type == "number":
            if isinstance(sp.v, list):
                raise ValueError(f"{svc.name}: {f.label} için tek değer yaz")
            n = _number(sp.v)
            if n is None:
                raise ValueError(f"{svc.name}: {f.label} sayı olmalı")
            sp.v = n


async def check_specs(conn: AsyncConnection, setup: Setup) -> None:
    """Kaydetmeden once: kalemin turu katalogda yoksa tur dusulur (ozellikleri isletmenin kendi alani olur)."""
    for svc in setup.services:
        if svc.kind and not await fetch_type(conn, svc.kind):
            svc.kind = None
        try:
            apply_fields(svc, fields_for(svc.kind) if svc.kind else [])
        except ValueError as e:
            raise FlowError(str(e), 422) from e


async def check_images(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, setup: Setup) -> None:
    """Sayfada yalniz bu is icin yuklenmis gorseller kullanilir (086); baskasinin kimligi yazilsa da sayfaya girmez."""
    want = {*setup.images().values(), *(s.photo for s in setup.services if s.photo)}
    if not want:
        return
    cur = await conn.execute("SELECT id FROM core.page_images WHERE owner_id = %s AND intent_id = %s AND id = ANY(%s::uuid[])",
                             (owner_id, intent_id, list(want)))
    if want - {str(x["id"]) for x in await cur.fetchall()}:
        raise FlowError("Görsellerden biri artık yok. Yeniden yükleyip tekrar kaydet.", 422)


async def add_image(conn: AsyncConnection, intent_id: UUID, kind: str, data: bytes) -> dict:
    """Gorsel yukler: yapisi denetlenir, ust verisi atilir (app/images.py). Kaydedilene kadar yalniz sahibi gorur."""
    try:
        body = images.clean_jpeg(data)
    except ValueError as e:
        raise FlowError(str(e), 422) from e
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.page_image_add(%s, %s, %s) AS id", (intent_id, kind, body))
            i = str((await cur.fetchone())["id"])
    except errors.NoDataFound as e:
        raise FlowError("Sayfa bulunamadı.", 404) from e
    except errors.ProgramLimitExceeded as e:
        raise FlowError("Görsel sınırı doldu. Kullanmadıklarını sayfadan kaldır, yarın yeniden dene.", 409) from e
    return {"id": i, "url": images.path(i)}


async def observe_specs(conn: AsyncConnection, setup: Setup) -> int:
    """Secimli ve yazili alanlarin degerleri turun gozlemi olur (010): baska isletmeler ayni turde bu
    degerleri oneri olarak gorur. Sayi alanlari ve isletmenin kendi alanlari yazilmaz. Hata kaydi durdurmaz."""
    from app.agent import options

    total = 0
    by_kind: dict[str, list[dict]] = {}
    for svc in setup.services:
        if not svc.kind:
            continue
        types = {f.id: f.type for f in fields_for(svc.kind)}
        for sp in svc.specs:
            if not sp.k or types.get(sp.k) not in ("text", "choice", "multi"):
                continue
            for val in sp.v if isinstance(sp.v, list) else [sp.v]:
                label = options._clean_label(val)
                if label and (k := options.key(label)):
                    by_kind.setdefault(svc.kind, []).append({"field": sp.k, "field_label": sp.label, "k": k, "label": label})
    for kind, obs in by_kind.items():
        try:
            async with conn.transaction():
                cur = await conn.execute("SELECT core.type_observe(%s, %s) AS n", (kind, Jsonb(obs[:options.MAX_OBS])))
                total += int(((await cur.fetchone()) or {}).get("n") or 0)
        except errors.Error:
            continue
    return total


async def kind_info(conn: AsyncConnection, key: str | None) -> dict | None:
    """Formun bir kalem turu icin bilgisi: ad, alanlar (mirasla) ve kullanimla buyuyen degerler (010)."""
    t = get_type(key) or (await fetch_type(conn, key) if key else None)
    fields = fields_for(t.key) if t else []
    if not t or not fields:
        return None
    known: dict[str, list[str]] = {}
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT field, label FROM core.type_options(%s) WHERE under_field = ''", (t.key,))
            for row in await cur.fetchall():
                known.setdefault(row["field"], []).append(row["label"])
    except errors.Error:
        pass
    out = []
    for f in fields:
        d = f.to_dict()
        if f.type != "number" and known.get(f.id):
            have = {fold(o) for o in f.options}
            d["known"] = [x for x in known[f.id] if fold(x) not in have][:12]
        out.append(d)
    unit = item_unit(t.label, None, t)
    return {"key": t.key, "label": t.label, "fields": out, **({"unit": unit} if unit else {})}


def kind_choices() -> list[dict]:
    """Formdaki tur secimi: alani olan ortak turler (katalog verisi; kodda liste yok)."""
    ts = [t for t in current_catalog().types.values() if t.fields]
    return sorted(({"key": t.key, "label": t.label[:1].upper() + t.label[1:],
                    "fields": [f.to_dict() for f in fields_for(t.key)]} for t in ts), key=lambda x: fold(x["label"]))


async def item_kind(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, name: str) -> dict:
    """Kalemin adindan turu: once katalog (model cagrilmaz), yoksa model turu alanlariyla kurar (L1; cekirdek
    denetler). Ozel nitelikli rol sayfasinda model cagrilmaz. Bulunamazsa kind None: isletme kendi alanini yazar."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    name = " ".join((name or "").split())[:40]
    if len(name) < 2:
        raise FlowError("kalemin adını yaz", 422)
    t = kind_for(name)
    if t is None and not r["role_sensitive"]:
        t = await build_type(conn, owner_id, intent_id, name, hint=name, item=True)
    c = r["constraints"] or {}
    bt = (c.get("booking") or c.get("booking_draft") or {}).get("business_type")
    await pagelearn.warm(conn, [bt])
    # service: bir seye yapilan is; form stok ve kiralik adet sormaz (None: belli degil, kullanici isaretler)
    return {"kind": await kind_info(conn, t.key) if t else None, "service": item_nature(name, t, get_type(bt)),
            "unit": item_unit(name, get_type(bt), t)}


def _told_caps(setup: Setup) -> list[str]:
    """Metin onerisinde anilan yetenekler: teklif toplanmayan meslekte (107) teklif sozu gecmez."""
    return [c for c in setup.capabilities if c != "quote" or "quote" not in closed_in(setup.business_type)]


async def seo_suggest(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, setup: Setup) -> dict:
    """Arama basligi ve aciklamasi onerisi (13.13). Modele yalniz sayfanin herkese acik alanlari gider; oneri
    cekirdek denetiminden gecmezse ya da model yoksa kuralla kurulur. Yayina girmesi sahibinin onayiyla olur."""
    from app.agent import prompts
    from app.llm.client import BudgetExceeded, call_json
    from app.llm.redact import has_sensitive

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    if r["role_sensitive"]:   # ozel nitelikli rol: aramada cikmaz, model cagrilmaz
        raise FlowError("Bu sayfa yalnız bağlantıyla açılır; arama motorlarında görünmez.", 409)
    t = get_type(setup.business_type)
    hours = (f"{days_text(setup.days)} {setup.open}-{setup.close}" if "booking" in setup.capabilities else None)
    ctx = seo.suggestion_context(setup.business_name, t.label if t else None, setup.place.model_dump(exclude_none=True),
                                 [x.name for x in setup.services], _told_caps(setup), hours, setup.intro)
    if has_sensitive(json.dumps(ctx, ensure_ascii=False)):
        return seo.rule_text(ctx)
    try:
        data, _ = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="seo_text",
                                  prompt_version=prompts.SEO_VERSION, system=prompts.SEO_SYSTEM,
                                  user=json.dumps(ctx, ensure_ascii=False))
    except BudgetExceeded:
        data = None
    try:
        out = {"title": seo.check_title((data or {}).get("title") or ""),
               "description": seo.check_description((data or {}).get("description") or ""), "by": "model"}
    except ValueError:
        return seo.rule_text(ctx)
    await _event(conn, owner_id, intent_id, "seo_suggested", {"by": "model"})
    return out


INTRO_MAX = 300   # Setup.intro


async def intro_suggest(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, setup: Setup) -> dict:
    """Sayfanin tanitim yazisi onerisi (13.15): formdaki bilgilerden, ilan metniyle ayni denetimle. Hicbir sey
    yazilmaz; sahibi onaylarsa formun tanitim alanina girer. Fiyat, telefon ve adres modele gitmez."""
    from app.agent import listing_text as lt

    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    if r["role_sensitive"]:
        raise FlowError("Bu rol özel nitelikli; tanıtım yazısını kendin yazabilirsin.", 409)
    t = get_type(setup.business_type)
    hours = f"{days_text(setup.days)} {setup.open}-{setup.close}" if "booking" in setup.capabilities else None
    ctx = seo.suggestion_context(setup.business_name, t.label if t and t.key != OTHER_TYPE else None,
                                 setup.place.model_dump(exclude_none=True), [x.name for x in setup.services],
                                 _told_caps(setup), hours, None)
    rows = [(lt.TITLE, "Sayfanın adı", ctx["ad"]), ("tur", "Ne yapıyor", ctx["tur"]),
            (lt.PLACE, "Yer", ", ".join(v for v in (ctx["ilce"], ctx["il"]) if v)),
            ("sunulan", "Sunulanlar", ", ".join(ctx["sunulanlar"])),
            ("sayfa", "Sayfadan yapılabilenler", ", ".join(ctx["yapilabilenler"])), ("saat", "Çalışma günleri ve saatleri", ctx["saatler"])]
    fs = [{"id": i, "soru": q, "cevap": redact(v)[:400]} for i, q, v in rows if v]
    lines, _ = await lt.ask_model(conn, owner_id, intent_id, "sayfa", ctx["ad"], fs, [])
    texts: list[str] = []
    for x in lines:
        if len(" ".join([*texts, x["t"]])) <= INTRO_MAX:
            texts.append(x["t"])
    if texts:
        await _event(conn, owner_id, intent_id, "text_suggested", {"lines": len(texts), "what": "intro"})
    return {"text": " ".join(texts) or None, "lines": texts}


async def apply_leaves(conn: AsyncConnection, listing_id: UUID) -> None:
    """Onayli izinleri ve kapali gunleri yeniden yazilan randevu ayarina isler (019; kurulmamissa gecer)."""
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.leave_apply(%s)", (listing_id,))
    except errors.UndefinedFunction:
        pass


async def sync_meet(conn: AsyncConnection, listing_id: UUID) -> None:
    """Gorusme baglantisi ya da kapora hesabi degistiyse gelecekteki onayli randevular yenisini alir (104, 105)."""
    for fn in ("booking_meet_sync", "booking_deposit_sync"):
        try:
            async with conn.transaction():
                await conn.execute(f"SELECT core.{fn}(%s)", (listing_id,))
        except errors.UndefinedFunction:
            pass   # henuz calistirilmamis: sayfa yine kaydedilir


def _listing_attrs(setup: Setup, r: dict, live: dict | None) -> dict:
    t = get_type(setup.business_type)
    trade = local_trade(setup.business_type)
    until = ((live or {}).get("attributes") or {}).get("expires_at") or (
        datetime.now(timezone.utc) + timedelta(days=LIVE_DAYS)).isoformat()
    p = setup.place
    where = " / ".join(x for x in (p.district, p.neighborhood) if x)
    hours = f"{setup.open}-{setup.close}" + (f" (ara {setup.break_.from_}-{setup.break_.to})" if setup.break_ else "")
    booking = "booking" in setup.capabilities
    fields = [
        {"label": "Sunduklarım", "value": ", ".join(s.name for s in setup.services)[:200]},
        *([{"label": "Çalışma günleri", "value": days_text(setup.days)}, {"label": "Saatler", "value": hours}]
          if booking else []),
        {"label": "Konum", "value": f"{p.city} / {where}" if where else p.city},
    ]
    return {
        "title": setup.business_name, "side": "supply", "kind": KIND,
        "role_label": display(r["role_name"] or "personal", r["role_label"]),
        "topic": " ".join([(t.label if t else "").lower(), *[s.name.lower() for s in setup.services]])[:120],
        "fields": fields, "expires_at": until, "v": 1, "trade": trade.key if trade else None, "type_label": t.label if t else OTHER_LABEL,
        "type": setup.business_type, "type_path": type_path(setup.business_type),
        "place": p.model_dump(exclude_none=True),
        # ozel nitelikli rolde gorsel yoktur: yuz ve logo kimligi belli eder (13.11)
        "offerings": [{k: v for k, v in o.items() if k != "photo"} for o in setup.offerings()] if r["role_sensitive"] else setup.offerings(),
        **({"images": pics} if not r["role_sensitive"] and (pics := setup.images()) else {}),
        "capabilities": setup.capabilities, "role_ref": role_ref(r["role_edge_id"]),
        **({"intro": setup.intro} if setup.intro else {}),
        **({"license": {"label": catalog_license(setup.business_type)["label"], "no": setup.license_no}} if setup.license_no else {}),
        **({"unlisted": True} if r["role_sensitive"] else {}),
        # isletmenin yazip actigi iletisim (13.13); gizledigi bilgi kayda girmez, ozel nitelikli rolde hic yoktur
        **({"contact": shown} if not r["role_sensitive"] and setup.contact and (shown := setup.contact.shown()) else {}),
        # arama motoru onayi (13.13): yalniz sahibinin acik secimi; ozel nitelikli rolde hicbir zaman
        "search": bool(setup.search) and not r["role_sensitive"],
        **({"seo": {k: v for k, v in (("title", setup.seo_title), ("description", setup.seo_description)) if v}}
           if setup.search and not r["role_sensitive"] and (setup.seo_title or setup.seo_description) else {}),
        # Saatler yalniz randevu aciksa sayfada gorunur (mesaj/istek sayfasinda calisma saati sorulmaz)
        **({"hours": {"days": setup.days, "open": setup.open, "close": setup.close,
                      **({"break": {"from": setup.break_.from_, "to": setup.break_.to}} if setup.break_ else {})}}
           if booking else {}),
        **({"booking": b} if (b := setup.booking_config()) else {}),
        **({"order": oc} if (oc := setup.order_config()) else {}),
        **({"rental": rc} if (rc := setup.rental_config()) else {}),
    }


def days_text(days: list[int]) -> str:
    ds = sorted(days)
    if len(ds) >= 3 and ds == list(range(ds[0], ds[-1] + 1)):
        return f"{DAY_LONG[ds[0] - 1]} - {DAY_LONG[ds[-1] - 1]}"
    return ", ".join(DAY_NAMES[d - 1] for d in ds)


async def set_search(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, on: bool) -> dict:
    """Yayindaki sayfanin arama motoru onayini tek dokunusla acar/kapatir (13.13). Sayfanin geri kalani degismez."""
    r = await _intent(conn, owner_id, intent_id)
    if r["kind"] != KIND:
        raise FlowError("bu iş bir işletme sayfası değil", 409)
    if r["role_sensitive"]:
        raise FlowError("Bu sayfa yalnız bağlantıyla açılır; arama motorlarında görünmez.", 409)
    c = dict(r["constraints"] or {})
    live = await _live_listing(conn, owner_id, c)
    if not live:
        raise FlowError("Önce sayfanı yayınla.", 409)
    attrs = dict(live["attributes"] or {})
    if (attrs.get("search") is True) != on:
        attrs["search"] = on
        await conn.execute("UPDATE core.nodes SET attributes = %s WHERE id = %s AND owner_id = %s",
                           (Jsonb(attrs), live["id"], owner_id))
        if isinstance(c.get("booking"), dict):
            c["booking"] = {**c["booking"], "search": on}
            await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent_id))
        await _event(conn, owner_id, intent_id, "search_consent", {"on": on})
        from app import indexnow
        indexnow.notify([seo.url_for(live["id"], attrs.get("title"), attrs)])
    return {"search": on, "url": seo.url_for(live["id"], attrs.get("title"), attrs)}


async def unpublish(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    r = await _intent(conn, owner_id, intent_id)
    c = dict(r["constraints"] or {})
    live = await _live_listing(conn, owner_id, c)
    if live:
        await conn.execute("UPDATE core.nodes SET status = 'archived' WHERE id = %s AND owner_id = %s",
                           (live["id"], owner_id))
        await _event(conn, owner_id, intent_id, "booking_page_unpublished", {"listing_id": str(live["id"])})
    await conn.execute("UPDATE core.intents SET phase = %s, state = 'awaiting_user' WHERE id = %s",
                       (PHASE_SETUP, intent_id))
    return {"published": False}


# ---------------------------------------------------------------------------
# Musteri tarafi: musaitlik ve randevu istegi
# ---------------------------------------------------------------------------
def public_business(attrs: dict) -> dict | None:
    """Isletme sayfasinin herkese acik yuzu: sunulanlar, yetenekler, saatler, konum."""
    if attrs.get("kind") != KIND:
        return None
    h = attrs.get("hours") or attrs.get("booking") or {}
    offers = attrs.get("offerings")
    if offers is None:  # eski sayfa: yalniz randevu hizmetleri vardi
        offers = [{k: s[k] for k in ("name", "minutes", "price_try") if k in s}
                  for s in (attrs.get("booking") or {}).get("services", [])]
    caps = attrs.get("capabilities") or (["booking"] if isinstance(attrs.get("booking"), dict) else [])
    return {
        "offerings": offers, "capabilities": [c for c in caps if c in CAPABILITIES],
        "days_text": days_text(h.get("days") or [1]) if h.get("days") else None,
        "open": h.get("open"), "close": h.get("close"), "break": h.get("break"),
        "type_label": attrs.get("type_label"), "place": attrs.get("place"), "intro": attrs.get("intro"),
        "role_label": attrs.get("role_label"), **({"license": lic} if (lic := attrs.get("license")) else {}),
        **({"closed": x["closed"]} if (x := limits.of_type(attrs.get("type"))) and x["closed"] else {}),
        **({"images": pics} if (pics := attrs.get("images")) else {}),
        **({"contact": {**ct, **({"phone_text": phone_text(ct["phone"])} if ct.get("phone") else {})}} if (ct := attrs.get("contact")) else {}),
    }


def ended_attrs(attrs: dict) -> dict:
    """Yayin suresi bitmis sayfanin yuzu: ne sundugu gorunur; iletisim, formlar ve arama kapanir (084). Kayit silinmez,
    sahibi yenileyince ayni adres ve yorumlarla geri gelir."""
    shut = {"contact", "booking", "order", "rental", "form_until", "form_locked", "seo"}
    return {**{k: v for k, v in attrs.items() if k not in shut}, "capabilities": [], "search": False}


async def role_listings(conn: AsyncConnection, owner_id: UUID, ref: str | None, exclude: UUID,
                        limit: int = 10) -> list[dict]:
    """Ayni rolun yayindaki ilanlari (sayfada "İlanları"); yalniz herkese acik olanlar. Talepler girmez: talep kaydi
    kimliksizdir, sahibinin telefonunu gosterebilen sayfaya baglanamaz (v1.16). Ayni roldeki baska bir
    sayfa da ilan degildir; subeler ve bayiler kendi basliginda."""
    if not ref:
        return []
    rows = await rows_by(
        conn,
        """SELECT n.id, n.name FROM core.role_listings(%(o)s, %(ref)s, %(not)s, %(kind)s, %(n)s) WITH ORDINALITY AS f(id, nth)
             JOIN core.nodes n ON n.id = f.id ORDER BY f.nth""",
        """SELECT id, name FROM core.nodes
            WHERE owner_id = %(o)s AND kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND attributes ->> 'role_ref' = %(ref)s AND id <> %(not)s
              AND attributes ->> 'side' = 'supply' AND attributes ->> 'kind' IS DISTINCT FROM %(kind)s
              AND (attributes ->> 'expires_at')::timestamptz > now()
            ORDER BY updated_at DESC LIMIT %(n)s""",
        {"o": owner_id, "ref": ref, "not": exclude, "kind": KIND, "n": limit})
    return [{"listing_id": str(x["id"]), "title": x["name"]} for x in rows]


def when_text(w: dict | None) -> str | None:
    """Hizmete ozel gun ve saat: "Cumartesi, Pazar 10:00-14:00"."""
    if not w:
        return None
    hours = f"{w['from']}-{w['to']}" if w.get("from") and w.get("to") else f"{w['from']} sonrası" if w.get("from") else f"{w['to']} öncesi" if w.get("to") else ""
    return " ".join(x for x in (days_text(w["days"]) if w.get("days") else "", hours) if x) or None


def public_booking(attrs: dict) -> dict | None:
    b = attrs.get("booking")
    if not isinstance(b, dict):
        return None
    return {
        "services": [{k: s[k] for k in ("name", "minutes", "price_try", "seats") if k in s}
                     | ({"when_text": t} if (t := when_text(s.get("when"))) else {}) for s in b.get("services", [])],
        "days": b.get("days", []), "days_text": days_text(b.get("days", []) or [1]),
        "open": b.get("open"), "close": b.get("close"), "break": b.get("break"),
        "step": b.get("step", 30), "horizon_days": b.get("horizon_days", 14), "min_notice": b.get("min_notice", 60),
        **{k: b[k] for k in ("cancel_notice", "questions", "online", "auto", "extras", "repeat_max", "waitlist", "deposit") if b.get(k)},
        "type_label": attrs.get("type_label"), "place": attrs.get("place"),
        "resources": [{k: r[k] for k in ("key", "name", "title", "skills", "prices") if r.get(k)}
                      | ({"days_text": days_text(r["days"])} if r.get("days") else {})
                      for r in b.get("resources", [])],
    }


def public_rental(attrs: dict) -> dict | None:
    """Sayfadaki kiralama: kiralik seyler (ad, gunluk fiyat; adet gorunmez) ve gun sinirlari."""
    r = attrs.get("rental")
    if not isinstance(r, dict) or "rental" not in (attrs.get("capabilities") or []):
        return None
    return {"items": [{k: x[k] for k in ("name", "price_try") if k in x} for x in r.get("items", [])],
            "max_days": int(r.get("max_days", RENT_MAX_DAYS)), "horizon_days": int(r.get("horizon_days", 60))}


def rental_first_day(cfg: dict, today: date) -> date:
    """core.request_rental ile ayni: bildirim suresi bir gun ya da fazlaysa en erken yarin."""
    return today + timedelta(days=1 if int(cfg.get("min_notice", 60)) >= 1440 else 0)


def rental_free(cfg: dict, item: str, days: list[date], busy: list[tuple]) -> list[int]:
    """Her gun icin o seyden kac tane bos (core.request_rental'daki gun gun sayimla ayni)."""
    it = next((x for x in cfg.get("items", []) if x.get("name") == item), None)
    if it is None:
        raise FlowError("kiralık bulunamadı", 422)
    units = max(1, min(MAX_RENT_UNITS, int(it.get("units", 1))))
    out = []
    for d in days:
        lo = datetime.combine(d, time(0), TZ)
        hi = lo + timedelta(days=1)
        out.append(max(0, units - sum(1 for s, e, n in busy if n == item and s < hi and e > lo)))
    return out


async def rental_days(conn: AsyncConnection, listing_id: UUID, item: str) -> dict:
    """Kiralik bir sey icin secilebilen gunler ve her gun bos mu (kim kiraladi gorunmez)."""
    attrs = await _public_attrs(conn, listing_id, "rental")
    cfg = attrs["rental"]
    today = datetime.now(TZ).date()
    first = rental_first_day(cfg, today)
    horizon = min(90, int(cfg.get("horizon_days", 60)))
    days = [first + timedelta(days=i) for i in range((today + timedelta(days=horizon) - first).days + 1)]
    lo = datetime.combine(first, time(0), TZ)
    cur = await conn.execute("SELECT * FROM core.rental_busy(%s, %s, %s)",
                             (listing_id, lo, lo + timedelta(days=len(days))))
    busy = [(r["starts_at"], r["ends_at"], r["item"]) for r in await cur.fetchall()]
    free = rental_free(cfg, item, days, busy)
    return {"item": item, "max_days": int(cfg.get("max_days", RENT_MAX_DAYS)),
            "days": [{"date": d.isoformat(), "label": f"{d.day} {_MONTH[d.month - 1]} {DAY_NAMES[d.isoweekday() - 1]}",
                      "free": f > 0} for d, f in zip(days, free, strict=True)]}


def res_cfg(cfg: dict, r: dict) -> dict:
    """Kaynagin kendi gunleri/saatleri sayfanin ayarinin ustune (core.booking_res_cfg ile ayni)."""
    out = dict(cfg)
    if r.get("days"):
        out["days"] = r["days"]
    if r.get("open") and r.get("close"):
        out["open"], out["close"] = r["open"], r["close"]
    if isinstance(r.get("off"), list):   # izinli gunler sayfanin kapali gunleriyle birlesir (019)
        out["off"] = [*(cfg.get("off") or []), *r["off"]]
    return out


def _seats(cfg: dict, name: str | None) -> int:
    return next((int(x.get("seats") or 1) for x in cfg.get("services") or [] if x["name"] == name), 1)


def rate_at(cfg: dict, day: date, m: int) -> int:
    """O saatin fiyat farki (yuzde); uyan ilk satir (core.booking_rate ile ayni)."""
    return next((int(x["percent"]) for x in cfg.get("rates") or [] if (not x.get("days") or day.isoweekday() in x["days"])
                 and _mins(x["from"]) <= m < _mins(x["to"])), 0)


def _svc_ok(cfg: dict, names: list[str], day: date, m: int, minutes: int) -> bool:
    """Secilen hizmetler bu gun ve saatte veriliyor mu (core.booking_svc_ok ile ayni)."""
    for s in cfg.get("services") or []:
        w = s.get("when") if s["name"] in names else None
        if w and ((w.get("days") and day.isoweekday() not in w["days"]) or (w.get("from") and m < _mins(w["from"]))
                  or (w.get("to") and m + minutes > _mins(w["to"]))):
            return False
    return True


def grid(cfg: dict, day: date, minutes: int, busy: list[tuple], now: datetime, *,
         names: list[str] | None = None, resource: str | None = None, party: int = 1) -> list[dict]:
    """Bir gunun saatleri: {time, free}; grup hizmetinde kalan yer (left), fiyat farki varsa rate. Kural core.booking_slot_ok
    ile aynidir. Ekipli sayfada saat, o isi yapan (ya da secilen) kaynaklardan biri o saatte calisiyor ve bossa aciktir
    (core.request_booking). busy: (bas, son[, kaynak[, grup hizmeti, kisi]])."""
    names = names or []
    res = [r for r in cfg.get("resources") or [] if (resource is None or r.get("key") == resource)]
    if cfg.get("resources"):
        res = [r for r in res if can_do(r.get("skills") or [], names)]
        merged: dict[str, dict] = {}
        for r in res:
            mine = [b for b in busy if len(b) > 2 and b[2] == r["key"]]
            for x in _grid(res_cfg(cfg, r), day, minutes, mine, now, cap=1, names=names, party=party):
                cur = merged.setdefault(x["time"], {**x, "free": False})
                cur["free"] = cur["free"] or x["free"]
                if "left" in x:
                    cur["left"] = max(cur["left"], x["left"])
        return sorted(merged.values(), key=lambda x: x["time"])
    return _grid(cfg, day, minutes, busy, now, names=names, party=party)


def _grid(cfg: dict, day: date, minutes: int, busy: list[tuple], now: datetime, *,
          cap: int | None = None, names: list[str] | None = None, party: int = 1) -> list[dict]:
    special = next((x for x in cfg.get("special") or [] if x["date"] == day.isoformat()), None)
    if (special is None and day.isoweekday() not in cfg.get("days", [])) or day.isoformat() in (cfg.get("off") or ()):
        return []
    o, c, step = _mins((special or cfg)["open"]), _mins((special or cfg)["close"]), int(cfg.get("step", 30))
    br = cfg.get("break") if special is None else None
    b0, b1 = (_mins(br["from"]), _mins(br["to"])) if isinstance(br, dict) else (None, None)
    earliest = now + timedelta(minutes=int(cfg.get("min_notice", 60)))
    latest = now + timedelta(days=int(cfg.get("horizon_days", 14)))
    cap = cap or max(1, min(20, int(cfg.get("capacity", 1))))
    gap = timedelta(minutes=int(cfg.get("gap") or 0))
    names = names or []
    seats = _seats(cfg, names[0]) if len(names) == 1 else 1
    out = []
    m = o
    while m + minutes <= c:
        if (b0 is not None and m < b1 and m + minutes > b0) or not _svc_ok(cfg, names, day, m, minutes):
            m += step
            continue
        start = datetime.combine(day, time(m // 60, m % 60), TZ)
        end = start + timedelta(minutes=minutes)
        if earliest <= start <= latest:
            # Ayni grup hizmetinin ayni saatteki kisileri tek seans tutar (core.booking_over ile ayni sayim)
            alone, groups = 0, {}
            for b in busy:
                if b[0] < end + gap and b[1] > start - gap:
                    if len(b) > 3 and b[3]:
                        groups[(b[3], b[0])] = groups.get((b[3], b[0]), 0) + b[4]
                    else:
                        alone += 1
            mine = groups.pop((names[0], start), 0) if seats > 1 else 0
            taken = alone + sum(-(-n // _seats(cfg, k[0])) for k, n in groups.items())
            left = max(0, (cap - taken) * seats - mine)
            out.append({"time": f"{m // 60:02d}:{m % 60:02d}", "free": left >= party, **({"left": left} if seats > 1 else {}),
                        **({"rate": x} if (x := rate_at(cfg, day, m)) else {})})
        m += step
    return out


def _total(cfg: dict, names: list[str], extras: list[str] | None = None) -> int:
    by = {s["name"]: int(s["minutes"]) for s in cfg.get("services", [])}
    if not names or len(set(names)) != len(names) or any(n not in by for n in names):
        raise FlowError("hizmet bulunamadı", 422)
    if len(names) > 1 and any(_seats(cfg, n) > 1 for n in names):
        raise FlowError(GROUP_ALONE, 422)
    more = {e["name"]: int(e.get("minutes") or 0) for e in cfg.get("extras") or [] if extra_ok(e.get("only") or [], names)}
    if any(n not in more for n in extras or []):
        raise FlowError("ek hizmet bulunamadı", 422)
    total = sum(by[n] for n in names) + sum(more[n] for n in extras or [])
    if total > 480:
        raise FlowError("seçilen hizmetler bir randevuya sığmıyor", 422)
    return total


GROUP_ALONE = "Grup hizmeti tek başına alınır. Öbür hizmet için ayrı bir randevu al."


async def _public_attrs(conn: AsyncConnection, listing_id: UUID, part: str) -> dict:
    cur = await conn.execute(
        """SELECT attributes FROM core.nodes WHERE id = %s AND kind = 'listing' AND visibility = 'public'
              AND status = 'active' AND (attributes ->> 'expires_at')::timestamptz > now()
              AND jsonb_typeof(attributes -> %s) = 'object'""", (listing_id, part))
    r = await cur.fetchone()
    if not r:
        raise FlowError("Bu sayfa artık yayında değil.", 404)
    if part not in (a := open_attrs(r["attributes"])):
        raise FlowError(FORM_CLOSED, 409)
    return a


async def require_form(conn: AsyncConnection, listing_id: UUID) -> None:
    """Odenen suresi biten formdan istek alinmaz (082). Hic acilmamis formun ayari kayitta olmadigi icin onu cekirdek reddeder."""
    cur = await conn.execute(
        "SELECT attributes ->> 'form_until' < to_jsonb(now()) #>> '{}' AS over FROM core.nodes WHERE id = %s AND kind = 'listing'", (listing_id,))
    r = await cur.fetchone()
    if r and r["over"]:
        raise FlowError(FORM_CLOSED, 409)


async def _public_cfg(conn: AsyncConnection, listing_id: UUID) -> dict:
    return (await _public_attrs(conn, listing_id, "booking"))["booking"]


async def _busy(conn: AsyncConnection, listing_id: UUID, lo: datetime, hi: datetime) -> list[tuple]:
    """Dolu araliklar. 105 kurulmamissa grup bilgisi olmadan (yeni ayarlar zaten kapalidir)."""
    cur = await conn.execute("SELECT to_regprocedure('core.booking_busy_seats(uuid,timestamptz,timestamptz)') IS NOT NULL AS ok")
    fn = "booking_busy_seats" if (await cur.fetchone())["ok"] else "booking_busy"
    cur = await conn.execute(f"SELECT * FROM core.{fn}(%s, %s, %s)", (listing_id, lo, hi))
    return [(r["starts_at"], r["ends_at"], r.get("resource"), r.get("item"), r.get("party") or 1) for r in await cur.fetchall()]


def _day_label(d: date) -> str:
    return f"{d.day} {_MONTH[d.month - 1]} {DAY_NAMES[d.isoweekday() - 1]}"


async def availability(conn: AsyncConnection, listing_id: UUID, services: list[str], day: date | None,
                       resource: str | None = None, *, own: list[dict] | None = None, extras: list[str] | None = None,
                       party: int = 1) -> dict:
    """Secilen hizmet(ler) icin: randevu alinabilen gunler ve secilen gunun saatleri.
    Ekipli sayfada resource verilirse yalniz o kisinin/kaynagin saatleri; verilmezse herhangi biri.
    own: saati degisen randevu (varsa bekleyen degisiklik istegiyle); kendi saatini dolu saymaz."""
    cfg = await _public_cfg(conn, listing_id)
    minutes = _total(cfg, services, extras)
    if resource is not None and not any(r.get("key") == resource for r in cfg.get("resources") or []):
        raise FlowError("seçilen kişi bulunamadı", 422)
    now = datetime.now(TZ)
    horizon = int(cfg.get("horizon_days", 14))
    days = [now.date() + timedelta(days=i) for i in range(horizon + 1)]
    lo = datetime.combine(now.date(), time(0), TZ)
    hi = lo + timedelta(days=horizon + 1)
    busy = await _busy(conn, listing_id, lo, hi)
    for b in own or []:
        x = next((x for x in busy if x[:3] == (b["starts_at"], b["ends_at"], (b.get("resource") or {}).get("key"))
                  and x[4] == (b.get("party") or 1)), None)
        if x:
            busy.remove(x)
    opts = {"names": services, "resource": resource, "party": party}
    out_days = []
    for d in days:
        g = grid(cfg, d, minutes, busy, now, **opts)
        if g:
            out_days.append({"date": d.isoformat(), "label": _day_label(d), "free": sum(1 for s in g if s["free"])})
    pick = day if day else next((date.fromisoformat(x["date"]) for x in out_days if x["free"]), None)
    slots = grid(cfg, pick, minutes, busy, now, **opts) if pick else []
    return {"minutes": minutes, "days": out_days, "date": pick.isoformat() if pick else None, "slots": slots}


def repeat_days(cfg: dict, first: date, every: int, count: int) -> list[date]:
    """Duzenli randevunun gunleri: sayfa aciksa, en cok repeat_max kez ve 180 gun icinde."""
    top = int(cfg.get("repeat_max") or 0)
    if not top:
        raise FlowError("Bu sayfada düzenli randevu kapalı.", 409)
    if every not in REPEAT_EVERY or not 2 <= count <= top:
        raise FlowError(f"En çok {top} randevu birlikte alınır.", 422)
    days = [first + timedelta(days=every * i) for i in range(count)]
    if (days[-1] - datetime.now(TZ).date()).days > 180:
        raise FlowError("Düzenli randevu en çok 6 ay ilerisine alınır. Sayısını azalt.", 422)
    return days


async def repeat_view(conn: AsyncConnection, listing_id: UUID, services: list[str], first: date, hhmm: str, every: int, count: int, *,
                      resource: str | None = None, extras: list[str] | None = None, party: int = 1) -> dict:
    """Ayni saat, sonraki haftalarda bos mu: musteri istemeden once hangi gunun olmayacagini gorur."""
    cfg = await _public_cfg(conn, listing_id)
    minutes = _total(cfg, services, extras)
    days = repeat_days(cfg, first, every, count)
    busy = await _busy(conn, listing_id, datetime.combine(days[0], time(0), TZ), datetime.combine(days[-1] + timedelta(days=1), time(0), TZ))
    far = {**cfg, "horizon_days": 190}
    now = datetime.now(TZ)
    return {"days": [{"date": d.isoformat(), "label": _day_label(d),
                      "free": any(x["time"] == hhmm and x["free"] for x in grid(far, d, minutes, busy, now, names=services, resource=resource, party=party))}
                     for d in days]}


_MONTH = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]


async def request(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, services: list[str],
                  day: date, hhmm: str, name: str, phone_e164: str, note: str, intent_id: UUID | None,
                  resource: str | None = None, answers: list[dict] | None = None, moves: UUID | None = None,
                  party: int = 1, extras: list[str] | None = None, repeat: dict | None = None) -> dict:
    """Musterinin randevu istegi (create_hold, L2). Isletme onaylayana kadar saat en cok 24 saat tutulur."""
    if not re.fullmatch(_HHMM, hhmm):
        raise FlowError("saat geçersiz", 422)
    starts = datetime.combine(day, time(*map(int, hhmm.split(":"))), TZ)
    if intent_id is not None:
        cur = await conn.execute("SELECT 1 FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
        if not await cur.fetchone():
            intent_id = None
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, intent_id=intent_id, verified=verified,
                      actor="user")
    contact = {"name": " ".join(name.split())[:60], "phone": phone_e164, "note": redact(note.strip())[:280]}
    _check_text(contact["name"])
    _check_text(contact["note"])
    if said := [{"q": a["q"], "a": redact(" ".join(str(a["a"]).split()))[:120]} for a in answers or [] if str(a.get("a") or "").strip()]:
        for a in said:
            _check_text(a["a"])
        contact["answers"] = said
    days = repeat_days(await _public_cfg(conn, listing_id), day, repeat["every"], repeat["count"]) if repeat else [day]
    opts = {**({"party": party} if party > 1 else {}), **({"extras": extras} if extras else {}), **({"series": str(uuid4())} if repeat else {})}
    got, missed = [], []
    for i, d in enumerate(days):
        try:
            bid = await run_tool(ctx, "create_hold", {"listing_id": listing_id, "services": services,
                                                      "starts_at": starts.replace(year=d.year, month=d.month, day=d.day),
                                                      "contact": contact, "intent_id": intent_id,
                                                      **({"resource": resource} if resource else {}), **({"moves": moves} if moves else {}),
                                                      **({"opts": opts} if opts else {})})
        except ToolDenied as e:
            raise FlowError(str(e), 403) from e
        except FlowError as e:   # ilki olmazsa hicbiri; sonraki haftalardan dolu olan atlanir ve soylenir
            if i == 0 or not getattr(e, "taken", False):
                raise
            missed.append({"date": d.isoformat(), "label": _day_label(d)})
            continue
        got.append(bid)
        if intent_id:
            await _event(conn, owner_id, intent_id, "booking_sent", {"booking_id": str(bid), "listing_id": str(listing_id)})
    cur = await conn.execute("SELECT id, status FROM core.bookings WHERE id = ANY (%s)", (got,))   # kendiliginden onay aciksa 'confirmed'
    st = {x["id"]: x["status"] for x in await cur.fetchall()}
    return {"ok": True, "booking_id": str(got[0]), "status": st[got[0]],
            **({"count": len(got), "missed": missed, "waiting": sum(x == "pending" for x in st.values())} if repeat else {})}


async def join_wait(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, services: list[str], day: date, name: str,
                    phone_e164: str, resource: str | None, party: int) -> dict:
    """Dolu gune bekleme listesi: saat tutmaz, soz vermez; yer acilinca musteri "Randevularim"da, isletme takvimde gorur."""
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user")
    contact = {"name": " ".join(name.split())[:60], "phone": phone_e164}
    _check_text(contact["name"])
    try:
        wid = await run_tool(ctx, "join_waitlist", {"listing_id": listing_id, "services": services, "day": day, "contact": contact,
                                                    "resource": resource, "party": party})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "wait_id": str(wid)}


async def leave_wait(conn: AsyncConnection, owner_id: UUID, wait_id: UUID) -> dict:
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, actor="user", user_confirmed=True)
    if not await run_tool(ctx, "leave_waitlist", {"wait_id": wait_id}):
        raise FlowError("Bekleme kaydı bulunamadı.", 404)
    return {"ok": True}


async def waits(conn: AsyncConnection, owner_id: UUID, *, listing_id: UUID | None = None, limit: int = 30) -> list[dict]:
    """Acik bekleme kayitlari. listing_id: isletmenin o sayfasinda bekleyenler (ad ve numarayla); yoksa benim beklediklerim.
    open: o gun, istedigi is icin su an yer var."""
    cur = await conn.execute("SELECT to_regclass('core.booking_waits') IS NOT NULL AS ok")
    if not (await cur.fetchone())["ok"]:
        return []
    cur = await conn.execute(
        f"""SELECT w.*, n.name AS business, n.attributes -> 'booking' -> 'resources' AS team
              FROM core.booking_waits w LEFT JOIN core.nodes n ON n.id = w.listing_id
             WHERE {"w.owner_id = %s AND w.listing_id = %s" if listing_id else "w.customer_id = %s AND %s::uuid IS NULL"}
               AND w.closed_at IS NULL AND w.day >= (now() AT TIME ZONE 'Europe/Istanbul')::date
             ORDER BY w.day, w.created_at LIMIT %s""", (owner_id, listing_id, limit))
    out, seen = [], {}
    for w in await cur.fetchall():
        key = (w["listing_id"], tuple(w["services"]), w["day"], w["resource"], w["party"])
        if key not in seen:
            try:
                a = await availability(conn, w["listing_id"], w["services"], w["day"], w["resource"], party=w["party"])
                seen[key] = any(x["free"] for x in a["slots"])
            except FlowError:   # sayfa kapandi ya da hizmet kalkti: yer yok sayilir
                seen[key] = False
        out.append({"id": str(w["id"]), "listing_id": str(w["listing_id"]), "business": w["business"], "services": w["services"],
                    "party": w["party"], "day": w["day"].isoformat(), "label": _day_label(w["day"]), "open": seen[key],
                    "resource": next((r["name"] for r in w["team"] or [] if r.get("key") == w["resource"]), None),
                    **({"contact": w["contact"]} if listing_id else {})})
    return out


async def rent(conn: AsyncConnection, owner_id: UUID, *, verified: bool, listing_id: UUID, item: str,
               date_from: date, date_to: date, name: str, phone_e164: str, note: str,
               intent_id: UUID | None) -> dict:
    """Musterinin kiralama istegi (create_rental, L2): ilk ve son gun dahil. Isletme onaylayana kadar tutulur."""
    if date_to < date_from:
        raise FlowError("bitiş günü başlangıçtan önce olamaz", 422)
    if (date_to - date_from).days + 1 > RENT_MAX_DAYS:
        raise FlowError(f"en çok {RENT_MAX_DAYS} gün kiralanabilir", 422)
    if intent_id is not None:
        cur = await conn.execute("SELECT 1 FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, owner_id))
        if not await cur.fetchone():
            intent_id = None
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, intent_id=intent_id, verified=verified,
                      actor="user")
    contact = {"name": " ".join(name.split())[:60], "phone": phone_e164, "note": redact(note.strip())[:280]}
    _check_text(contact["name"])
    _check_text(contact["note"])
    try:
        bid = await run_tool(ctx, "create_rental", {"listing_id": listing_id, "item": item, "date_from": date_from,
                                                    "date_to": date_to, "contact": contact, "intent_id": intent_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    if intent_id:
        await _event(conn, owner_id, intent_id, "rental_sent", {"booking_id": str(bid), "listing_id": str(listing_id)})
    return {"ok": True, "booking_id": str(bid), "status": "pending"}


def _taken(e: FlowError) -> FlowError:
    e.taken = True   # duzenli randevuda bu gun atlanir, digerleri alinir
    return e


def db_error(e: Exception) -> FlowError:
    if isinstance(e, errors.UndefinedFunction):   # 105 henuz calistirilmamis
        return FlowError("Bu seçenek henüz açılmadı. Seçeneksiz bir randevu iste ya da işletmeyi ara.", 503)
    if isinstance(e, errors.ExclusionViolation):
        if "tarih" in str(getattr(e.diag, "message_primary", "") or ""):
            return FlowError("Seçtiğin günlerden biri dolu. Başka günler seç.", 409)
        return _taken(FlowError("Bu saat az önce doldu. Başka bir saat seç.", 409))
    if isinstance(e, errors.NoDataFound):
        return FlowError("Randevu bulunamadı veya sayfa yayında değil.", 404)
    if isinstance(e, errors.ProgramLimitExceeded) and "bekleme" in str(getattr(e.diag, "message_primary", "") or ""):
        return FlowError("Bu işletmede en çok 3 gün için sıraya girebilirsin.", 429)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bu işletmede cevap bekleyen 2 isteğin var. Önce onların cevabını bekle.", 429)
    if isinstance(e, errors.InvalidParameterValue):
        msg = str(getattr(e.diag, "message_primary", "") or "")
        if "tarih" in msg and "acik degil" in msg:
            return FlowError("Bu günler kiralamaya açık değil. Listeden gün seç.", 422)
        if "acik degil" in msg:
            return _taken(FlowError("Bu saat randevuya açık değil. Listeden bir saat seç.", 422))
        if "iptal suresi" in msg:
            return FlowError("Bu randevuyu değiştirmek ya da iptal etmek için süre geçti. İşletmeyi arayıp konuş.", 409)
        if "grup hizmeti" in msg:
            return FlowError(GROUP_ALONE, 422)
        if "kisi sayisi" in msg:
            return FlowError("Bu kişi sayısı kabul edilmiyor. Sayıyı azalt.", 422)
        if "ek hizmet" in msg:
            return FlowError("Ek hizmet sayfadan kalkmış. Sayfayı yenileyip yeniden seç.", 409)
        if "tekrar kapali" in msg:
            return FlowError("Bu sayfada düzenli randevu kapalı ya da sayısı doldu.", 409)
        if "bekleme listesi" in msg:
            return FlowError("Bu sayfada bekleme listesi kapalı.", 409)
        if "soru" in msg:
            q = msg.partition(": ")[2]
            return FlowError(f"“{q}” sorusunu cevapla." if "cevapsiz" in msg else f"“{q}” sorusunun cevabı geçersiz.", 422)
        if "kaynak" in msg:
            return FlowError("Kimin takvimine yazılacağını seç.", 422)
        if "iptal" in msg or "degistirilemez" in msg or "gecti" in msg:
            return FlowError("Bu randevu artık değiştirilemez.", 409)
        return FlowError("Bilgiler kabul edilmedi. Ad, numara ve seçimleri kontrol et.", 422)
    raise e


async def _series(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, side: str, states: list[str]) -> list[UUID]:
    """Ayni duzenli randevunun gelecekteki kayitlari (dokunulan once)."""
    cur = await conn.execute(
        f"""SELECT b.id FROM core.bookings b JOIN core.bookings me ON me.id = %s AND me.series = b.series AND me.{side} = b.{side}
             WHERE b.{side} = %s AND b.status = ANY (%s) AND b.starts_at > now() ORDER BY b.id <> me.id, b.starts_at""",
        (booking_id, owner_id, states))
    return [x["id"] for x in await cur.fetchall()]


async def each(conn: AsyncConnection, ids: list[UUID], act) -> dict:
    """Duzenli randevunun her biri icin ayni karar; olmayan (saati dolmus) atlanir ve sayilir."""
    done, first, fee = 0, None, None
    for i in ids:
        try:
            async with conn.transaction():
                await act(i)
            done += 1
        except FlowError as e:
            first = first or e
        except errors.DatabaseError as e:
            if not (n := ShareNeeded.of(e)):
                raise
            fee = ShareNeeded(n.kurus + (fee.kurus if fee else 0), n.mine, n.have)      # hepsinin ucreti bir kez sorulur
    if fee:
        raise fee
    if not done:
        raise first or FlowError("Randevu bulunamadı.", 404)
    return {"ok": True, "count": done, "failed": len(ids) - done}


async def decide_series(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, *, accept: bool, verified: bool) -> dict:
    ids = await _series(conn, owner_id, booking_id, "owner_id", ["pending"])
    return await each(conn, ids, lambda i: decide(conn, owner_id, i, accept=accept, verified=verified))


async def cancel_series(conn: AsyncConnection, owner_id: UUID, booking_id: UUID) -> dict:
    b = await _mine(conn, owner_id, booking_id)
    ids = await _series(conn, owner_id, booking_id, "owner_id" if b["owner_id"] == owner_id else "customer_id", ["pending", "confirmed"])
    return await each(conn, ids, lambda i: cancel(conn, owner_id, i))


async def decide(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, *, accept: bool, verified: bool) -> dict:
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user",
                      user_confirmed=True)  # isletme sahibinin "Onayla" dokunusu (L3 acik onay)
    try:
        st = await run_tool(ctx, "confirm_booking" if accept else "decline_booking", {"booking_id": booking_id})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "status": st}


async def cancel(conn: AsyncConnection, owner_id: UUID, booking_id: UUID) -> dict:
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, actor="user", user_confirmed=True)
    st = await run_tool(ctx, "cancel_booking", {"booking_id": booking_id})
    return {"ok": True, "status": st}


async def deposit_paid(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, paid: bool) -> dict:
    """Isletme: kapora hesabima geldi (ya da isareti geri aldi)."""
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, actor="user", user_confirmed=True)
    await run_tool(ctx, "mark_deposit", {"booking_id": booking_id, "paid": paid})
    return {"ok": True, "paid": paid}


async def _mine(conn: AsyncConnection, owner_id: UUID, booking_id: UUID) -> dict:
    """Taraflardan biri oldugum randevu (RLS)."""
    cur = await conn.execute("SELECT * FROM core.bookings WHERE id = %s AND %s IN (owner_id, customer_id)", (booking_id, owner_id))
    if not (b := await cur.fetchone()):
        raise FlowError("Randevu bulunamadı.", 404)
    if b["kind"] != "slot":
        raise FlowError("Kiralamanın günü buradan değişmez; iptal edip yeniden iste.", 409)
    return b


def _picked(b: dict) -> tuple[list[str], list[str]]:
    """Randevudaki hizmetler ve ek hizmetler (105)."""
    return [s["name"] for s in b["services"] if not s.get("extra")], [s["name"] for s in b["services"] if s.get("extra")]


async def move_slots(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, day: date | None, resource: str | None) -> dict:
    """Musteri saatini degistirirken: ayni hizmetler icin bos saatler (kendi saati bos sayilir)."""
    b = await _mine(conn, owner_id, booking_id)
    cur = await conn.execute("SELECT * FROM core.bookings WHERE moves = %s AND status = 'pending' AND customer_id = %s", (booking_id, owner_id))
    names, extras = _picked(b)
    return await availability(conn, b["listing_id"], names, day, resource, own=[b, *await cur.fetchall()], extras=extras, party=b.get("party") or 1)


async def move(conn: AsyncConnection, owner_id: UUID, booking_id: UUID, *, day: date, hhmm: str, resource: str | None,
               verified: bool) -> dict:
    """Saat degisikligi. Isletme kendi takviminde hemen degistirir (L3, acik dokunus); musterininki yeni bir istektir:
    isletme onaylayana kadar eski randevusu durur."""
    b = await _mine(conn, owner_id, booking_id)
    if b["owner_id"] != owner_id:
        c = b["contact"]
        names, extras = _picked(b)
        out = await request(conn, owner_id, verified=verified, listing_id=b["listing_id"], services=names, extras=extras, party=b.get("party") or 1,
                            day=day, hhmm=hhmm, name=c["name"], phone_e164=c["phone"], note=c.get("note") or "",
                            intent_id=b["customer_intent_id"], resource=resource, answers=c.get("answers"), moves=booking_id)
        return {**out, "asked": out["status"] == "pending"}
    if not re.fullmatch(_HHMM, hhmm):
        raise FlowError("saat geçersiz", 422)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=None, verified=verified, actor="user", user_confirmed=True)
    try:
        await run_tool(ctx, "move_booking", {"booking_id": booking_id, "starts_at": datetime.combine(day, time(*map(int, hhmm.split(":"))), TZ),
                                             "resource": resource})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    return {"ok": True, "booking_id": str(booking_id), "status": "confirmed"}


def _row(b: dict, me: UUID) -> dict:
    mine_business = b["owner_id"] == me
    st = b["status"]
    if st == "pending" and b["hold_until"] <= datetime.now(timezone.utc):
        st = "expired"
    out = {
        "id": str(b["id"]), "listing_id": str(b["listing_id"]), "business": b.get("business"),
        "services": [s.get("name") for s in b["services"]], "minutes": sum(int(s.get("minutes", 0)) for s in b["services"]),
        "price_try": sum(int(s["price_try"]) for s in b["services"] if s.get("price_try") is not None)
        if all(s.get("price_try") is not None for s in b["services"]) else None,
        "starts_at": b["starts_at"].astimezone(TZ).isoformat(), "status": st,
        "kind": b.get("kind") or "slot",
        **({"ends_at": b["ends_at"].astimezone(TZ).isoformat(), "days": int(b["services"][0].get("days") or 1)}
           if b.get("kind") == "rental" else {}),
        "resource": (b.get("resource") or {}).get("name"),
        "side": "business" if mine_business else "customer",
        "can_cancel": st in ("pending", "confirmed") and b["starts_at"] > datetime.now(timezone.utc),
        "resource_key": (b.get("resource") or {}).get("key"),
        **({"party": b["party"]} if (b.get("party") or 1) > 1 else {}), **({"series": str(b["series"])} if b.get("series") else {}),
        **({"moves_at": b["moves_at"].astimezone(TZ).isoformat()} if b.get("moves_at") else {}),
        **({"moved_from": b["moved_from"].astimezone(TZ).isoformat()} if b.get("moved_from") else {}),
        **({"auto": True} if b.get("auto") and st == "confirmed" else {}),
        **({"auto_waits": True} if b.get("auto") and st == "pending" and mine_business else {}),      # islem ucreti izinle ayrilamadi (150)
        **({"meet_url": b["meet_url"]} if b.get("meet_url") and st == "confirmed" else {}),
    }
    if (d := b.get("deposit")) and st == "confirmed":
        # Para isletmenin hesabina gider; "geldi" isaretini parayi alan koyar. Hesap yalniz odeyecek musteriye ve odenene kadar gosterilir
        out["deposit"] = {"amount_try": d["amount_try"], "paid": bool(d.get("paid_at")),
                          **({} if mine_business or d.get("paid_at") else {"iban": " ".join(d["iban"][i:i + 4] for i in range(0, 26, 4)), "holder": d["holder"]})}
    out["can_move"] = out["can_cancel"] and out["kind"] == "slot" and (st == "confirmed" or not mine_business)
    if mine_business:  # musteri kendi verdigi ad/numarayi yalniz isletmeye birakti
        out["contact"] = b["contact"]
        out["manual"] = b.get("customer_id") is None
    elif st == "confirmed" and (n := int(b.get("cancel_notice") or 0)) and not b.get("moved_from"):
        # isletmenin suresi: musteri bu saate kadar iptal eder ya da degistirir (kural veritabaninda: core.booking_can_leave)
        until = b["starts_at"] - timedelta(minutes=n)
        out["cancel_until"] = until.astimezone(TZ).isoformat()
        if until <= datetime.now(timezone.utc):
            out["can_cancel"] = out["can_move"] = False
    return out


# Saat degisikligi istegi eski saatiyle okunur; b: core.bookings (to_jsonb: 104 kurulmamissa sutun yoktur, liste yine acilir)
_MOVES_AT = "(SELECT o.starts_at FROM core.bookings o WHERE o.id = (to_jsonb(b) ->> 'moves')::uuid AND o.status = 'confirmed') AS moves_at"


async def business_bookings(conn: AsyncConnection, owner_id: UUID, listing_id: UUID | None, limit: int = 50) -> list[dict]:
    cur = await conn.execute(
        f"""SELECT b.*, NULL AS business, {_MOVES_AT} FROM core.bookings b
            WHERE b.owner_id = %s AND (%s::uuid IS NULL OR b.listing_id = %s)
              AND b.starts_at > now() - interval '1 day'
            ORDER BY (b.status = 'pending' AND b.hold_until > now()) DESC, b.starts_at
            LIMIT %s""", (owner_id, listing_id, listing_id, limit))
    return await with_results(conn, [_row(b, owner_id) for b in await cur.fetchall()])


async def my_bookings(conn: AsyncConnection, owner_id: UUID, limit: int = 20) -> list[dict]:
    """Musteri olarak aldigim randevular (yaklasanlar once)."""
    cur = await conn.execute(
        f"""SELECT b.*, n.name AS business, {_MOVES_AT},
                  n.attributes -> CASE WHEN b.kind = 'rental' THEN 'rental' ELSE 'booking' END ->> 'cancel_notice' AS cancel_notice
             FROM core.bookings b LEFT JOIN core.nodes n ON n.id = b.listing_id
            WHERE b.customer_id = %s AND b.starts_at > now() - interval '1 day'
            ORDER BY b.starts_at LIMIT %s""", (owner_id, limit))
    return await with_results(conn, [_row(b, owner_id) for b in await cur.fetchall()])


async def with_results(conn: AsyncConnection, rows: list[dict]) -> list[dict]:
    """Sonuc kaydi (056): kaynak rozeti, yeni musteri, oldu/olmadi cevabi. Karsi tarafin cevabi gelmez."""
    from app import results
    from app.rooms import work

    for src, kind in (("booking", "slot"), ("rental", "rental")):
        ids = [r["id"] for r in rows if r.get("kind", "slot") == kind]
        found = await results.views(conn, src, ids)
        for r in rows:
            if (v := found.get(r["id"])) is not None:
                r["result"] = v
    return await work.mark(conn, "booking", rows)


async def pages_for_intent(conn: AsyncConnection, owner_id: UUID, r: dict, limit: int = 5) -> list[dict]:
    """Musterinin isine uyan yayindaki isletme sayfalari: ayni is turu, once ayni ilce, sonra ayni il.
    Kullanicinin kendi sayfasi da 'own' isaretiyle (en sonda) gelir."""
    from app.places.search import intent_type

    c = r.get("constraints") or {}
    if r.get("kind") == KIND:
        return []
    trade = await intent_type(conn, r)
    # Hassas iste (hasta) yalniz kisitli meslegin (saglik) sayfalari listelenir: kisi birini kendisi secer ve kimseye bilgi gitmez
    if not trade or c.get("sensitive_flag") and not closed_in(trade.key):
        return []
    place = c.get("place") or _answer_place(c.get("answers", [])) or {}
    city, district = place.get("city"), place.get("district")
    cur = await conn.execute(
        """SELECT * FROM (
           SELECT id, name, attributes, city, district, updated_at, owner_id = %(me)s AS own,
                  row_number() OVER (PARTITION BY owner_id = %(me)s
                                     ORDER BY (district IS NOT DISTINCT FROM %(district)s) DESC, updated_at DESC) AS nth
             FROM core.nodes
            WHERE kind = 'listing' AND visibility = 'public' AND status = 'active'
              AND attributes ->> 'kind' = 'offer_booking' AND NOT attributes ? 'unlisted' AND (attributes ->> 'trade' = %(trade)s OR attributes -> 'type_path' ? %(trade)s)
              AND (attributes ->> 'expires_at')::timestamptz > now()
              AND (%(city)s::text IS NULL OR city = %(city)s)
           ) s WHERE nth <= %(lim)s      -- kendi sayfasi baskalari cok diye listeden dusmez
            ORDER BY own, nth""",
        {"me": owner_id, "trade": trade.key, "city": city, "district": district, "lim": limit})
    out = []
    for n in await cur.fetchall():
        a = limits.without_prices(n["attributes"] or {})
        b = public_business(a) or {}
        p = a.get("place") or {}
        out.append({**({"closed": b["closed"]} if b.get("closed") else {}), "listing_id": str(n["id"]), "name": n["name"], "type_label": a.get("type_label"),
                    "where": " / ".join(x for x in (p.get("district"), p.get("neighborhood")) if x) or n["city"],
                    "services": b.get("offerings", [])[:8], "capabilities": b.get("capabilities", []),
                    "days_text": b.get("days_text"), "hours": f"{b.get('open')}-{b.get('close')}",
                    # Kendi sayfan da listede gorunur (nasil gorundugunu gor) ama kendine randevu alamazsin
                    "own": bool(n["own"])})
    return out


async def _event(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, kind: str, payload: dict) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound',%s,%s)""", (owner_id, intent_id, kind, Jsonb(payload)))
