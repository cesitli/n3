"""Kayitli moduller. Yeni bir modul buraya bir kayit olarak eklenir (bloklari, araclari, sozleri ile)."""
from __future__ import annotations

from app.modules import Act, Face, Module


def _booking(x: dict) -> list[dict]:
    b = x.get("booking")
    return [{"type": "booking", "id": "booking", "title": "Randevu al", "data": b}] if b else []


def _rental(x: dict) -> list[dict]:
    r = x.get("rental")
    return [{"type": "rental", "id": "rental", "title": "Kirala", "data": r}] if r else []


def _order(x: dict) -> list[dict]:
    o = x.get("order")
    return [{"type": "order", "id": "order", "title": "Sipariş ver", "data": o}] if o else []


def _names(key: str, part: str):
    """Modulun sayfadaki kalemleri: secenekli kalem ("Kesim · Uzun saç") ana adiyla sayilir."""
    return lambda x: {i["name"].split(" · ")[0] for i in (x.get(key) or {}).get(part) or []}


def _quote(x: dict) -> list[dict]:
    if "quote" in ((x.get("business") or {}).get("closed") or []):      # teklif toplanmayan meslek (107): yalniz mesaj
        return [{"type": "message", "id": "message", "title": "Mesaj bırak",
                 "help": "Ne istediğini kısaca yaz, numaranı yalnız bu sayfanın sahibine bırak. Sahibi sana döner."}]
    return [{"type": "message", "id": "message", "title": "Mesaj bırak ya da teklif iste",
             "help": "Ne istediğini kısaca yaz, numaranı yalnız bu sayfanın sahibine bırak. Sahibi sana döner."}]


