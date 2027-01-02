# Onaylı ekranlar ve özellikler

Buradaki her satır, proje sahibinin onayladığı ve çalışır durumda kalması gereken bir şeydir. Her satırın en az bir otomatik
denemesi vardır (`@onayli("kimlik")`); denemeler her PR'da telefon ve bilgisayar boyutunda, gerçek tarayıcıda çalışır.

**Eklemek serbesttir.** Yeni alan, tür, işlem, soru, düğme ya da daha zengin metin hiçbir satırı bozmaz. Denemeler "şu var ve
çalışıyor" diye bakar; birebir metin, tam sayı, piksel ya da ekran görüntüsü karşılaştırmaz. Tür ve işlem adı da yazmaz, sözlükten seçer.

**Bir satırı kaldırmak ya da değiştirmek** yalnız proje sahibinin onayıyla olur: aynı PR'da bu dosya ve denemesi güncellenir,
PR açıklamasındaki "Kaldırılan" satırında kimliği yazılır (`scripts/pr_denetimi.py` denetler). Proje sahibi yeni bir ekranı ya da
davranışı onaylayınca aynı PR'da buraya bir satır ve denemesi eklenir.

## Ana ekran

- `ana-denklem`: Boş ekranda denklemin bütün satırları açık durur: Kim, Rol, Ne, İşlem, Sonuç. Kim satırında yapay zekâ vekili dahil bütün aktörler vardır. (PR 170, 172)
- `ana-dokunarak`: Tür ve işlem yazmadan, dokunarak seçilir; cümle kutuya gelir, "Bu işi başlat" işi başlatır. (PR 172)
- `ana-rol`: Rol satırında kullanıcının rolü, yaygın roller ve meslekler seçilebilir. (PR 174)
- `ana-ipucu`: Yazarken işlem ve tür kendiliğinden önerilir, dokununca seçim olur. (PR 170)
- `ana-tanitim-yok`: Ana ekranda "nasıl çalışır" gibi klasik tanıtım metni yoktur. (PR 170)
- `ana-butun-turler`: "Bütün türler, işlemler ve iller" bölümü görünür; tür sayfalarına ve 81 ile bağlanır. (PR 173, 174)

- `ana-oneri`: Süren işe uyan yayındaki sayfa ve ilanlar yazma kutusunun altında önerilir, kampanyası olan işaretlidir. (PR 127)
- `ana-oneri-is`: Ana ekranda süren her işin kendi önerileri vardır: iş başına en çok 6 kayıt, en çok 3'ü sponsorlu ve etiketli; görmek için yana kaydırmak gerekmez. (PR 190)
- `ana-rol-icerik`: Soldan rol seçilince ana ekrandaki öneriler, hızlı işler ve denklemdeki rol o rolünkidir; "Tümü"nde bütün rollerinki bir aradadır. (PR 196)
- `ana-gezinme`: "faturalarım", "işlerim" gibi kısa istekler iş açmaz, istenen sohbetin içinde açılır. (PR 79, 118, 270)
- `kredi-sohbette`: Kredi bakiyesi, yükleme, harcama, faturalar ve iade sohbette istenince aynı yerde açılır, istenen bölüm açık gelir; yarım kalan ödeme formu araya soru yazınca bozulmaz. (PR 270)
- `arac-sohbette`: Kredim, Stok, Defter, Takvim ve öteki araçlar ayrı sayfa değildir: sohbetin içinde vekilin cevabı olarak açılır, yazma kutusu hep ekrandadır, menüden açınca önceki konuşma silinmez. (PR 270)
- `ana-arama`: "Sadece mavi renkli bmw 500000 e kadar" gibi bir cümle iş açmaz; uyan yayındaki kayıtlar sohbette sıralanır (tutar verildiyse ucuzdan pahalıya), yakın olanlar neyi tutmadığıyla ayrı durur. Her türde aynı çalışır. (PR 205)
- `ana-arama-daralt`: Ölçüte dokununca o ölçüt çıkar, "450 bine kadar" gibi kısa bir ek aynı listeyi değiştirir; kayıt pencerede incelenir, iş yalnız "Bu aramayla iş başlat" denince başlar. (PR 205)
- `ana-arama-resim`: Arama listesinde resmi olan kayıt büyük resmiyle görünür, adı ve fiyatı yanındadır. (PR 221)
- `arama-muadil`: Aranan ürün satışta yoksa aynı işi gören ürünler "Muadil ürünler" başlığında nedeniyle, aynı ihtiyacı gideren hizmetler ayrı durur; hizmete dokununca o istek başlar. (PR 255)
- `rol-degisince-orta`: Bir iş ya da ilan açıkken soldan başka rol seçilince ortada o rolün ana ekranı açılır; geri tuşu kayda döner. "Tümü" kaydı kapatmaz. (PR 195)
- `rol-ayrinti`: Rol seçilince sağda o rolün ayrıntıları açılır: sayfası, işleri, hızlı işleri, araçları, mesleği ve belgeleri. Kapatan kişiye kendiliğinden açılmaz; soldaki "Rolün ayrıntıları" ile her zaman açılır (telefonda da). (PR 255)

