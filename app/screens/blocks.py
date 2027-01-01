"""Blok katalogu ve ekran zarfi (ScreenEnvelope).

Bloklari model degil cekirdek kurar; yine de her zarf burada dogrulanir: katalog disi tip, fazla alan,
uzun metin, HTML/betik reddedilir. Tarayici bilmedigi bir tipi cizmez.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import images
from app.cards.schema import _check_text

SCREEN_VERSION = "1"
MAX_BLOCKS = 24

Short = Annotated[str, Field(max_length=200)]
Long = Annotated[str, Field(max_length=1000)]


ImageId = Annotated[str, Field(pattern=images.ID_PATTERN)]
ImageSrc = Annotated[str, Field(pattern=images.PATH_PATTERN)]


class _B(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]
    title: Short | None = None
    emphasis: Literal["primary", "normal", "quiet"] = "normal"

    @field_validator("title")
    @classmethod
    def _t(cls, v: str | None) -> str | None:
        if v is not None:
            _check_text(v)
        return v


class Header(_B):
    """Ekranin basligi: ad, alt satir (tur, yer), kucuk not."""
    type: Literal["header"]
    text: Short
    subtitle: Short | None = None
    meta: Short | None = None
    logo: ImageId | None = None      # isletmenin yukledigi gorseller (086); adresi cizici kurar
    cover: ImageId | None = None
    logo_src: ImageSrc | None = None     # gorselin okunur adresi ve aciklamasi (13.13, seo.pictures); yoksa kimlikten kurulur
    logo_alt: Short | None = None
    cover_src: ImageSrc | None = None
    cover_alt: Short | None = None
    sign: bool = False               # ad, logodaki adamin tasidigi tabelada durur (tekil ilan)
    scene: ImageId | None = None     # tabelanin ustundeki sahne (088); yoksa adam tabelanin arkasindan bakar


class Photos(_B):
    """Tekil ilanin resimleri (093); ilki buyuk gorunur. alt: resmi goremeyen icin ilanin adi."""
    type: Literal["photos"]
    items: Annotated[list[ImageId], Field(min_length=1, max_length=8)]
    alt: Short


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]
    label: Short
    values: Annotated[list[Short], Field(min_length=1, max_length=12)]


class Crumb(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Short
    href: Annotated[str, Field(pattern=r"^/[a-z0-9/-]{1,200}$")]


class Seller(BaseModel):
    """Urunu satan: bugunku ilanda kimlik yoktur (13.11), rolu ve yeri yazar. note: alicinin bilmesi gereken."""
    model_config = ConfigDict(extra="forbid")
    title: Short
    sub: Short | None = None
    note: Short | None = None


class Product(_B):
    """Urun ilaninin basi (13.16): ad, fiyat, alicinin sececegi secenekler. Secim, birakilan nota yazilir."""
    type: Literal["product"]
    text: Short
    tag: Short
    price: Short | None = None       # sahibinin yazdigi tutar ya da "Fiyatı sonra konuşalım"; yoksa cizici soyler
    amount: bool = False             # price bir tutar mi (buyuk yazilir)
    options: Annotated[list[Choice], Field(max_length=6)] = []
    pick: bool = True                # kaydin sahibi secim yapmaz
    button: Short | None = None      # "İlgileniyor musun?" kutusunu ya da siparis formunu acar
    opens: Literal["message", "order"] = "message"
    meta: Short | None = None
    crumbs: Annotated[list[Crumb], Field(max_length=4)] = []      # urunun turunun giris sayfalari, genisten dara
    seller: Seller | None = None


class Rating(_B):
    """Dogrulanmis yorumlarin ozeti (yildiz)."""
    type: Literal["rating"]
    avg: Annotated[float, Field(ge=1, le=5)]
    count: Annotated[int, Field(ge=1)]


class Text(_B):
    type: Literal["text"]
    text: Long


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    k: Short
    v: Long


class Facts(_B):
    """Anahtar-deger listesi (calisma gunleri, saatler, konum, ilan alanlari)."""
    type: Literal["facts"]
    rows: Annotated[list[Fact], Field(max_length=20)]


class Details(_B):
    """Urunun bilgileri tek kartta: sahibinin onayladigi metin ve anahtar-deger satirlari (genis ekranda iki sutun)."""
    type: Literal["details"]
    text: Long | None = None
    rows: Annotated[list[Fact], Field(max_length=20)] = []
    stacked: bool = False                  # uzun degerler: anahtar ustte, deger altinda, tek sutun


class ContactInfo(_B):
    """Isletmenin sayfasinda actigi iletisim (13.13): aranabilir numara ve acik adres."""
    type: Literal["contact"]
    title: Short = "İletişim"
    phone: Annotated[str | None, Field(pattern=r"^(\+90\d{10}|444\d{4})$")] = None
    phone_text: Short | None = None
    address: Short | None = None


class Call(BaseModel):
    """Musterinin yapabilecegi bir is: sayfadaki forma goturur (to: blok tipi) ya da numarayi arar (tel)."""
    model_config = ConfigDict(extra="forbid")
    label: Short
    to: Annotated[str | None, Field(pattern=r"^[a-z_]{1,20}$")] = None
    tel: Annotated[str | None, Field(pattern=r"^(\+90\d{10}|444\d{4})$")] = None

    @model_validator(mode="after")
    def _one(self) -> Call:
        if (self.to is None) == (self.tel is None):
            raise ValueError("to ya da tel")
        return self


class Calls(_B):
    """Sayfanin basindaki dugmeler: sahibinin actigi islemler, ilki one cikar; telefonda ekranin altinda sabit durur."""
    type: Literal["calls"]
    items: Annotated[list[Call], Field(min_length=1, max_length=6)]


class Offerings(_B):
    """Sunulanlar: ad, sure, fiyat ve birimi, secenekler (fiyati yalniz isletme yazar); `call`: kalemin dugmesi (Call)."""
    type: Literal["offerings"]
    items: Annotated[list[dict[str, Any]], Field(max_length=60)]


class Notice(_B):
    type: Literal["notice"]
    text: Long


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid")
    href: Annotated[str, Field(pattern=r"^/[A-Za-z0-9/_\-?=&%.]*$", max_length=200)]   # yalniz site ici
    label: Short
    sub: Short | None = None
    photo: ImageId | None = None                             # kisinin urunu: resmi ve fiyati satirda durur
    price: Annotated[str, Field(max_length=60)] | None = None
    job: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")] | None = None     # kisinin kendi isi: dokununca karti (Job) yerinde acilir
    button: bool = False                                     # satirin tamami degil, ustundeki dugme cagirir ("İlanını yönet")
    op: Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")] | None = None       # kartta onayi sorulacak islem ("hangisini kapatayım?")


class Links(_B):
    """Site ici baglanti listesi (ayni rolun diger kayitlari, kisinin urunleri...)."""
    type: Literal["links"]
    items: Annotated[list[Link], Field(max_length=20)]


class GuideItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    name: Short
    sub: Short | None = None


class Guide(_B):
    """Sorulan yerdeki rehber isletmeleri; dokununca isletmenin penceresi acilir (13.18). Organik sira, sponsorlu yer yok."""
    type: Literal["guide"]
    trade: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,60}$")]
    items: Annotated[list[GuideItem], Field(max_length=12)]


class Action(_B):
    """Tek dugme ya da baglanti (site ici)."""
    type: Literal["action"]
    label: Short
    href: Annotated[str, Field(pattern=r"^/[A-Za-z0-9/_\-?=&%.]*$", max_length=200)]


class Booking(_B):
    """Saat secip randevu isteme (hizmet -> kisi -> gun/saat -> bilgiler). data: booking.public_booking."""
    type: Literal["booking"]
    data: dict[str, Any]


class Rental(_B):
    """Gun araligiyla kiralama. data: booking.public_rental."""
    type: Literal["rental"]
    data: dict[str, Any]


class Order(_B):
    """Adetle siparis. data: orders.public_order."""
    type: Literal["order"]
    data: dict[str, Any]


class Message(_B):
    """Not ve numara birakip mesaj/teklif/ilgi istegi (numara yalniz sahibine gider)."""
    type: Literal["message"]
    help: Short | None = None
    button: Short = "Mesaj bırak"


class Bidding(_B):
    """Sureli teklif toplama (140): en yuksek teklif, kalan sure, teklif formu; bitince sonucu."""
    type: Literal["bidding"]
    data: dict[str, Any]


class Topic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, Field(pattern=r"^[a-z_]{1,20}$")]
    label: Short


class Ask(_B):
    """Kurumun AI vekiline sor (048): konu secilir ya da kisa soru yazilir; vekil yalniz sayfadaki bilgiyle cevaplar."""
    type: Literal["ask"]
    agent: Short
    topics: Annotated[list[Topic], Field(max_length=8)] = []
    help: Short | None = None


class Reviews(_B):
    """Dogrulanmis yorumlar listesi (yazanin kimligi yok)."""
    type: Literal["reviews"]
    data: dict[str, Any]


class BookingRequests(_B):
    """Isletmeye gelen randevu/kiralama istekleri (onayla/reddet). Iletisim yalniz sahibine gosterilir."""
    type: Literal["booking_requests"]
    slots: bool = True
    data: Annotated[list[dict[str, Any]], Field(max_length=100)]


class OrderRequests(_B):
    """Isletmeye gelen siparis istekleri (onayla/reddet/teslim edildi)."""
    type: Literal["order_requests"]
    data: Annotated[list[dict[str, Any]], Field(max_length=100)]


class OwnerReviews(_B):
    """Sayfaya gelen yorumlar (isletme bir kez yanitlar)."""
    type: Literal["owner_reviews"]
    data: Annotated[list[dict[str, Any]], Field(max_length=50)]


class Plan(_B):
    """Asistanin onaya sundugu yazma adimlari; yalniz kullanicinin dokunusuyla calisir."""
    type: Literal["plan"]
    plan_id: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    steps: Annotated[list[Short], Field(min_length=1, max_length=5)]


class JobRow(BaseModel):
    """Isin bir bilgisi; at: saat, tarayicida kisinin saatine gore yazilir."""
    model_config = ConfigDict(extra="forbid")
    k: Short
    v: Short | None = None
    at: Annotated[str, Field(max_length=40)] | None = None


class JobOp(BaseModel):
    """Iste su an yapilabilecek islem (db/seed/job_controls.json). ask: once sorulan onay; open: isin penceresi acilir."""
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")]
    label: Short
    ask: Long | None = None
    open: bool = False
    final: bool = False
    goods: bool = False            # altinda tek tek urunler acilir
    role: bool = False             # hedef rol (Job.roles) secilir


class JobRole(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    label: Short


class GoodsId(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    sku: Annotated[str, Field(min_length=1, max_length=300)]


class GoodsRow(GoodsId):
    """Katalogdaki bir urun. state: on satista, off saticinin cektigi, wait baska nedenle satista degil (note)."""
    name: Short
    state: Literal["on", "off", "wait"]
    note: Short
    price: Short | None = None
    photo: Annotated[str, Field(max_length=300)] | None = None
    href: Annotated[str, Field(pattern=r"^/is/[0-9a-f-]{36}$")] | None = None


class Goods(_B):
    """Kisinin yukledigi tek tek urunler (supply/goods.py). ask: change'deki urunlerin hepsi icin sorulan onay; on: geri koyma."""
    type: Literal["goods"]
    q: Short | None = None
    total: int = 0
    rows: Annotated[list[GoodsRow], Field(max_length=20)] = []
    ask: Long | None = None
    change: Annotated[list[GoodsId], Field(max_length=200)] = []
    on: bool = False


