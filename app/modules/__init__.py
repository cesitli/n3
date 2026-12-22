"""Moduller: her is alani tek bir kayitla tanimlanir (bkz. N3 dinamik arayuz ve modul plani).

Bir modul sunlari bildirir: adi ve kisa tanimi, kimin icin oldugu (sayfa yetenegi, isletme araci, kisisel,
yonetim), formdaki secenegin sozleri, asistana tanitim (hangi cumlelerde devreye girer), sahibi oldugu araclar
ve herkese acik sayfada urettigi bloklar. Yetenek listesi, kurulum formundaki secenekler, model istemindeki
yetenek tanimlari ve sayfa bloklari bu kayittan uretilir; yeni bir modul eklemek icin baska yere sabit
liste yazilmaz.

Modul kodu ekran katmanina bagli degildir: bloklar duz sozluk olarak uretilir, ekran katmani dogrular.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from app import actions

# listing: match.public_listing ciktisi -> blok sozlukleri (app/screens/blocks.py semasinda)
PublicBlocks = Callable[[dict], list[dict]]
Kind = Literal["page", "business", "personal", "admin"]
Status = Literal["stable", "beta"]


@dataclass(frozen=True)
class Act:
    """Asistanin sohbetten cagirabildigi bir modul eylemi. write=True ise kullanici onay kartina dokunmadan
    calismaz (plan onayi); okuma eylemleri hemen calisir ve sohbete blok koyar."""
    name: str                      # "order.set_stock" (modul.eylem)
    summary: str                   # modele: ne yapar
    write: bool = False
    args: tuple[tuple[str, str], ...] = ()   # (ad, aciklama)
    say: str = ""                  # ana ekranda dokunulacak ornek cumle ("Bekleyen randevularım")


@dataclass(frozen=True)
class Face:
    """Modulun baska ajanlara acik yuzu (A2A). read: hemen yanitlanir (sayfada herkese acik olan bilgi);
    request: baglayici is (randevu, siparis, kiralama, mesaj) ajanla yapilmaz; cekirdek girdiyi denetler ve
    insanin kendi dokunusuyla gonderecegi baglantiyi doner. Dis ajanin metni veridir, modele gitmez."""
    name: str                      # "booking.availability" (A2A skill id)
    title: str                     # kisa ad (ajan kartinda)
    summary: str                   # ne yapar (ajan kartinda)
    kind: Literal["read", "request"] = "read"
    example: str = ""              # girdi ornegi (JSON metni)


@dataclass(frozen=True)
class Module:
    key: str                       # sayfada yetenek adi (attributes.capabilities icindeki)
    label: str                     # kisa ad (panel, yonetim)
    kind: Kind                     # page: isletme/rol sayfasinin yetenegi
    summary: str                   # tek satir tanim (asistan ve yonetim icin)
    form_label: str                # kurulum formundaki secenek ("Randevu alınsın")
    role_form_label: str           # rol sayfasinda ("Görüşme randevusu isteyebilsin")
    help: str = ""                 # formda secenegin altindaki kisa aciklama
    examples: tuple[str, ...] = ()  # asistana: bu modulu isteyen isletme cumleleri
    tools: tuple[str, ...] = ()    # sahibi oldugu araclar (Sozlesmeler 8)
    migrations: tuple[str, ...] = ()
    public: PublicBlocks | None = None   # kayit sayfasinda urettigi bloklar
    call: str = ""                 # sayfanin basindaki dugme ("Randevu al"); bos: dugmesi yok
    item_call: str = ""            # sunulan kalemin yanindaki dugme; bos: `call`
    serves: Callable[[dict], set[str]] | None = None   # sayfada bu modulle istenebilen kalemlerin adlari (kalem dugmesi)
    interactive: bool = True       # musteriye bir sey yaptiran blok mu
    last: bool = False             # sayfada yapilabileceklerin sonunda dursun (mesaj)
    status: Status = "stable"
    order: int = 100               # varsayilan sira (formda ve sayfada)
    aliases: tuple[str, ...] = field(default=())
    actions: tuple[Act, ...] = ()  # asistanin sohbetten cagirabildigi eylemler
    setup: tuple[str, ...] = ()    # kurulumda actigi adimlar (adim anahtarlari)
    perms: tuple[tuple[str, str], ...] = ()   # isletme uyelerine verilebilen izinler: (izin, kisa sozu)
    goods: bool = False            # yalniz urunle anlamli (siparis, kiralama): sunulanlarin hepsi hizmetse formda sorulmaz
    faces: tuple[Face, ...] = ()   # baska ajanlara acik yuzler (A2A; sayfada modul aciksa)


# Kurulum adimlari: ortak adimlar her sayfada; modul adimi yalniz o modul acikken (Module.setup).
# Basliklar sayfa turunun diliyle (booking.page_profile) doldurulur. Once ne sunuldugu sorulur: neler
# yapilabilecegi (siparis, kiralama...) ona gore gelir. Kalemin sure, stok ve kiralik adedi, onu isteyen modulun adiminda sorulur.
# Sirayi sayfa kurma isleminin kaydi verir (081, actions.page_setup().steps); burada yalniz kodun cizebildigi ortak adimlar.
BASE_STEPS = ("page", "offer", "caps", "place", "publish")


from app.modules.registry import (
    REGISTRY,
)


def get(key: str | None) -> Module | None:
    return REGISTRY.get(key or "")


def page_modules() -> list[Module]:
    """Isletme/rol sayfasinda acilabilen yetenekler (formdaki secenekler), siralariyla."""
    return sorted((m for m in REGISTRY.values() if m.kind == "page"), key=lambda m: m.order)


def page_keys() -> tuple[str, ...]:
    return tuple(m.key for m in page_modules())


def form_options(*, role: bool) -> list[dict]:
    """Kurulum formunun "ne yapabilsin?" secenekleri (tarayici bu listeyi cizer)."""
    return [{"id": m.key, "label": m.role_form_label if role else m.form_label, **({"help": m.help} if m.help else {}),
             **({"goods": True} if m.goods else {})}
            for m in page_modules()]


def step_needs() -> dict[str, list[str]]:
    """Her modul adimi hangi yeteneklerle acilir: {"hours": ["booking"], "delivery": ["order"]}."""
    out: dict[str, list[str]] = {}
    for m in page_modules():
        for st in m.setup:
            out.setdefault(st, []).append(m.key)
    return out


def setup_steps(caps: list[str] | None = None) -> list[str]:
    """Bu yeteneklerle kurulumun adimlari (caps verilmezse hepsi, kosullariyla birlikte istemciye gider)."""
    needs = step_needs()
    on = set(caps or ())
    known = [*BASE_STEPS, *needs]
    order = [s for s in actions.page_setup().steps if s in known]
    order += [s for s in known if s not in order]       # kayitta unutulan adim kaybolmaz
    if order[-1] != "publish":                          # yayinlama hep sondadir
        order.remove("publish")
        order.append("publish")
    return [s for s in order if s in BASE_STEPS or caps is None or on & set(needs.get(s, ()))]


def suggest(type_caps: frozenset[str] | set[str], words: str) -> list[str]:
    """Bir isletme turu ve cumlesi icin onerilen sayfa yetenekleri. Kaynak: turun katalogdaki yetenekleri
    (veri) ve sayfa kurma isleminin kaydindaki sozcukler (081). Yalniz oneri: kullanici kartta degistirir; model cagrilmaz."""
    keys = page_keys()
    out = [k for k in keys if k in type_caps]
    w, fits = f" {words} ", actions.page_setup().words
    for m in page_modules():
        if m.key not in out and any(f" {f}" in w for f in fits.get(m.key, ())):
            out.append(m.key)
    last = [m.key for m in page_modules() if m.last]
    out = [k for k in keys if k in out and k not in last]
    return out + last


def prompt_lines() -> str:
    """Model istemindeki yetenek tanimlari: "key" (tanim; ornek cumleler)."""
    out = []
    for m in page_modules():
        ex = "; ".join(f'"{e}"' for e in m.examples[:2])
        out.append(f'"{m.key}" ({m.summary}' + (f"; or. {ex}" if ex else "") + ")")
    return " | ".join(out)


def actions_for(keys: set[str]) -> list[Act]:
    """Bu kullanicinin acik modullerinin eylemleri (sayfasinda acik yetenekler + isletme araclari)."""
    out: dict[str, Act] = {}
    for m in sorted(REGISTRY.values(), key=lambda m: m.order):
        if m.key in keys or (m.kind == "business" and keys):
            for a in m.actions:
                out.setdefault(a.name, a)
    return list(out.values())


def perms() -> list[dict]:
    """Isletme uyelerine verilebilen izinler (modul sirasiyla, tekrarsiz): [{"id": "booking.read", "label": ...}]."""
    out: dict[str, str] = {}
    for m in sorted(REGISTRY.values(), key=lambda m: m.order):
        for k, label in m.perms:
            out.setdefault(k, label)
    return [{"id": k, "label": v} for k, v in out.items()]


def faces_for(caps: set[str] | list[str]) -> list[Face]:
    """Bir sayfanin ajanlara acik yuzleri: acik sayfa yetenekleri + her isletme sayfasinda olanlar (page, reviews)."""
    keys = set(caps)
    out: dict[str, Face] = {}
    for m in sorted(REGISTRY.values(), key=lambda m: m.order):
        if m.key in keys or m.kind == "business":
            for f in m.faces:
                out.setdefault(f.name, f)
    return list(out.values())


def face(name: str) -> Face | None:
    return next((f for m in REGISTRY.values() for f in m.faces if f.name == name), None)


def action(name: str) -> Act | None:
    return next((a for m in REGISTRY.values() for a in m.actions if a.name == name), None)


def manifest() -> list[dict]:
    """Herkese acik modul listesi (GET /v1/modules): ne yapar, hangi araclarla."""
    return [{"key": m.key, "label": m.label, "kind": m.kind, "summary": m.summary, "status": m.status,
             "tools": list(m.tools), "actions": [a.name for a in m.actions], "faces": [f.name for f in m.faces]} for m in sorted(REGISTRY.values(), key=lambda m: (m.kind, m.order))]