- `aydinlatma-pencere`: Aydınlatma metni sayfanın içinde yer kaplamaz, pencerede iki cümlelik bir bilgilendirme ve tam metnin bağlantısı olarak açılır; okumak isteyen bağlantıdan okur, kutu işaretletilmez, açılışta tek düğme vardır, bağlantı ve düğme hep görünür. Dışarı dokunarak kapatan kişi sayfada kalır, metin okunmadan yazdığı gönderilmez, iş başlatırken yeniden sorulur. (PR 192, 200, 242)

## Giriş sayfaları (il, ilçe, tür)

- `giris-ilk-ziyaret`: Aramadan ilk kez gelen kişi sayfayı görür; düğmeye dokununca aydınlatma metni sorulur ve iş başlar. (PR 167, 181)
- `giris-kabuk`: Sayfanın içeriği uygulamanın üstüne taşmaz: ana ekranın içinde, denklemin altında durur; tür denklemde seçili gelir. (PR 175)
- `giris-isletmeler`: Rehberdeki işletmeler adı, telefonu ve adresiyle listelenir. (PR 175)
- `giris-isletme-pencere`: Listedeki işletmeye dokununca pencere açılır: rol, işlem ve sonuç görünür; ilk kez gelen de oradan o işletmeyle iş başlatır. (PR 193)
- `isletme-ustlen`: İşletmenin sahibi aynı pencerede telefonuyla kaydolup işletmeyi üzerine alır, sayfasını kurar, rehber satırını gizleyebilir. (PR 193)
- `isletme-puan`: Rehberdeki işletmeyle tamamlanan iş puan ve yorum bırakır; puan listede ve pencerede görünür. (PR 193)
- `isletme-urun-hizmet`: İşletme penceresinde türüne göre ürün ve hizmetler, yer ayırtılan işlerde gün işaretlenir; seçilenler işe ve hazır mesaja yazılır. Listesi olmayan işletmenin sahibine "ekle" çağrısı görünür. (PR 194)
- `isletme-kendi-listesi`: Sahibi sayfasını açtıysa pencerede kendi ürün, hizmet ve fiyatları görünür, randevu oradan istenir. (PR 194)

## İşin yürümesi

- `adimli-is`: Birden çok adımı olan iş sohbetin içinde adım adım ilerler: yasal adımları da yazar, vekil kendi payını kendiliğinden yapar, kişi kendi adımını işaretler; sonunda ihtiyacın karşılanıp karşılanmadığı sorulur. (PR 269, 271)
- `adimli-sayfa`: Bir mesleğe ya da işletmeye başlayan kişi, izin ve belge adımları sürerken sayfasını aynı işten hazırlamaya başlayabilir. (PR 271)
- `iptal-kapatir`: İşin içinde "iptal" ya da "kapat" yazınca iş, hangi türden olursa olsun gerçekten kapanır, penceresi de kapanır; yayında ya da tamamlanmış bir şey varsa önce bir kez sorulur. (PR 273)
- `kapat-pencere`: Yayındaki işin (sayfa, ilan, tedarikçi kataloğu) penceresinde "Kapat" yazınca pencere kapanır, yayın sürer; işin kendisi "iptal" ile kapanır. (PR 274)
- `son-pencere`: "Son pencereyi aç" yazınca en son kapatılan pencere gerçekten açılır. (PR 274)
- `kayit-sohbet`: Ürün, ilan ve işletme sayfalarında da vekile yazılır; vekil bakılan kaydı bilir, satın alma ya da soru bölümünü aynı sayfada açar. (PR 274)
- `is-pencere`: Ana ekrandan başlayan iş açılır pencerede ilerler, sohbet arkada kalır, aşamalar görünür. (PR 150, 154)
- `is-bastan-yayina`: Bir cümleden yayın adımına kadar bütün kartlar dokunarak ilerler ve ilan yayınlanır. (PR 136)