class Job(_B):
    """Kisinin kendi isi, sohbetin icinde: su anki durumu ve yapilabilecekler. running: arkada calisiyor, kart kendini yeniler."""
    type: Literal["job"]
    intent_id: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    name: Short
    role: Short | None = None
    status: Long
    running: bool = False
    progress: Annotated[int, Field(ge=0, le=100)] = 0
    next: Short | None = None
    rows: Annotated[list[JobRow], Field(max_length=12)] = []
    ops: Annotated[list[JobOp], Field(max_length=10)] = []
    roles: Annotated[list[JobRole], Field(max_length=12)] = []      # isin tasinabilecegi roller
    ask: Annotated[str, Field(max_length=40)] | None = None         # onayi simdi sorulan islem
    done: Long | None = None                                        # az once yapilan


class Alert(_B):
    """Seni bekleyen bir sey: kisa metin ve (istege bagli) site ici baglanti ya da sohbete sorulacak cumle."""
    type: Literal["alert"]
    text: Short
    href: Annotated[str | None, Field(pattern=r"^/[A-Za-z0-9/_\-?=&%.]*$", max_length=200)] = None
    ask: Short | None = None        # dokununca sohbete bu cumle gider (asistanla yonetim)
    label: Short | None = None


class Criterion(BaseModel):
    """Listenin bir olcutu; dokununca cikar. fixed: aranan seyin kendisi, cikarilamaz."""
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, Field(pattern=r"^(w\d{1,3}|b\d{1,3}|place|sort)$")]
    label: Annotated[str | None, Field(max_length=60)] = None
    value: Annotated[str, Field(max_length=60)]
    fixed: bool = False


