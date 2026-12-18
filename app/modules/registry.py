"""Kayitli moduller. Yeni bir modul buraya bir kayit olarak eklenir (bloklari, araclari, sozleri ile)."""
from __future__ import annotations

from app.modules import Act, Module


def _booking(x: dict) -> list[dict]:
    b = x.get("booking")
    return [{"type": "booking", "id": "booking", "title": "Randevu al", "data": b}] if b else []


def _rental(x: dict) -> list[dict]:
    r = x.get("rental")
    return [{"type": "rental", "id": "rental", "title": "Kirala", "data": r}] if r else []


def _order(x: dict) -> list[dict]:
    o = x.get("order")
    return [{"type": "order", "id": "order", "title": "Sipariş ver", "data": o}] if o else []


def _quote(x: dict) -> list[dict]:
    return [{"type": "message", "id": "message", "title": "Mesaj bırak ya da teklif iste",
             "help": "Ne istediğini kısaca yaz, numaranı yalnız bu sayfanın sahibine bırak. Sahibi sana döner."}]


MODULES = (
    Module(key="booking", label="Randevu", kind="page", order=10,
           summary="saat secip randevu: kuafor, klinik, ders, servis",
           form_label="Randevu alınsın", role_form_label="Görüşme randevusu isteyebilsin",
           examples=("salonum icin randevu verecegim", "hastalarim online randevu alsin"),
           tools=("create_hold", "confirm_booking", "decline_booking", "cancel_booking"),
           migrations=("005_bookings.sql", "011_booking_resources.sql"), public=_booking,
           setup=("hours", "booking", "team"),
           perms=(("booking.read", "Randevuları görür"), ("booking.write", "Randevuları onaylar / reddeder")),
           fits=("randevu", "seans", "kuafor", "berber", "klinik", "ders", "kurs", "masaj", "guzellik", "diyet", "psikolog",
                 "veteriner", "fotograf", "studyo", "halisaha", "spor"),
           actions=(Act("booking.requests", "gelen ve yaklasan randevu/kiralama isteklerini gosterir (onayla/reddet)", say="Bekleyen randevularım"),)),
    Module(key="order", label="Sipariş", kind="page", order=20,
           summary="adetle siparis: urun, yemek, el yapimi, toptan",
           form_label="Sipariş verilebilsin", role_form_label="Sipariş verilebilsin",
           examples=("pasta siparisi aliyorum", "evde bal uretiyorum, satmak istiyorum"),
           tools=("create_order", "accept_order", "decline_order", "fulfill_order", "cancel_order"),
           migrations=("012_orders.sql",), public=_order, setup=("delivery",),
           perms=(("order.read", "Siparişleri görür"),),
           fits=("siparis", "satiyor", "satmak", "satis", "urun", "pasta", "firin", "kek", "kurabiye", "tatli", "yemek",
                 "bal", "recel", "tursu", "zeytin", "peynir", "magaza", "butik", "dukkan", "el yapimi", "orgu", "toptan"),
           actions=(Act("order.requests", "gelen siparis isteklerini gosterir (onayla/reddet/teslim edildi)", say="Siparişler geldi mi?"),
                    Act("order.set_stock", "bir kalemin stogunu yazilan adede ayarlar (bitti = 0)", write=True,
                        args=(("item", "sunulanlar listesindeki kalem adi, aynen"),
                              ("stock", "yeni adet, tam sayi; sinirsiz icin null"))))),
    Module(key="rental", label="Kiralama", kind="page", order=30,
           summary="gun secip kiralama: karavan, tekne, gelinlik, bungalov, ekipman",
           form_label="Gün seçip kiralayabilsin", role_form_label="Gün seçip kiralayabilsin",
           examples=("karavanimi kiraya veriyorum", "gelinlik kiraliyorum"),
           tools=("create_rental",), migrations=("014_rentals.sql",), public=_rental,
           perms=(("booking.read", "Randevuları görür"), ("booking.write", "Randevuları onaylar / reddeder")),
           fits=("kirali", "kiraya", "kiralama", "karavan", "tekne", "gelinlik", "bungalov", "ekipman", "iskele",
                 "jenerator", "kamp", "abiye", "kostum"),
           actions=(Act("booking.requests", "gelen ve yaklasan randevu/kiralama isteklerini gosterir (onayla/reddet)", say="Bekleyen randevularım"),)),
    Module(key="quote", label="Mesaj / teklif", kind="page", order=90, last=True,
           summary="mesaj ya da teklif istegi: usta, nakliye, organizasyon, danisman",
           form_label="Mesaj / teklif isteği bıraksın", role_form_label="Mesaj / istek bırakabilsin",
           examples=("boyaciyim, is ariyorum", "dugun fotografi cekiyorum"), public=_quote),
    Module(key="reviews", label="Doğrulanmış yorumlar", kind="business", order=100,
           summary="tamamlanan randevu ya da siparis sonrasi bir kez puan ve not; isletme bir kez yanitlar",
           form_label="Yorumlar", role_form_label="Yorumlar", interactive=False,
           tools=("leave_review", "reply_review"), migrations=("013_reviews.sql",),
           actions=(Act("reviews.list", "sayfaya gelen yorumlari gosterir (bir kez yanit)", say="Yorumlarıma bak"),)),
    Module(key="crm", label="Müşteri defteri", kind="business", order=7,
           summary="randevu, kiralama ve siparislerden kendiliginden olusan musteri defteri; not, etiket, takip",
           form_label="Müşteri defteri", role_form_label="Müşteri defteri", interactive=False,
           migrations=("018_crm.sql",),
           actions=(Act("crm.customers", "musteri defterini gosterir (son gelenler, sayilar, notlar)", say="Müşterilerim"),
                    Act("crm.follow_ups", "takip tarihi gelen (bugun aranacak) musterileri gosterir", say="Bugün kimi aramalıyım?"),
                    Act("crm.note", "bir musteriye not yazar ve/veya takip (kac gun sonra aranacak) koyar", write=True,
                        args=(("customer", "musterinin defterdeki adi"), ("note", "kisa not; yoksa null"),
                              ("days", "kac gun sonra aranacak (0 bugun); yoksa null"))))),
    Module(key="hrm", label="İzin ve çalışma planı", kind="business", order=95,
           summary="ekibin haftalik calisma plani, izinler ve isletmenin kapali gunleri; izinli gunde musteri o kisiyi secemez",
           form_label="İzin ve çalışma planı", role_form_label="İzin ve çalışma planı", interactive=False,
           migrations=("019_hrm.sql",),
           perms=(("hrm.read", "İzinleri ve çalışma planını görür"), ("hrm.write", "İzin isteklerini onaylar / reddeder")),
           actions=(Act("hrm.week", "bu haftanin calisma planini gosterir (kim hangi gun calisiyor, kim izinli)", say="Bu hafta kim çalışıyor?"),
                    Act("hrm.leaves", "bekleyen izin isteklerini ve yaklasan izinleri gosterir (onayla/reddet)"),
                    Act("hrm.leave_add", "ekipten birine izin ya da butun isletmeye kapali gun ekler; o gunlerde musteri randevu alamaz",
                        write=True,
                        args=(("who", "ekipteki kisinin adi; butun isletme kapaliysa \"isletme\""),
                              ("start", "ilk gun, YYYY-MM-DD (bugun/yarin tarihe cevrilmis)"),
                              ("days", "kac gun, 1-61; yoksa 1"),
                              ("kind", "annual (yillik), excuse (mazeret) ya da other; kapali gun icin bos"))))),
    Module(key="stock", label="Stok ve tedarik", kind="business", order=96,
           summary="stok hareketleri (siparis, mal gelisi, fire, sayim), az kalan uyarisi, tedarikci defteri",
           form_label="Stok ve tedarik", role_form_label="Stok ve tedarik", interactive=False,
           migrations=("020_stock.sql",),
           actions=(Act("stock.levels", "kalemlerin stogunu, az kalanlari ve son hareketleri gosterir", say="Stokta ne kaldı?"),
                    Act("stock.move", "stok hareketi yazar: mal geldi (restock), fire (waste) ya da sayim (count)", write=True,
                        args=(("item", "sunulanlar listesindeki kalem adi, aynen"),
                              ("kind", "restock (geldi/uretildi), waste (fire/bozuldu/kirildi) ya da count (sayimda su kadar var)"),
                              ("qty", "adet, tam sayi"))))),
    Module(key="team", label="Ekip ve yetkiler", kind="business", order=6,
           summary="isletmeye kisi davet etme; yonetici, calisan, muhasebeci; izinleri sahip verir",
           form_label="Ekip ve yetkiler", role_form_label="Ekip ve yetkiler", interactive=False,
           migrations=("016_members.sql",),
           actions=(Act("team.members", "isletmenin uyelerini ve izinlerini gosterir", say="Ekibimde kimler var?"),)),
    Module(key="page", label="İşletme sayfası", kind="business", order=5,
           summary="isletme sayfasinin durumu, baglantisi; yayindan kaldirma",
           form_label="Sayfa", role_form_label="Sayfa", interactive=False,
           actions=(Act("page.status", "sayfanin durumunu, baglantisini ve bekleyen isleri ozetler", say="Sayfam nasıl gidiyor?"),
                    Act("page.unpublish", "sayfayi yayindan kaldirir (sonra yeniden yayinlanabilir)", write=True))),
)

REGISTRY: dict[str, Module] = {m.key: m for m in MODULES}