- `teklif-usta`: Teklif istenen kişi hesap açmadan, bağlantısından teklif verir ve aynı yerde yazışır. (PR 2, 86)
- `is-inceleme`: İş ekranında en çok 10 kayıt (en çok 3'ü sponsorlu) görünür; her biri açılan pencerede incelenir, oradan da teklif istenecekler seçilir. (PR 190)
- `inceleme-sayfasi-sagda`: Penceredeki kaydın sayfası arkada ya da ayrı pencerede değil, aynı pencerenin sağ tarafında açılır; soldaki yerinde durur. Altında paylaşma, tam sayfa ve şikâyet vardır. (PR 257)
- `pencere-ayni-seyi-verenler`: Kaydın ve işletmenin penceresinin sağında aynı ürün ya da hizmeti verenler kendi yazdıkları fiyatlarla durur; birine dokununca sağ taraf genişler ve o açılır, "Geri" listeye döner. (PR 257)
- `teklif-secim`: Teklif gelince vekil gerekçesiyle tek öneri getirir; seçince iş iki tarafın onaylayacağı adımlarla sürer. (PR 78, 82)
- `plan-oylama`: Plan bağlantısını alan kişi kayıt olmadan katılır ve seçenek oylar; sonucu sahibi kesinleştirir. (PR 71, 72)
- `is-sonuclandi`: Kapanan iş sonucuyla salt okunur açılır, benzeri başlatılabilir. (PR 116)
- `islem-kendiliginden`: Sözlükte olmayan işlem proje sahibine sorulmadan açılır ve isteyen kişinin işi yürür; 5 farklı kişi isteyince herkese açılır, kendi sonucuyla kapanır. İşe alım, bağış ve sağlık yönetici onayını bekler, nedeni kullanıcıya söylenir. (PR 208)

## Yayın adımı

- `yayin-resim-ustte`: Resim ekleme alanı ilan metninin ve bilgilerin üstündedir. (PR 177)
- `yayin-resim`: Birden çok resim eklenir, kapak seçilir, resim kaldırılır. (PR 168)
- `yayin-urun`: Ürün ilanında ad, fiyat ve alıcının seçeceği seçenekler görünür; ad ve fiyat orada düzeltilir. (PR 178)
- `yayin-metin`: İlan metni önerilir, eksik bilgi sorulur, "Bunu kullan" denmeden yayına girmez. (PR 176)
- `yayin-google`: "Google'da böyle görünür" kutusu vardır, il eklenebilir. (PR 180)
- `ilan-bilgi-kaybolmaz`: Verilen her cevap ilanda görünür ve ilan metnine gider; hiçbiri sessizce düşmez. (PR 180)

## Yayındaki ilan

- `ilan-sayfasi`: İlk kez gelen kişi resimleri, adı, fiyatı, bütün bilgileri ve onaylı metni görür; sahibine not bırakabilir. (PR 168, 176, 178)
- `ilan-secenek`: Alıcının seçtiği seçenekler bıraktığı nota yazılır. (PR 178)
- `ilan-arama`: Google'a giden sayfada ad, resim, bilgiler ve metin vardır; açıklama fiyatla başlar. (PR 169, 179)
- `ilan-urun-duzen`: Ürün ilanında resim, ad, fiyat, seçenekler ve satıcı kutusu tek karttadır, ürün bilgileri altında kendi kartındadır. Telefonda fiyat ve düğme ekranın altında sabit durur, not kutusu gelince çekilir. (PR 221)
- `ilan-fiyat-sor`: Fiyatı yazılmamış üründe düğme "Fiyat sor"dur; soru ve seçilenler nota yazılı gelir. (PR 221)
- `ilan-siparis`: Alıcı ürünü sohbette tek cümleyle ya da ilandan satın alır: ürün, seçenek, toplam ve adres tek karttadır, kartla ödeme aynı yerde açılır, ödeyince "Satın alındı" yazar. Satış açılmadıkça ilan eskisi gibidir. (PR 222)
- `siparis-odeme-iade`: Ödenen sipariş satıcının önüne kendiliğinden gelir; satıcı kargo takip numarasını yazar. İptalde ve iadede para alıcının kartına kendiliğinden döner; satıcı iadeyi yalnız gerekçesini yazıp reddeder. (PR 222)

## İşletme sayfası

- `sayfa-musteri`: Müşteri sayfayı onay istenmeden görür; düğmeler ilgili forma götürür, kalemden gelince kalem seçilidir. (PR 151)
- `sayfa-sahibi`: Sahibi sayfasını müşterinin gördüğü gibi görür, "Sayfanı yönet" bağlantısı vardır. (PR 151)

- `sayfa-kurulum`: Sayfa kurulumu adım adım ilerler; adını yazıp "İleri" demek tek dokunuşta yeter. (PR 38, 131)
- `sayfa-ayar-kalir`: Kaydedilmiş sayfa (taslak, yayından kalkmış) açılıp yeniden kaydedilince sahibinin seçtiği hiçbir ayar silinmez: sipariş, stok, teslim, kiralama, randevu, ekip, arama başlığı. (PR 135, 203)
- `sayfa-iletisim`: İşletme sayfası telefonsuz yayınlanmaz, telefonu ve açık adresi müşteriye görünür; evden çalışan adresini il/ilçe düzeyinde tutar. (PR 221)
- `sayfa-google`: İşletme sayfası Google'a açık yayınlanır, bu yayınla adımında yazar; sahibi sayfasından tek dokunuşla kapatır ve açar. (PR 221)

- `siparis-adres`: Adrese teslim ve kargoda alıcıdan adres sorulur, gelip almada sorulmaz. İşletme onaydan önce yalnız il ve ilçeyi görür, onaylayınca adresin tamamını açar. (PR 220)
- `randevu-kendiliginden`: İşletme isterse randevu ayarından açar, boş saate gelen randevu hemen onaylanır. Kapalı gelir; açılmadıkça her isteği işletme onaylar. (PR 197)
- `randevu-kapora`: İşletme isterse kapora ister. Müşteri işletmenin hesabını yalnız randevusu onaylanınca görür ve parayı doğrudan oraya gönderir; işletme gelince işaretler. (PR 199)
- `isletme-ucreti`: Randevu, kiralama ve siparişte işlem ücretini yalnız işletme öder. Onaylarken tutarı görüp kabul eder; iş gerçekleşince kesilir, gerçekleşmezse geri döner. Müşteriden istenmez. (PR 291)
- `meslek-sayfasi`: Avukat ve sağlık meslekleri sayfa açar ve randevu verir; formda ve sayfada fiyat, indirim ve kapora olmaz. Avukattan baro sicil numarası istenir ve sayfasında görünür. (PR 207)
- `meslek-musteri`: Bu mesleklerden birini arayan teklif toplamaz; işine uyan sayfaları görür, birinden randevu ister. Bu mesleklerde sponsorlu yer ve puan yoktur. Diyetisyen, psikolog, fizyoterapist gibi genel sağlık alanlarında teklif de istenir. (PR 207, 255)
- `saglik-genel`: Diyetisyen, psikolog, fizyoterapist, konuşma terapisti, evde hemşirelik gibi alanlardan teklif istenebilir; hekim, diş hekimi ve klinikte istenmez. (PR 255)

## İşletme araçları ve yönetim

- `arac-ekranlari`: Stok, iş emirleri, paketler, gelir-gider, kampanyalar, izinler, müşteri defteri, belgeler, Kredim, öne çıkar ve Panelim açılır, girilen kaydı gösterir. (PR 41-43, 60-62, 109, 120, 123, 124, 128)
- `arac-listesi`: Üyenin sol kenarında verisi olan araçları listelenir. (PR 115)
- `arac-bulunur`: İşletme sayfası olan üye, içinde henüz kaydı olmayan araçları da menüde "Diğer araçlar" altında bulur ve açar; sayfasına uymayan araç çıkmaz. (PR 255)
- `yonetim-ekranlari`: Yönetim, ayarlar ve şablonlar ekranları yetkili kişiye açılır. (PR 40, 133, 145)
- `yonetim-kurulum`: Sunucuda çalıştırılmamış veritabanı adımı varsa Yönetim'in başında adı ve komutuyla yazar. (PR 255)
- `yonetim-celiski`: "Gerçekleşti mi?" sorusuna iki taraf farklı cevap verirse yetkili kişi kararı gerekçesiyle Yönetim'de verir. (PR 255)

## Bütün site

- `site-acilir`: Bütün sayfalar telefonda ve bilgisayarda hatasız açılır, yana taşmaz; sunucunun düz hali uygulamanın üstünde kalmaz. (PR 151, 175)