class Found(BaseModel):
    """Listedeki kayit: yalniz yayindaki yuzunde yazanlar. why: tutmayan ya da yazmayan olcutler ("Renk yazmıyor")."""
    model_config = ConfigDict(extra="forbid")
    listing_id: Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
    title: Annotated[str, Field(max_length=120)]
    sub: Annotated[str | None, Field(max_length=80)] = None
    page: Annotated[str | None, Field(max_length=80)] = None        # kalemin bulundugu isletme sayfasi
    price: Annotated[str | None, Field(max_length=60)] = None
    facts: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=4)] = []
    where: Annotated[str | None, Field(max_length=120)] = None
    photo: ImageId | None = None
    own: bool = False
    why: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=4)] = []
    documents: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=4)] = []      # sahibinin kontrol edilmis mesleki belgesi (138)
    buy: bool = False                                               # sohbetten kartla satin alinabilir (7.21)
    picks: Annotated[dict[Annotated[str, Field(max_length=60)], Annotated[str, Field(max_length=60)]], Field(max_length=6)] = {}   # cumledeki secenekler ("M")


class Substitute(BaseModel):
    """Aranan urunun yerine gecebilecek hizmet: dokununca `say` cumlesi yazilmis gibi baslar."""
    model_config = ConfigDict(extra="forbid")
    label: Annotated[str, Field(max_length=80)]
    say: Annotated[str, Field(max_length=160)]


