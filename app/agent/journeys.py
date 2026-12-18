"""Niyet turune gore yol (cekirdek kurar, model degil).

Model niyet turunu ONERIR; ozet/onay metni, karsi tarafa gidecek mesaj ve saglayici kartinin
sorulari burada sabittir (Anayasa 1.1 ve 5.3: onay ekrani eylemin gercek parametrelerini cekirdekten alir).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Journey:
    key: str
    confirm_label: str       # onay sorusu
    consequence: str         # onaylarsa ne olur
    pick_title: str          # kisi secimi karti basligi
    pick_purpose: str        # contact_pick amaci (kayit)
    wa_text: str             # wa.me mesajinin "...istiyorum" kismi
    provider_subtitle: str   # magic link kartinin alt basligi
    price_label: str
    when_label: str
    note: str | None = None  # onay kartinda ek bilgi (or. ilan yayini henuz yok)


_SERVICE = Journey(
    key="get_service",
    confirm_label="Bu bilgilerle teklif isteyelim mi?",
    consequence="Onaylarsanız rehberinizden seçeceğiniz ustalara gönderebileceğiniz teklif bağlantısı hazırlanır. Göndermeyi siz yaparsınız.",
    pick_title="Hangi ustalardan teklif alalım?",
    pick_purpose="Teklif isteği göndermek",
    wa_text="sizden bir iş için teklif almak istiyorum",
    provider_subtitle="Bir müşteri cesitliilanlar.com üzerinden sizden teklif istiyor.",
    price_label="Teklifiniz",
    when_label="Ne zaman başlayabilirsiniz?",
)

_SELL = Journey(
    key="sell_asset",
    confirm_label="Bu bilgilerle alıcılardan teklif isteyelim mi?",
    consequence="Onaylarsanız rehberinizden seçeceğiniz alıcı veya galerilere gönderebileceğiniz teklif bağlantısı hazırlanır. Göndermeyi siz yaparsınız.",
    pick_title="Kimlere soralım?",
    pick_purpose="Satış için teklif istemek",
    wa_text="satmak istediğim bir şey için teklifinizi almak istiyorum",
    provider_subtitle="Bir kullanıcı satmak istediği bir şey için sizden alış teklifi istiyor.",
    price_label="Alış teklifiniz",
    when_label="Ne zaman alabilirsiniz?",
)

JOURNEYS: dict[str, Journey] = {
    "get_service": _SERVICE,
    "sell_asset": _SELL,
    "create_listing": Journey(
        **{**_SELL.__dict__, "key": "create_listing",
           "note": "Onaydan sonra ilanını platformda yayınlayabilir, istersen tanıdıklarına da gönderebilirsin."}),
    "buy": Journey(
        key="buy",
        confirm_label="Bu bilgilerle satıcılara soralım mı?",
        consequence="Onaylarsanız rehberinizden seçeceğiniz satıcılara gönderebileceğiniz teklif bağlantısı hazırlanır. Göndermeyi siz yaparsınız.",
        pick_title="Hangi satıcılara soralım?",
        pick_purpose="Alım için teklif istemek",
        wa_text="aradığım bir ürün için teklifinizi almak istiyorum",
        provider_subtitle="Bir kullanıcı aradığı bir ürün için sizden teklif istiyor.",
        price_label="Satış fiyatınız",
        when_label="Ne zaman teslim edebilirsiniz?",
    ),
    "rent": Journey(
        key="rent",
        confirm_label="Bu bilgilerle kiralama teklifi isteyelim mi?",
        consequence="Onaylarsanız rehberinizden seçeceğiniz kişilere gönderebileceğiniz teklif bağlantısı hazırlanır. Göndermeyi siz yaparsınız.",
        pick_title="Kimlere soralım?",
        pick_purpose="Kiralama için teklif istemek",
        wa_text="bir kiralama için teklifinizi almak istiyorum",
        provider_subtitle="Bir kullanıcı bir kiralama için sizden teklif istiyor.",
        price_label="Kira teklifiniz",
        when_label="Ne zamandan itibaren uygun?",
    ),
    "booking": Journey(
        key="booking",
        confirm_label="Bu bilgilerle müsaitlik soralım mı?",
        consequence="Onaylarsanız rehberinizden seçeceğiniz işletmelere gönderebileceğiniz bağlantı hazırlanır. Göndermeyi siz yaparsınız.",
        pick_title="Hangi işletmelere soralım?",
        pick_purpose="Randevu / müsaitlik sormak",
        wa_text="randevu için müsaitliğinizi ve fiyatınızı öğrenmek istiyorum",
        provider_subtitle="Bir kullanıcı randevu için müsaitliğinizi ve fiyatınızı soruyor.",
        price_label="Fiyatınız",
        when_label="En erken ne zaman uygun?",
    ),
}

# Talep olusturmayan niyetler: sohbet yaniti verilir, niyet kaydi acilmaz.
CHAT_ONLY = {"smalltalk"}
# offer_booking: isletme sahibi randevu VERIR (arz). Talep yolu yoktur; cekirdek randevu sayfasi kurar (booking.py).
OFFER_BOOKING = "offer_booking"
KINDS = set(JOURNEYS) | CHAT_ONLY | {"unclear", OFFER_BOOKING}
# Is turu SABIT listedir (intents.kind): model yalniz bunlardan birini secer, yeni tur uretemez.
# Kullaniciya gorunen adlar da sabittir; "Satış"/"Satmak" gibi ikilikler olusmaz.
KIND_LABELS = {
    "get_service": "Hizmet talebi",
    "sell_asset": "Satış",
    "create_listing": "İlan",
    "buy": "Alım",
    "rent": "Kiralama",
    "booking": "Randevu",
    "offer_booking": "Randevu sayfası",
    "unknown": "Genel",
}
# Yerinde yapilan isler: ozetten once il + ilce zorunlu
LOCAL_KINDS = {"get_service", "booking"}


def journey_for(kind: str | None) -> Journey:
    return JOURNEYS.get(kind or "", _SERVICE)