MODULES = (
    Module(key="booking", label="Randevu", kind="page", order=10,
           summary="saat secip randevu: kuafor, klinik, ders, servis",
           form_label="Randevu alınsın", role_form_label="Görüşme randevusu isteyebilsin",
           examples=("salonum icin randevu verecegim", "hastalarim online randevu alsin"),
           tools=("create_hold", "confirm_booking", "decline_booking", "cancel_booking", "add_booking", "move_booking",
                  "join_waitlist", "leave_waitlist", "mark_deposit"),
           migrations=("005_bookings.sql", "011_booking_resources.sql", "104_booking_tools.sql", "105_booking_more.sql"), public=_booking,
           call="Randevu al", serves=_names("booking", "services"),
           setup=("hours",),
           perms=(("booking.read", "Randevuları görür"), ("booking.write", "Randevuları onaylar / reddeder")),
           faces=(Face("booking.availability", "Müsaitlik", "secilen hizmet(ler) icin bos gunler ve saatler (ekipli sayfada kisi secilebilir)",
                       example='{"services": ["Kesim"], "date": "2026-12-24", "resource": null}'),
                  Face("booking.request", "Randevu isteği", "randevu istegi hazirlar; gondermek insanin dokunusuyla", kind="request",
                       example='{"services": ["Kesim"], "date": "2026-12-24", "time": "10:00"}')),
           actions=(Act("booking.requests", "gelen ve yaklasan randevu/kiralama isteklerini gosterir (onayla/reddet)", say="Bekleyen randevularım"),)),
    Module(key="order", label="Sipariş", kind="page", order=20,
           summary="adetle siparis: urun, yemek, el yapimi, toptan",
           form_label="Sipariş verilebilsin", role_form_label="Sipariş verilebilsin",
           examples=("pasta siparisi aliyorum", "evde bal uretiyorum, satmak istiyorum"),
           tools=("create_order", "accept_order", "decline_order", "fulfill_order", "cancel_order"),
           migrations=("012_orders.sql",), public=_order, setup=("delivery",), goods=True,
           call="Sipariş ver", serves=_names("order", "items"),
           perms=(("order.read", "Siparişleri görür"),),
           faces=(Face("order.availability", "Ürünler ve stok", "kalemler, isletmenin yazdigi fiyat ve su an alinabilecek adet; teslim sekilleri"),
                  Face("order.request", "Sipariş isteği", "siparis istegi hazirlar; gondermek insanin dokunusuyla", kind="request",
                       example='{"items": [{"name": "Bal · 1 kg", "qty": 2}], "delivery": "pickup"}')),
           actions=(Act("order.requests", "gelen siparis isteklerini gosterir (onayla/reddet/teslim edildi)", say="Siparişler geldi mi?"),
                    Act("order.set_stock", "bir kalemin stogunu yazilan adede ayarlar (bitti = 0)", write=True,
                        args=(("item", "sunulanlar listesindeki kalem adi, aynen"),
                              ("stock", "yeni adet, tam sayi; sinirsiz icin null"))))),
    Module(key="rental", label="Kiralama", kind="page", order=30,
           summary="gun secip kiralama: karavan, tekne, gelinlik, bungalov, ekipman",
           form_label="Gün seçip kiralayabilsin", role_form_label="Gün seçip kiralayabilsin",
           examples=("karavanimi kiraya veriyorum", "gelinlik kiraliyorum"),
           tools=("create_rental",), migrations=("014_rentals.sql",), public=_rental,
           setup=("rental",), goods=True, call="Kirala", serves=_names("rental", "items"),
           perms=(("booking.read", "Randevuları görür"), ("booking.write", "Randevuları onaylar / reddeder")),
           faces=(Face("rental.days", "Boş günler", "kiralik bir sey icin bos gunler", example='{"item": "Karavan"}'),
                  Face("rental.request", "Kiralama isteği", "kiralama istegi hazirlar; gondermek insanin dokunusuyla", kind="request",
                       example='{"item": "Karavan", "date_from": "2027-01-10", "date_to": "2027-01-12"}')),
           actions=(Act("booking.requests", "gelen ve yaklasan randevu/kiralama isteklerini gosterir (onayla/reddet)", say="Bekleyen randevularım"),)),
    Module(key="quote", label="Mesaj / teklif", kind="page", order=90, last=True,
           summary="mesaj ya da teklif istegi: usta, nakliye, organizasyon, danisman",
           form_label="Mesaj / teklif isteği bıraksın", role_form_label="Mesaj / istek bırakabilsin",
           examples=("boyaciyim, is ariyorum", "dugun fotografi cekiyorum"), public=_quote,
           call="Mesaj bırak", item_call="Bilgi iste", serves=lambda x: {o["name"] for o in (x.get("business") or {}).get("offerings") or []},
           faces=(Face("quote.request", "Mesaj / teklif isteği", "isletmeye mesaj ya da teklif istegi; gondermek insanin dokunusuyla",
                       kind="request"),)),
    Module(key="reviews", label="Doğrulanmış yorumlar", kind="business", order=100,
           summary="tamamlanan randevu ya da siparis sonrasi bir kez puan ve not; isletme bir kez yanitlar",
           form_label="Yorumlar", role_form_label="Yorumlar", interactive=False,
           tools=("leave_review", "reply_review"), migrations=("013_reviews.sql",),
           faces=(Face("reviews.list", "Yorumlar", "dogrulanmis yorumlar: ortalama, sayi, son yorumlar (yazanin kimligi yok)"),),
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
    Module(key="stock", label="Stok ve depolar", kind="business", order=96,
           summary="stok hareketleri (siparis, mal gelisi, fire, sayim), az kalan uyarisi, tedarikci defteri",
           form_label="Stok ve tedarik", role_form_label="Stok ve tedarik", interactive=False,
           migrations=("020_stock.sql",),
           actions=(Act("stock.levels", "kalemlerin stogunu, az kalanlari ve son hareketleri gosterir", say="Stokta ne kaldı?"),
                    Act("stock.move", "stok hareketi yazar: mal geldi (restock), fire (waste) ya da sayim (count)", write=True,
                        args=(("item", "sunulanlar listesindeki kalem adi, aynen"),
                              ("kind", "restock (geldi/uretildi), waste (fire/bozuldu/kirildi) ya da count (sayimda su kadar var)"),
                              ("qty", "adet, tam sayi"))))),
    Module(key="cashbook", label="Gelir-gider defteri", kind="business", order=97,
           summary="isletmenin kendi gelir-gider kaydi (para hareketi degil): elle kayit, teslim edilen siparis / gecmis randevu / "
                   "mal gelisi tek dokunusla; aylik net ve mali musavire dokum",
           form_label="Gelir-gider defteri", role_form_label="Gelir-gider defteri", interactive=False,
           migrations=("022_cashbook.sql",),
           perms=(("cashbook.read", "Gelir-gider defterini görür"), ("cashbook.write", "Gelir-gider defterine yazar / düzeltir")),
           actions=(Act("cashbook.month", "bu ayin gelirini, giderini, netini ve deftere yazilmayi bekleyen isleri gosterir",
                        say="Bu ay ne kazandım?"),
                    Act("cashbook.add", "gelir-gider defterine elle kayit yazar (tutari kullanici soyledi; tahmin etme)", write=True,
                        args=(("kind", "income (gelir) ya da expense (gider)"),
                              ("amount", "kullanicinin soyledigi tutar, TL (or. \"1250,50\"); soylemediyse bu eylemi onerme"),
                              ("category", "kisa kategori: Kira, Elektrik, Maaş, Mal alımı, Satış..."),
                              ("date", "YYYY-MM-DD (bugun/dun tarihe cevrilmis); yoksa bugun"),
                              ("note", "kisa not; yoksa null"))))),
    Module(key="workorder", label="İş emirleri", kind="business", order=94,
           summary="isletmenin ustlendigi isler: ne yapilacak, kimin icin, ekipten kim, kalemler ve tutar, teslim gunu, durum; "
                   "musteri baglantidan tutari onaylar, teslim edilen is deftere aday olur",
           form_label="İş emirleri", role_form_label="İş emirleri", interactive=False,
           migrations=("024_work_orders.sql",),
           perms=(("workorder.read", "İş emirlerini görür"), ("workorder.write", "İş emri açar / yürütür")),
           actions=(Act("workorder.list", "acik is emirlerini, bugun teslim edilecekleri ve gecikenleri gosterir",
                        say="Açık işlerim neler?"),
                    Act("workorder.status", "bir is emrinin durumunu degistirir (basla, beklemeye al, bitti, teslim et, iptal)",
                        write=True,
                        args=(("order", "is emri numarasi (or. 3) ya da basligi / musteri adi"),
                              ("status", "in_progress (basladi), waiting (bekliyor), done (bitti), delivered (teslim edildi) ya da cancelled"))))),
    Module(key="package", label="Abonelik ve paket", kind="business", order=93,
           summary="musteriye satilan kullanim hakki: seans paketi, aylik abonelik, yikama karti; kalan hak, bitis gunu, "
                   "yenileme; satis deftere aday olur (para hareketi degil)",
           form_label="Abonelik ve paket", role_form_label="Abonelik ve paket", interactive=False,
           migrations=("025_packages.sql",),
           perms=(("package.read", "Paketleri görür"), ("package.write", "Paket satar, kullanım düşer")),
           actions=(Act("package.list", "gecerli paketleri, hakki bitmek uzere olanlari ve yenilemesi yaklasanlari gosterir",
                        say="Paketi bitenler kimler?"),
                    Act("package.use", "bir musterinin gecerli paketinden bir hak duser (or. bir seans kullandi)", write=True,
                        args=(("customer", "paketi olan musterinin adi"), ("note", "kisa not; yoksa null"))))),
    Module(key="promo", label="Kampanyalar", kind="business", order=92,
           summary="sayfadaki fiyatlara sureli indirim; indirimi ve suresini isletme soyler",
           form_label="Kampanyalar", role_form_label="Kampanyalar", interactive=False,
           migrations=("063_promotions.sql",),
           actions=(Act("promo.list", "yayindaki, baslayacak ve duraklatilan kampanyalari getirisiyle gosterir (duraklat / surdur / bitir)", say="Kampanyalarım nasıl gidiyor?"),
                    Act("promo.add", "sayfadaki fiyatlara indirim kampanyasi baslatir (indirimi kullanici soyledi; oneri ve tahmin yazma)", write=True,
                        args=(("value", "kullanicinin soyledigi indirim, tam sayi; soylemediyse bu eylemi onerme, promo.list yaz"),
                              ("unit", "percent (yuzde) ya da amount (TL)"),
                              ("items", "sunulanlar listesinden adi gecen kalemler, aynen, liste; hepsi ya da soylemediyse null"),
                              ("days", "kac gun surecek, 1-92; soylemediyse null"),
                              ("title", "kampanyanin adi, kullanici soylediyse (or. Yılbaşı); yoksa null"))),
                    Act("promo.set", "bir kampanyayi duraklatir, surdurur ya da bitirir", write=True,
                        args=(("promo", "kampanyanin adi, kullanicinin sozuyle; soylemediyse null"),
                              ("action", "pause (duraklat, durdur), resume (surdur) ya da end (tamamen bitir)"))))),
    Module(key="team", label="Ekip ve yetkiler", kind="business", order=6,
           summary="isletmeye kisi davet etme; yonetici, calisan, muhasebeci; izinleri sahip verir",
           form_label="Ekip ve yetkiler", role_form_label="Ekip ve yetkiler", interactive=False,
           migrations=("016_members.sql",),
           actions=(Act("team.members", "isletmenin uyelerini ve izinlerini gosterir", say="Ekibimde kimler var?"),)),
    Module(key="page", label="İşletme sayfası", kind="business", order=5,
           summary="isletme sayfasinin durumu, baglantisi; yayindan kaldirma",
           form_label="Sayfa", role_form_label="Sayfa", interactive=False,
           faces=(Face("page.profile", "İşletme bilgisi", "ad, tur, konum (il/ilce), sunulanlar ve isletmenin yazdigi fiyatlar, calisma saatleri"),),
           actions=(Act("page.status", "sayfanin durumunu, baglantisini ve bekleyen isleri ozetler", say="Sayfam nasıl gidiyor?"),
                    Act("page.unpublish", "sayfayi yayindan kaldirir (sonra yeniden yayinlanabilir)", write=True))),
)

REGISTRY: dict[str, Module] = {m.key: m for m in MODULES}