class Results(_B):
    """Cumleyle arama (app/agent/find.py): olcutlere uyan kayitlar sirali, yakin olanlar nedeniyle ayri.
    q ve drop: ekrandaki aramanin kendisi; olcut cikarma ve sonraki kisa ek ("dizel olsun") bunlarla surer."""
    type: Literal["results"]
    q: Annotated[str, Field(max_length=600)]
    drop: Annotated[list[Annotated[str, Field(max_length=6)]], Field(max_length=20)] = []
    chips: Annotated[list[Criterion], Field(max_length=40)] = []
    items: Annotated[list[Found], Field(max_length=30)] = []
    near: Annotated[list[Found], Field(max_length=6)] = []
    total: int = 0
    more: bool = False                                              # aday siniri doldu: sayi en az budur
    order: Annotated[str, Field(max_length=100)]
    side: Literal["supply", "demand"] = "supply"
    start: Annotated[str, Field(max_length=300)]                    # "Bu aramayla iş başlat": isin ilk cumlesi
    missed: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=3)] = []
    alts: Annotated[list[Found], Field(max_length=6)] = []          # aranan satista yok: onun isini goren muadil urunler, nedeniyle
    services: Annotated[list[Substitute], Field(max_length=3)] = []  # ayni ihtiyaci gideren hizmetler


class Data(_B):
    """Panelin veri bloklari: tarayicidaki hazir ciziciyle gosterilir (tip adi neyi cizecegini soyler)."""
    type: Literal["roles", "guest_save", "account", "profile", "jobs_summary", "my_bookings", "my_orders", "my_bids", "memories", "usage", "privacy", "workspaces", "customers",
                  "work_week", "leaves", "promos", "stock_levels", "orgs", "acting", "results_pending", "my_waits", "push", "credit", "license"]
    data: Any = None


Block = Annotated[Header | Photos | Product | Rating | Text | Facts | Details | ContactInfo | Calls | Offerings | Notice | Links | Guide | Action | Booking | Rental | Order | Bidding | Message | Ask | Reviews
              | BookingRequests | OrderRequests | OwnerReviews | Plan | Job | Goods | Alert | Results | Data, Field(discriminator="type")]
BLOCK_TYPES = ("header", "photos", "product", "rating", "text", "facts", "details", "contact", "calls", "offerings", "notice", "links", "guide", "action", "booking", "rental",
               "order", "bidding", "message", "ask", "reviews", "booking_requests", "order_requests", "owner_reviews", "plan", "job", "alert", "results", "roles", "guest_save", "account", "profile", "jobs_summary", "my_bookings", "my_orders", "my_bids",
               "memories", "usage", "privacy")


class Tab(BaseModel):
    """Ekran sekmesi: baslik ve o sekmede gorunen bloklarin kimlikleri (sekmesiz blok her zaman ustte)."""
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]
    title: Short
    blocks: Annotated[list[Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]], Field(max_length=MAX_BLOCKS)]


class Screen(BaseModel):
    """Ekran zarfi. place: ekranin yeri (page = kayit sayfasi; ileride chat, panel, jobcard)."""
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["1"] = SCREEN_VERSION
    screen: Annotated[str, Field(pattern=r"^[a-z0-9_.]{1,60}$")]
    place: Literal["page", "chat", "panel", "jobcard"] = "page"
    head: Annotated[list[Block], Field(max_length=MAX_BLOCKS)] = []   # ust kart (kaydin kendisi)
    blocks: Annotated[list[Block], Field(max_length=MAX_BLOCKS)] = []  # altinda yapilabilecekler
    tabs: Annotated[list[Tab], Field(max_length=6)] = []               # bos: sekmesiz ekran

    @field_validator("blocks", "head")
    @classmethod
    def _ids(cls, v: list) -> list:
        ids = [b.id for b in v]
        if len(set(ids)) != len(ids):
            raise ValueError("ayni blok kimligi iki kez")
        return v

    @model_validator(mode="after")
    def _tab_ids(self):
        known = {b.id for b in self.blocks}
        seen: set[str] = set()
        for t in self.tabs:
            for b in t.blocks:
                if b not in known or b in seen:
                    raise ValueError(f"sekmede bilinmeyen ya da tekrar eden blok: {b}")
                seen.add(b)
        return self
