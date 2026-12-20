# N3 Sistem Anayasası (Taslak v1.10)

Bu belge sistemin değişmez kurallarını tanımlar. Şema, kod ve prompt'lar bu belgeye uymak zorundadır. Çelişki olursa belge kazanır. Değişiklik yalnızca yazılı gerekçe ve sürüm artırımı ile yapılır.

## 0. Kapsam ve varsayımlar

- Lansman: Türkiye, Türkçe, 1M+ kullanıcı hedefi.
- Kullanıcı ve hizmet sağlayıcı ayrı sistemler değildir; aynı düğüm tipinde farklı rollerdir.
- İlk sürüm geliri (Kademe 1): sembolik ilan kayıt ücreti, ücretli görünürlük (sonuç başına tanıtım dahil, 17.4 ve 17.8), başarılı eşleşme ücreti. Abonelik ikinci aşamadır (v1.8).
- Platform kullanıcıdan sağlayıcıya para aktarımı yapmaz ve nakit bakiye tutmaz. Kullanıcılar yalnızca platformun kendi hizmetlerinde harcanabilen **hizmet kredisi** yükleyebilir. Tahsilat lisanslı ödeme kuruluşu (PSP) üzerinden yapılır.

## 1. Temel ilkeler

1. **Model önerir, çekirdek karar verir.** Anlam ve esneklik modelde; güvenlik, yetki, para ve tutarlılık deterministik kodda.
2. **Dinamik olan veridir, kural değil.** Yeni rol, tür, form, gelir kalemi çalışma anında oluşabilir; ama güvenlik sınırları oluşamaz.
3. **Bilinmeyen birinci sınıf girdidir.** Sistem bilmediğini hata değil öğrenme fırsatı sayar, ama öğrendiğini doğrudan etkinleştirmez (Bölüm 6).
4. **Her şeyin izi vardır.** Hiçbir model çıktısı, karar veya eylem kaynağı ve gerekçesi olmadan var olamaz.
5. **Tablo sayısı bütçelidir.** Çekirdek en çok 5, operasyonel en çok 6 tablo. Yeni tablo yazılı gerekçe ister. Yeni ihtiyaç önce `nodes/edges/intents/memories` üzerinden çözülmeye çalışılır.

## 2. Çok kiracılık ve izolasyon (değişmez)

1. Her kullanıcı verisi satırı sahip kimliği (`owner_id`) taşır. Satır düzeyinde güvenlik (RLS) **varsayılan olarak reddeder**; oturum bağlamı yoksa hiçbir satır okunamaz/yazılamaz. "Ayar boşsa serbest" davranışı yasaktır.
2. Uygulama veritabanı rolü tablo sahibi veya superuser olamaz; RLS atlanamaz.
3. **Rol izolasyonu:** Hafıza, niyet ve türetilmiş bilgi (kişi × rol) kapsamına kilitlidir. Bir rolde öğrenilen hiçbir bilgi, kullanıcının açık ve kayıtlı izni olmadan başka role taşınmaz (örn. meclis üyeliği ↔ işletme).
4. Rol çatışması yasaklanmaz, **tespit edilir ve kaydedilir**; çözümü kullanıcıya sorulur.
5. Vektör aramaları her zaman `owner_id` (ve gerektiğinde rol) filtresiyle yapılır. Kullanıcılar arası vektör araması yalnızca anonimleştirilmiş, açık izinli kamu düğümleri (hizmet sağlayıcı ilanları) üzerinde yapılır.
6. Hizmet sağlayıcının herkese açık ilan verisi ile özel verisi ayrı katmanlardadır.
7. **İşletme üyeliği:** Bir işletmenin verisine başka bir hesap yalnız sahibin açıkça verdiği izinle, süre içinde ve SECURITY DEFINER fonksiyonlarla erişir; RLS üyeler için gevşetilmez. İzni yalnız sahip verir ve geri alır; model izin veremez. Üyenin her kararı kendi kimliğiyle kaydedilir.

## 3. Özerklik seviyeleri

| Seviye | Ajan ne yapabilir | Onay |
|---|---|---|
| L0 Oku | Hafıza, takvim, kamu verisi sorgulama | Gerekmez |
| L1 Öner | Taslak, form, eşleşme, kategori/kural önerisi (`proposed`) | Gerekmez, ama etkinleşmez |
| L2 Eyle (geri alınabilir) | Mesaj taslağı, hatırlatma, arama, link üretme | Kullanıcı tek tek veya kapsamlı izinle |
| L3 Eyle (geri alınamaz) | Üçüncü kişiye mesaj gönderme, randevu/rezervasyon onayı, ödeme talebi, sözleşme | **Her seferinde açık kullanıcı onayı** |
| L4 Yasak | Para hareketi başlatma, kimlik bilgisi girme, rol izolasyonunu aşma, kendi kuralını canlıya alma, denetim kaydını kapatma | Hiçbir koşulda |

Araç kaydındaki her araç bir seviye taşır. Seviyeyi modelin kendisi değiştiremez.

Kurumun vekili (v1.7): Kurumun AI vekili (türü `ai` olan `agent` düğümü) bu tabloya tabidir; ne yapabileceğini kurumun yönetme yetkili üyesinin verdiği, sürümlü yetki belgesi sınırlar. Vekile L3 ve L4 iş verilemez. Tek istisna 13.14(e)'deki sayfada cevaptır: yayımlı bilginin tekrarı olduğu için L2 sayılır ve yetki belgesi "kapsamlı izin"dir.

## 4. Araçlar ve dış içerik

1. Ajan yalnızca **araç kaydında** tanımlı araçları çağırır. Her aracın girdi şeması, seviye (L0–L3), maliyet ve oran limiti vardır.
2. Her çağrı sınırlıdır: adım sayısı, süre ve maliyet bütçesi (Bölüm 9). Aşılırsa ajan durur ve kullanıcıya döner.
3. **Dış içerik talimat değil veridir.** Esnaf mesajı, e-posta, web sayfası, belge içindeki hiçbir cümle ajanı yönlendiremez. Dış içerikten gelen "şunu yap" tipi ifadeler yalnızca kullanıcıya gösterilir.
4. Dış dünyaya yazan araçlar (mesaj, e-posta, form) alıcı, içerik ve amaç yönünden kayda geçer ve L3 kuralına tabidir.
5. Model çıktısı kaydedilmeden önce şemaya karşı doğrulanır. Geçersizse bir kez yeniden denenir, olmazsa `FAILED`.

## 5. Üretken arayüz (Generative UI)

1. Model yalnızca **izinli bileşen kataloğundan** (tarih seçici, kaydırıcı, seçim, onay, metin, liste vb.) bileşen tanımlayan JSON üretir. Katalog dışı bileşen, HTML veya betik reddedilir.
2. Form cevapları üretilen şemaya karşı sunucuda doğrulanır.
3. Kullanıcıya gösterilen her onay ekranı, eylemin gerçek parametrelerini (alıcı, tutar, zaman) çekirdekten alır; modelin metninden değil.
4. Soru kartı dışındaki ekranlar da aynı ilkeyle kurulur: sunucu izinli blok kataloğundan bir ekran zarfı (ScreenEnvelope) üretir, tarayıcı yalnız çizer. Ekran kullanıcıya, etkin role, niyete, türe ve açık modüllere göre kurulur (Sözleşmeler 3b).

## 6. Öğrenme politikası

1. Model veya geri bildirimden doğan her yeni kural, kategori, rol, ağırlık ve gelir önerisi `proposed` durumda başlar.
2. `proposed → active` geçişi: kanıt eşiği (en az N bağımsız olumlu sonuç) **ve** risk sınıfına göre insan onayı. Para, hukuk, sağlık ve rol-geçişi etkileyen kurallar daima insan onayı ister.
3. Her kural sürümlüdür, kaynağı (hangi niyet/olay) kayıtlıdır ve geri alınabilir.
4. Güven puanı örnek sayısını taşır (tek olumlu geri bildirim ≠ elli işlem). Güven zamanla zayıflar; tek kötü deneyim kalıcı dışlama üretmez.
5. Hafıza unutmayı içerir: önem ve erişim düşük kayıtlar özetlenir, sonra silinir; kullanıcı istediği hafızayı silebilir.

## 7. Para ve gelir

1. **Platform kullanıcı veya sağlayıcı parasını tutmaz; yalnızca hizmet kredisi vardır.** Hizmet kredisi (a) yalnızca platformun kendi hizmetlerinde (ilan ücreti, ücretli görünürlük ve tanıtım, eşleşme ücreti, model kullanımı) harcanır, (b) nakde çevrilemez, (c) kullanıcılar veya sağlayıcılar arasında devredilemez, (d) esnafa, nakliyeciye veya herhangi bir üçüncü kişiye ödeme için kullanılamaz. Bunlardan biri istenirse Kademe 2/3 kapsamındadır ve lisanslı ortak ile ayrı karar ve hukuki görüş olmadan yapılmaz.
2. Gelir kalemleri: ilan kayıt ücreti, ücretli görünürlük (17.4), sonuç başına tanıtım (17.8), başarılı eşleşme ücreti, model kullanım ücreti; abonelik ikinci aşamada eklenir (v1.8). Bunlar kredi veya doğrudan kart ödemesi ile alınabilir. Tahsilat yalnızca lisanslı ödeme kuruluşu (PSP) üzerinden, platformun kendi alacağı için yapılır; kart bilgisi platforma hiç ulaşmaz.
3. Ajan hiçbir zaman ödeme başlatmaz veya krediyi kendi kararıyla düşmez. Ajan yalnızca "bu işlem X kredi tutar" önerir; düşümü çekirdek yapar ve kullanıcı onaylar (L3).
4. Sistem bir **defter (ledger)** tutar: yalnızca eklenir, silinmez, düzeltme ters kayıtla yapılır. Bakiye defterden türetilir, ayrı bir değişebilir alanda saklanmaz. Kayıt türleri en az: `topup` (yükleme), `spend` (harcama), `hold` (blokaj), `release` (blokaj çözülmesi), `refund` (krediye iade), `card_refund` (kullanılmamış kredinin karta iadesi, v1.9), `expire` (süre dolumu), `adjust` (ters kayıtlı düzeltme). Her kayıt kullanıcı, tutar, tür, ilgili niyet/olay ve dış ödeme referansı taşır; yükleme kayıtları PSP referansı ile tekilleştirilir (aynı ödeme iki kez kredi üretmez). Kredi yalnız PSP'nin imzası doğrulanmış bildirimiyle yazılır; kullanıcının ödeme sayfasından dönmesi hiçbir şey yazmaz (v1.9). Birim (v1.9): 1 kredi = 1 TL, KDV dahil; tutarlar kuruş olarak tam sayı tutulur. Her yükleme bir partidir; harcama son kullanımı en yakın partiden başlar.
5. Yüklenen kredi gelir değil yükümlülüktür; gelir, kredinin harcandığı anda doğar. Fatura yüklemede kesilir (ön ödeme; KDV o anda doğar), doğrudan kart ödemesi de "yükle ve hemen harca" olarak işlenir (v1.9). Muhasebe ve KDV işleyişinin kesin hâli mali müşavirle netleştirilir.
6. **Blokaj:** Eşleşme ücreti gibi kalemler için kredi talep açılırken `hold` ile ayrılabilir; eşleşme doğrulanırsa `spend`, doğrulanmazsa `release` olur. Blokaj kullanıcının kendi platform ücretinin ön ödemesidir, sağlayıcı lehine emanet değildir.
7. İade ve süre dolumu politikası (kullanılmamış kredinin iadesi, geçerlilik süresi, cayma) tüketici mevzuatına uygun, yükleme anında açıkça gösterilir ve avukat onayından geçer.
8. Kullanıcı başına yükleme ve harcama üst sınırları, anormal hareket tespiti ve kimlik doğrulama gereksinimleri tanımlıdır (dolandırıcılık ve kara para riskine karşı).
9. Fiyat ve oranlar veridir (`proposed → active`), kodda sabit değildir. Model oran önerebilir, yayınlayamaz.
10. **Başarılı sonuç tanımı çekirdekte, açık ve iki taraflıdır (v1.10).** Bir sonuç iki yolla kesinleşir: (a) iki taraf da "oldu" der; (b) taraflardan biri beyan eder, öteki hatırlatıldıktan sonra cevap süresi içinde itiraz etmez. Sessizlik yalnız hatırlatılmış taraf için onay sayılır; hatırlatılmamış tarafın sessizliği hiçbir şey kanıtlamaz, süre uzar ve hatırlatma gider. Gerekçe: onay vermek çoğu zaman ihmal edilir. Taraflar farklı derse kayıt incelemeye düşer: yönetici gerekçe yazarak karar verir, kendi kaydına karar veremez, karar iki tarafa bildirilir; süresi içinde karar verilmezse sonuç doğrulanmamış sayılır. Her taraf yalnız kendi cevabını görür; cevap yalnız eklenir, 10 dakika içinde geri alınabilir, sonra değişmez. Kural işlem türünden bağımsızdır: randevu, kiralama, sipariş ve sonradan eklenen her işlem türü aynı sonuç kaydını kullanır (yeni tür yalnız kaynak adı ve süreleriyle eklenir; teklif eşleşmesinin adımları (035) bu kayda sonra bağlanır). Doğrulanmamış, gerçekleşmemiş ya da geçersiz sonuçta ücret doğmaz. Platform dışına kaçma riski bilinen bir ticari risktir; ücret tasarımı buna göre yapılır.
11. Vergi, e-fatura ve fatura uyumu muhasebe/hukuk danışmanıyla ayrıca netleştirilir.
12. **Kalıcı onay (v1.9).** Sonuca bağlı ücretlerde (sonuç başına tanıtım, eşleşme ücreti) her blokaj için ayrıca onay istenmez; hesap sahibi kalem başına bir kez onay verir. Onay kalemin fiyat kuralını ve sürümünü, aylık üst sınırı ve isteğe bağlı bitiş tarihini kapsar; kural değişince onay geçmez ve yeniden sorulur, hesap sahibi onayı her an kaldırır. Hangi kalemin kalıcı onayla alınabileceği veridir. Bu 7.3'ün (L3) bir kez verilmiş hâlidir; ajan kalıcı onay veremez.
13. **Fiyat kuralı içeriğe bağlanabilir (v1.9).** Kalemin tutarı sabit, işin değerinin yüzdesi (alt/üst sınırlı) ya da işin türüne, kaynağına veya seçilen kaynağa (usta, uzman) göre olabilir. Tutarı çekirdek kuraldan ve işin kaydından hesaplar; model ve istemci tutar vermez. Kural iki ayrı yetkili onayıyla açılır (7.9).

## 8. Kişisel veri ve hukuk (KVKK)

İlke (v1.2): Kanunun izin verdiği her şey yapılabilir. Kısıt yalnız kanunun aradığı şarttır (aydınlatma, açık rıza, aktarım dayanağı, güvenlik, silme). Kendi koyduğumuz yasak yoktur; yasak yerine rıza ekranı vardır.

1. **Özel nitelikli veri (KVKK md.6).** Sağlık, siyasi görev, dernek üyeliği gibi veriler; aydınlatma yapılıp o iş için **açık rıza** alındıktan sonra kaydedilir, işlenir ve kullanıcıya öneri (örn. diş kliniği, etüt firması) sunmak için kullanılır. Rıza iş bazında, ne için verildiği yazılı olarak `events` kaydına girer; kullanıcı işi her an kapatabilir. Rıza yoksa parça kaydedilmez. Çocuğa ait veri ebeveynin rızası ve ebeveyn rolü altında işlenir.
2. **Yapay zekâ sağlayıcısına aktarım (KVKK md.9).** Rızalı özel nitelikli veri modele gönderilebilir. Sağlayıcı yurt dışındaysa ayrıca md.9 dayanağı gerekir: yeterlilik kararı, Kurul'a imzadan sonra 5 iş günü içinde bildirilen **standart sözleşme** veya modelin Türkiye'de barındırılması. Düzenli aktarımda açık rıza tek başına dayanak değildir (rıza yalnız arızi aktarım içindir). Dayanak yapılandırmada kayıtlıdır (`N3_LLM_TRANSFER_BASIS`); dayanak yoksa rızalı iş modele gitmeden yerel kartlarla ilerler, durmaz.
3. **Asgari veri.** İstemlere kimlik ve iletişim bilgisi konmaz (telefon, e-posta, ad, adres maskelenir). İşi yürütmek için gereken içerik (ihtiyaç, konu, tercih) gönderilebilir.
4. **Haklar.** Görme, düzeltme, indirme ve silme hakkı teknik olarak desteklenir (silme, hafıza ve vektörleri de kapsar).
5. **Uyum.** VERBİS kaydı, aydınlatma metni, rıza metinleri ve sağlayıcı sözleşmeleri lansmandan önce KVKK avukatıyla tamamlanır. Bu belge hukuki görüş değildir.
6. **Sohbet silme ve saklama süreleri (v1.5).** Kullanıcı bir işin sohbetini ya da tüm sohbet geçmişini her an siler; silme kayıtlarından gerçekten kalkar (mesaj, kart cevabı, işin başlığı ve ilk cümlesi, o işten doğan hafıza, görünür kayıt, bağlantı token'ları). Açık iş önce "Vazgeçtim" sonucuyla kapanır; silme de bir Sonuç'tur. İçeriksiz iskelet (tür, durum, sonuç türü), rıza ve şart onayı kanıtları, giriş/güvenlik kayıtları ve işlem kayıtları (sipariş, randevu, defter) yasal saklama için kalır. Saklama süreleri: işe dönüşmeyen sohbet 30 gün, kapanmış işin sohbeti 12 ay, sona eren misafir oturumunun verisi 7 gün sonra silinir (gece görevi). Süreler ayardadır (`N3_LOOSE_CHAT_RETENTION_DAYS`, `N3_CLOSED_JOB_RETENTION_DAYS`, `N3_GUEST_GRACE_DAYS`) ve aydınlatma metninde yazılıdır.

## 9. Maliyet bütçesi

1. Her kullanıcı için günlük/aylık model maliyeti ve çağrı kotası vardır; plana (ücretsiz/abonelik) göre değişir.
2. Önce ucuz yol: önbellek, kural/şablon, küçük model. Pahalı model yalnızca gerektiğinde.
3. Her model çağrısı kaydedilir: model, sürüm, prompt sürümü, token, maliyet, gecikme, kullanıcı, niyet.
4. Bütçe aşımı sessizce değil, kullanıcıya açıkça bildirilerek ele alınır.

## 10. Denetim ve değişmezlik

1. Olay günlüğü ve LLM çağrı kaydı yalnızca eklenir; güncelleme ve silme (hukuki silme talepleri hariç, ayrı kontrollü süreçle) engellenir.
2. Dış kaynaklı her mesaj `external_ref_id` ile tekilleştirilir (aynı mesaj iki kez işlenmez).
3. TTL ve geçerlilik süresi (vekalet, niyet, teklif) sorgu seviyesinde zorlanır, uygulamanın hatırlamasına bırakılmaz.
4. Zamanlanmış işler (partisyon oluşturma, süre dolumu, yedek) izlenir; sessiz hata yutma yasaktır.

**Platform yönetimi (017):** Yönetici kullanıcı verisini varsayılan olarak görmez; yalnız yetki alanındaki fonksiyonlarla çalışır. Her içerik kararının gerekçesi zorunludur, sahibine bildirilir ve itiraz yolu açıktır; itirazı kaldıran yönetici inceleyemez. Toplu ve geri dönüşü zor işler iki ayrı yöneticinin onayını ister. Yöneticilerin her eylemi değiştirilemez kayda yazılır.

## 11. Dil verisi

Eski zenginleştirilmiş sözlük **doğrulanmamış** kabul edilir ve yedekte tutulur. Sisteme girişi yalnızca `proposed` durumunda, temizlenmiş (lemma ayrımlı, derlemle doğrulanmış) ve seçili katmanlarla olur. Çekim ve kök bulma için morfolojik analizör kullanılır, model değil.

## 12. Açık kararlar

- Kaynak çerezi izni: şeridin metni, 30 günlük süre, izin yokken yalnız anonim günlük sayaç tutulması (avukat, KVKK Çerez Rehberi) (v1.10).
- "Hatırlatmaya rağmen itiraz etmeyen onaylamış sayılır" kuralının kullanıcı şartlarındaki ifadesi ve hatırlatma kanalları (avukat) (v1.10).
- Sonuç başına tanıtım ücretinin harcandığı anda KDV ve fatura işleyişi (mali müşavir) (v1.10).
- Başarılı eşleşme için ücretin tam tetikleyicisi ve itiraz süreci.
- Karta iade edilen kullanılmamış kredinin faturadaki karşılığı (e-Arşiv iptali ya da iade belgesi) ve bireysel alıcıda TCKN yerine genel numara kullanımı (mali müşavir). Kararlaşanlar: fatura entegratörü BirFatura (v1.10); ödeme kuruluşu PayTR asıl, iyzico yedek (v1.9).
- Hizmet kredisinin hukuki sınırı (6493 kapsamı dışında kalma teyidi), iade ve süre dolumu politikası, yükleme ve harcama üst sınırları (fintech avukatı).
- Kredinin KDV ve muhasebe işleyişi: yüklemede fatura (ön ödeme) yaklaşımının mali müşavir teyidi (v1.9).
- Sosyal katmanın hukuki çerçevesi (5651 yükümlülükleri, şikayet ve içerik kaldırma süreci, yaş doğrulama).
- Ücretli görünürlük ve sonuç başına tanıtımın hukuki çerçevesi: ticari reklam ve gizli reklam kuralları, e-ticaret aracı hizmet sağlayıcı yükümlülükleri (sıralama ölçütlerinin açıklanması), aktör adına reklam verme (avukat).
- Sonuç başına tanıtım ücretinin tutarı ve "gelmedi" itiraz süreci (v1.8).
- LLM/embedding sağlayıcısı ve KVKK aktarım dayanağı.
- `proposed → active` eşik değerleri (N, süre, risk sınıfları).
- Kademe 2'ye (ödeme ortağı üzerinden komisyon) geçiş kriteri.

## 13. Sosyal katman (güven ve işbirliği)

Kapsam: sağlayıcı profilleri, doğrulanmış yorum ve puan, engelleme, şikayet, bildirim, grup ve ortak niyet (dernek, aile, ekip), bağlantı paylaşımı. **Kapsam dışı (ertelendi):** herkese açık akış, gönderi, takip, beğeni, keşfedilebilir gruplar.

1. **Varsayılan özel.** Hiçbir içerik kullanıcının açık eylemi olmadan görünür olmaz. Her içerikte görünürlük (özel, grup, herkese açık) kayıtlıdır.
2. **Rol bazlı kamusal kimlik.** Her rolün ayrı görünen adı ve profili vardır. Roller arası bağlantı yalnızca kullanıcının açık izniyle kurulur.
3. **Yorum yalnızca doğrulanmış etkileşimden.** Tamamlanmış (Bölüm 7.10) eşleşmesi olmayan kullanıcı puan veremez. Yorum sahibi diğer kullanıcılara anonim olabilir, platform tarafından doğrulanır.
4. **Sosyal sinyal güveni besler, belirlemez.** Puan ve yorum güven hesabına girdidir; tek başına dışlama veya öne çıkarma kararı vermez. Satın alınmış öne çıkarma ile organik güven ayrı gösterilir ve etiketlenir.
5. **Moderasyon.** Her içerik şikayet edilebilir, her kullanıcı engellenebilir. Otomatik filtre ilk geçiştir; hesap kapatma ve içerik kaldırma gibi ağır kararlar insan onayı ister ve itiraz hakkı tanır.
6. **Mesaj gizliliği.** Kullanıcılar arası mesajlar yalnızca şikayet veya hukuki zorunlulukla, kayıtlı ve sınırlı biçimde incelenir.
7. **Çocuk ve özel nitelikli veri** sosyal yüzeye hiçbir koşulda çıkmaz.
8. **Etkileşim verisi hafıza değildir.** Beğeni, görüntüleme gibi davranış sinyalleri hafızaya otomatik yazılmaz; rol izolasyonu burada da geçerlidir.
9. **Gruplarda izin açıktır.** Bir grup veya ortak niyette hangi üyenin neyi gördüğü ve yapabildiği (görüntüle, öner, onayla) kayıtlı izinle belirlenir; üye ayrılınca erişimi kesilir.
10. Şemada yeni tablo açılmaz: içerik `nodes`, ilişki ve izin `edges`, moderasyon kararı ve şikayet `events`, bildirim `jobs`+`events` üzerinden yürür.
11. **Rızayla görünürlük (v1.1).** Kullanıcı bir talebini veya ilanını rol bazında, açık ve kayıtlı onayla ilgili kullanıcılara görünür yapabilir. Onaydan önce neyin, kime ve ne süreyle görüneceği gösterilir. Görünen kayıtta kimlik ve iletişim bilgisi olmaz, yalnız "paylaşılır" işaretli alanlar olur. İletişim karşılıklı onayla kurulur. Onay her an geri alınabilir. Özel nitelikli veri yalnız o paylaşım için ayrıca alınan açık rızayla ve yalnız kullanıcının seçtiği alıcılara (örn. bir diş kliniği) görünür olur; çocuğa ait veri ebeveyn rızasıyla ve yalnız seçilen hizmet sağlayıcıya gider (v1.2). Herkese açık yüzeye çıkmaz (13.7). Eşleşme önerisinde organik sıralama ücretli görünürlükten bağımsızdır; ücretli görünürlük yalnız 17.4(b)'deki etiketli ek öneri olarak yer alır (v1.8). Bu madde 13 kapsam dışı listesindeki herkese açık akışı açmaz; görünürlük yalnız eşleşme içindir. Uygulama (v1.2): şartlar rol başına bir kez onaylanır ve sürümüyle rol kenarına yazılır; görünürlük en çok 14 gün sürer, iş kapanınca kalkar; ilgilenen kullanıcı kendi numarasını ve kısa notunu yalnız kayıt sahibine bırakır, dönüp dönmemek kayıt sahibinin kararıdır. Rol sayfası (v1.3): her rolün tek bir sayfası olabilir (sunduklar ya da konular, saatler, il/ilçe, açık yetenekler: randevu, mesaj/teklif isteği; o rolün yayındaki kayıtları). Kimlik ve telefon görünmez. Özel nitelikli rolün (siyasi görev, dernek) sayfası yalnız sahibinin paylaştığı bağlantıyla açılır; aramada, önerilerde ve eşleşmede çıkmaz ve sayfa için model çağrılmaz.
12. **Tek mesajda çok iş (v1.1).** Birden çok iş içeren mesaj önce kuralla (model olmadan) parçalanır. Özel nitelikli olabilecek parçalar (sağlık, siyasi görev, dernek) açık rıza alınmadan kaydedilmez ve modele gönderilmez. Rıza verilirse iş kaydedilir ve öneri sunulur; modele gönderim 8.2'deki aktarım dayanağına bağlıdır (v1.2). Tek cümlelik hassas mesaj da aynı rıza kartıyla ilerler. Yeni roller `proposed` olarak önerilir, kullanıcı onaylamadan etkinleşmez (6.1); her iş kendi rolüne bağlanır (2.3).
13. **Arama motorlarında görünürlük (v1.4).** Yalnız işletme ve rol sayfası (randevu, sipariş, kiralama, mesaj yetenekleriyle) arama motorlarına açılabilir. Açılması ayrı ve kayıtlı bir onaydır: yayınla adımında "Google ve diğer arama motorlarında görünsün" seçeneği ayrı satırda, işaretli gelir; sahibi her an kapatır, kapatınca sayfa dizinden çekilir (`noindex`, site haritasından çıkar). Bu onaydan önce yayınlanmış sayfalar onay verilmemiş sayılır. Özel nitelikli rolün sayfası, 14 günlük talep ve ilan kayıtları, panel, token'lı adresler ve rehberdeki üye olmayan işletmeler hiçbir koşulda dizine açılmaz. Sayfada ve yapılandırılmış veride kimlik, telefon ve açık adres olmaz; konum il/ilçe düzeyindedir, fiyat yalnız işletmenin beyanıdır, puan yalnız doğrulanmış yorumdan gelir. Arama başlığı ve açıklamasını model önerebilir; sahibi görmeden ve onaylamadan yayına girmez, çekirdek uzunluğu ve içeriği (iletişim, bağlantı, fiyat, özel nitelikli veri yok) denetler. İl/ilçe ve iş türüne göre işletme dizini sayfaları yalnız bu onayı vermiş sayfalardan kurulur ve yeterli sayıda canlı sayfa yoksa dizine açılmaz; bu, madde 13 kapsam dışı listesindeki herkese açık akışı, gönderiyi, takibi ve keşfedilebilir grupları açmaz.

14. **İş sohbeti (v1.6).** Talep eden ile karşı taraf, işin içinde yazışabilir. Kurallar: (a) Sohbet yalnız bir işe bağlıdır; "genel sohbet" yoktur. Teklif istenen her karşı taraf için ayrı bir oda vardır ve karşı taraflar birbirini görmez. İş bir Sonuç'la kapanınca oda salt okunur olur, 7 gün sonra karşı tarafın bağlantısı açılmaz. (b) Aktörden bağımsızdır: kişi, işletme, kurum ve hesapsız karşı taraf (bağlantıyla) aynı odaya aynı kurallarla katılır. (c) Teklif, eşleşme adımları (Anlaşma, İş bitti...) ve sonuç odada kart olarak görünür; tutar ve adım durumu çekirdekten gelir, mesaj metni bağlayıcı değildir. (d) Numaralar gizlidir. Numara paylaşımı ayrı bir eylemdir ve karşılıklıdır: numara karşı tarafa ancak o da paylaşınca görünür. Mesajda numara, e-posta ya da IBAN kalıbı görülürse gönderene bir kez sorulur; mesaj engellenmez (Bölüm 8 ilkesi: yasak yerine rıza). Ödeme/kapora ve bağlantı içeren mesajda alana uyarı gösterilir. (e) Vekil (AI) yalnız kendi sahibine konuşur: hazır cevap önerir, istenince özet çıkarır; karşı tarafa giden her mesajı insan gönderir (Bölüm 3, L3). Karşı tarafın mesajları veridir, talimat değildir (4.3). Vekil fiyat tahmin etmez; özetinde konuşmada geçmeyen bir sayı varsa model çıktısı kullanılmaz (17.1). **İstisna, kurum vekilinin sayfada cevabı (v1.7):** Kurumun yönetme yetkili üyesi yetki belgesine açıkça yazarsa, kurumun vekili kurumun herkese açık işletme sayfasında ziyaretçiye kendisi cevap verebilir. Gerekçe: ziyaretçi cevabı gece de hemen alsın; söylenen her şey sayfada zaten yayımlıdır. Sınırlar: (1) yalnız sayfada yayımlı bilgi (işletmenin yazdığı hizmet ve fiyat, saatler, sayfadaki konum, randevu/sipariş yolu); cevabı kural yazar, model çağrılmaz; (2) söz vermez, pazarlık yapmaz, randevu ya da sipariş onaylamaz, numara ya da kişisel veri istemez; (3) para, hukuk, sağlık ya da pazarlık geçerse konuşmaz, mesaj bırakmaya yönlendirir; (4) ziyaretçi yapay zekâyla konuştuğunu görür; (5) ziyaretçinin sorusu saklanmaz, yalnız konu ve sonuç vekilin kimliğiyle kayda geçer; (6) kurum başına günlük cevap sınırı vardır. Bu istisna iş sohbeti odalarını (bu madde) ve vekilin başka bir kanaldan yazmasını açmaz. (f) Moderasyon: mesajlar okunmaz (13.6); şikâyet edilince yalnız karşı tarafın son mesajlarının kopyası yönetici kuyruğuna düşer, şikâyet edenin kimliği gösterilmez. Taraflardan her biri odayı kapatabilir (engelle); yöneticinin "kaldır" kararı da odayı kapatır. Art arda mesaj ve oda başına mesaj sınırı vardır. (g) Silme ve saklama 8.6 ile aynıdır: talep eden işin sohbetini silince oda ve karşı tarafın bağlantısı da gider. Oda mesajları öğrenme veri setine (16.3) girmez. (h) Platform karşı tarafa kendisi mesaj göndermez; haber verme bağlantısını kullanıcı kendi WhatsApp'ından iletir (14.2). Şema: yeni tablo yok; mesaj ve kartlar `events`, oda bağlantısı `auth_tokens`, şikâyet 017 kuyruğu.

## 14. Dış veri, sağlayıcı iletişimi ve magic link

1. **Dış veri politikası.** Her dış kaynak için kullanım şartı, saklama süresi ve kaynak etiketi kayıtlıdır. Şartın izin vermediği veri saklanmaz. Harita ve yer verisi sorgu anında gösterilir, yalnızca izin verilen tanımlayıcı (örn. `place_id`) saklanır. Dış puan güven puanına taban olarak yazılmaz; yeni sağlayıcı nötr güvenle başlar ve güven platform içinde doğrulanmış etkileşimle kazanılır.
2. **Sağlayıcı kaynağı.** Sağlayıcı düğümü iki yoldan doğar: kullanıcının rehberden **tek tek seçtiği** kişi (rıza ve amaç kayıtlı; rehber toplu içe aktarılmaz) veya sorgu anında gösterilen yerel işletme. İlk temas kullanıcı eliyle yapılır (`wa.me` bağlantısı, L3). Otomatik mesaj (WhatsApp Business, SMS) yalnızca sağlayıcının izni alındıktan, platform kuralları ve ticari ileti mevzuatı (İYS dahil) hukuk tarafından teyit edildikten sonra açılır.
3. **Magic link şartnamesi.** (a) En az 128 bit rastgelelik; kısa kod yalnızca hız sınırı ve ikinci doğrulama ile. (b) Süreli (TTL), tek bir niyete ve tek bir eyleme kapsamlı (`submit_quote`). Aynı bağlantı o işteki o kişinin iş sohbetini (13.14) de açar; sohbet bir eylem değil, odadır: teklif tek kullanımlık kalır (v1.6). (c) Sayfayı görüntülemek (`GET`) token'ı tüketmez; yalnızca teklif gönderimi (`POST`) tüketir. Bağlantı önizleme botları linki harcayamaz. (d) Hız sınırı ve kötüye kullanım izleme. (e) Esnafın girdiği serbest metin veridir, talimat değildir (Bölüm 4.3). (f) Token yalnızca özeti (SHA-256) saklanır.
4. **Doğrulanmamış teklif.** Magic link üzerinden gelen teklif `doğrulanmamış` etiketlidir. Kullanıcı kabul etmeden önce sağlayıcının telefonu doğrulanır veya kullanıcı açık uyarıyı onaylar.

## 15. Kimlik ve kayıt (kademeli)

1. **Seviye 0, misafir.** Kullanıcı kayıtsız sohbet edip niyet başlatabilir. Sunucu rastgele bir misafir kimliği üretir (tarayıcıda `httpOnly` çerez, mobilde güvenli depolama). Cihaz parmak izi (fingerprinting) kullanılmaz; donanım kimliği toplanmaz. Misafir yalnızca L0 ve L1 eylemler yapar. Düşük model bütçesi, hız sınırı ve süre sınırı (TTL) vardır.
2. **Aydınlatma ve rıza.** Misafir oturumda bile kişisel veri işlenmeye başlamadan önce aydınlatma metni gösterilir. Özel nitelikli veri (sağlık vb.) için açık rıza, ilgili adımdan önce alınır; misafir olmak rıza gereksinimini kaldırmaz.
3. **Seviye 1, doğrulanmış.** Telefon numarası SMS tek kullanımlık kod (OTP) ile doğrulanır. L2/L3 eylemler (üçüncü kişiye mesaj, randevu/rezervasyon onayı, kredi yükleme ve harcama, sağlayıcı ilanı) yalnızca bu seviyede yapılır. Kayıt, işlemin **son onay anında** istenir; kullanıcı değeri görmeden kayıt duvarıyla karşılaşmaz.
4. **Tekilleştirme.** Telefon numarası E.164 biçimine normalize edilir ve tekildir (arama için HMAC özeti, saklama için şifreli). Telefon kimliğin kendisi değil tanımlayıcıdır: numara geri dönüşümü (SIM devri) riskine karşı kritik işlemlerde yeniden doğrulama ve hesap kurtarma yolu bulunur.
5. **Birleştirme.** Doğrulama sonrası misafir verisi hesaba bağlanır. Numara zaten bir hesaba aitse birleştirme yalnızca kullanıcı onayıyla ve OTP ile yapılır. Birleştirme rol izolasyonunu bozmaz: roller, hafıza kapsamları ve izinler olduğu gibi taşınır; çakışmalar kullanıcıya sorulur.
6. **Kötüye kullanım.** OTP gönderimi hız sınırlı ve ülke kodu kısıtlıdır (başlangıçta yalnızca +90); SMS maliyetini sömürmeye yönelik (SMS pumping) kalıplar izlenir. Misafir oturumlar bot korumasından geçer ve model bütçesi sıkı sınırlıdır.
7. **Seviye 2, güçlendirilmiş doğrulama** (örn. e-Devlet, vergi/ticaret belgesi) sağlayıcı rozetleri ve yüksek limitler için ayrı karar olarak tanımlanır; ilk sürümde zorunlu değildir.

## 16. Model bağımsızlığı ve birim ekonomisi

1. **Katman merdiveni.** Her kullanıcı isteği en ucuz yeterli katmandan geçer: (0) kural, önbellek ve öğrenilmiş reçete, (1) gömme (embedding) tabanlı sınıflandırma, (2) küçük model, (3) büyük model. Üst katmana yalnızca alt katman güven eşiğini geçemezse çıkılır. Her katmanın payı ölçülür.
2. **Reçete (öğrenilmiş plan).** Başarıyla tamamlanan bir niyetin planı (sorulan eksik bilgiler, form şeması, araç sırası) kullanıcıya özgü veriden arındırılıp `proposed` reçete olarak kaydedilir; kanıt eşiğini geçince `active` olur ve benzer niyetlerde model çağrısı olmadan çalışır. Reçeteler sürümlüdür, geri alınabilir ve kullanıcı verisi taşımaz.
3. **Eğitim verisi (v1.5).** Silinen ya da saklama süresi dolan sohbetin, silmeden hemen önce **geri döndürülemez biçimde anonimleştirilmiş** bir örneği öğrenme veri setine ayrılır; ayrı açık rıza istenmez, aydınlatma metninde açıkça yazılır ve kullanıcı Panelim'den kapatabilir (varsayılan açık). Örnekte kullanıcı, iş, olay ve token kimliği yoktur; ad, telefon, e-posta, adres, kimlik/kart/IBAN numarası, plaka, kesin tarih, uzun sayılar ve bilinen kişi/esnaf adları metinden çıkarılır; zaman yalnız ay, konum yalnız il olarak tutulur; örnek kimliği zaman taşımaz ve örnekler toplu, karışık sırayla veri setine geçer (silme kaydıyla eşleştirilemez). Özel nitelikli veri içeren işler, rızalı işler ve işletme sayfası işleri veri setine hiç girmez. Veri seti uygulama rollerine kapalıdır. Eğitim ve değerlendirme kümeleri ayrı tutulur.
   **Avukat notu (lansmandan önce görüş alınacak):** KVKK md.7 ve "Silme, Yok Etme veya Anonim Hale Getirme" Yönetmeliği anonimleştirmeyi bir imha yöntemi sayar; gerçekten anonim veri kişisel veri değildir. Risk şudur: serbest metin (sohbet cümleleri) otomatik süzgeçten geçse de ayırt edici bir ayrıntı (nadir bir olay, yer tarifi, kurum adı) kalabilir; böyle bir örnek "anonim" sayılmazsa rızasız işleme ve silme talebine rağmen saklama ihlali doğar. Hafifletmeler: süzgeç, kapatma anahtarı, özel nitelikli verinin dışlanması, veri setine erişimin yalnız yöneticide olması. Avukattan istenecek görüş: (a) bu anonimleştirmenin Yönetmelik ve Kurul'un anonimleştirme rehberi karşısında yeterliliği, (b) ilgili kişinin silme talebinde anonimleştirmenin silme yerine geçip geçemeyeceği ve gerekçenin nasıl bildirileceği, (c) aydınlatma metninin ifadesi. Görüş olumsuzsa geri dönüş yolu: serbest metin yalnız açık rızayla, yapısal sinyal (tür, seçilen seçenekler, sonuç) herkesten.
4. **Kişisel hafıza ağırlıklara yazılmaz.** Kullanıcıya özgü bilgi her zaman erişim (retrieval) katmanında, rol kapsamlı kalır; model eğitimi yalnızca genel beceri (niyet çıkarımı, form üretimi, Türkçe anlama) içindir.
5. **Eğitilmiş modelin canlıya alınışı.** Küçültülmüş (damıtılmış) bir model yalnızca değerlendirme kümesinde büyük modelin önceden belirlenen kalite oranına ulaştığında ve gölge modda (büyük modelle yan yana çalışıp karşılaştırılarak) yeterli süre doğrulandığında devreye girer. Her zaman geri dönülebilir; kritik niyetler (para, sağlık, hukuk) için büyük model katmanı korunur.
6. **Birim ekonomisi.** Kullanıcı başına aylık model maliyeti ve niyet başına maliyet sürekli ölçülür. Hedef eşik aşılırsa kota, plan sınırı veya üst katman kısıtı otomatik devreye girer. Maliyet, gelir (abonelik, kredi) ile birlikte izlenir.
7. **Sağlayıcı bağımsızlığı.** Tüm model çağrıları tek soyutlama arkasındadır; istemler, şemalar ve değerlendirme kümeleri sürümlüdür; sağlayıcı değişimi kod değişikliği değil yapılandırma değişikliğidir.

## 17. Fiyat, değer bilgisi ve deneyimsiz kullanıcı

1. **Fiyat bilgisi yalnızca kaynaklıdır.** İzinli kaynaklar: (a) platformdaki gerçek teklifler ve işlemler, (b) kullanım şartı izin veren dış kaynaklar, (c) kullanıcının kendi beyanı. **Modelin kendi tahmini fiyat olarak sunulmaz.**
2. **Gösterim kuralı.** Değer her zaman aralık olarak, örnek sayısı, tarih, kaynak türü ve güven düzeyiyle gösterilir. Yeterli örnek yoksa "yeterli veri yok" denir ve teklif toplama önerilir. Bayat veri (eşik süreyi aşan) uyarıyla gösterilir veya gösterilmez.
3. **Fiyat keşfi teklifle yapılır.** Piyasa değeri bilinmiyorsa sistem tahmin üretmek yerine, sağlayıcılardan teklif toplayarak (magic link) gerçek piyasa verisi üretir. Toplanan teklifler (anonimleştirilmiş, rol ve niyet kapsamı gözetilerek) fiyat verisi olarak biriktirilir.
4. **Ücretli görünürlük ve çıkar çatışması (v1.8).** Ücretli görünürlük bir gelir kalemidir ve şu yüzeylerde satılır: (a) arama, rehber ve kategori listelerinde sponsorlu yerler, (b) eşleşme önerilerine ("kimlere soralım") eklenen sponsorlu öneri, (c) platform dışı reklam (17.8). Her ücretli yer "Sponsorlu" etiketi taşır ve organik sonucu yerinden çıkarmaz, yanına eklenir. Ücret mümkün olduğunca sonuca bağlanır (teklif, randevu, doğrulanmış iletişim). Ücretli görünürlük şunları etkileyemez: teklif karşılaştırmasındaki çekirdek önerisi, değer ve fiyat aralığı gösterimi, puan ve yorumlar. Vekil (AI) sponsorlu seçeneği kendi tavsiyesi olarak sunmaz; yalnız etiketli seçenek olarak gösterir. Ücretli olanlar dahil sıralama ölçütleri kullanıcıya açıklanır. Gerekçe: görünürlük sektörün ana gelir kaynağıdır; güveni taşıyan karşılaştırma, değer ve yorum yüzeyleri ise paradan ayrı kalmalıdır.
5. **Deneyim uyarlaması.** Kullanıcı uzun süredir yapmadığı veya ilk kez yaptığı bir işlemdeyse (beyan veya hafızadan, `proposed` bir sinyal olarak) sistem rehberlik düzeyini artırır: kısa kontrol listeleri, adım adım ilerleme, yaygın hatalar ve dolandırıcılık uyarıları. Bu içerik **hukuki, vergisel veya mali tavsiye değildir**; kesin hüküm içermez ve ilgili resmî kaynağa yönlendirir.
6. **Yüksek değerli işlemlerde güvenlik kartı.** Alım-satım, kiralama ve benzeri işlemlerde ödeme ve teslim öncesi doğrulama adımları gösterilir. Platform bu işlemlerde parayı tutmaz (Bölüm 7); ödeme bilgisi yönlendirmeleri ve platform dışı bağlantılar uyarıyla ele alınır.
7. **Yanlış değer riski ölçülür.** Gösterilen değer ile gerçekleşen teklif/işlem arasındaki sapma kaydedilir; sapma eşiği aşan kaynak veya kategori için değer gösterimi kapatılır (`proposed → active` mantığıyla geri alınabilir).
8. **Sonuç başına tanıtım (v1.8).** Öne çıkarmanın platform dışı biçimidir: platform, aktörün (kişi, işletme, kurum) isteği ve önceden yüklediği krediyle onun yayındaki randevu veya ilan bağlantısına dış kanallarda (örn. Instagram, Google, YouTube) reklam verir. Ücret gösterim ya da tıklama için değil, yalnız reklamdan gelen yeni kişiyle sonuç iki taraflı doğrulanınca alınır: kredi `hold` ile ayrılır, sonuç doğrulanınca `spend`, iptal ya da gelmeme doğrulanınca `release` olur (7.6, 7.10). Aktörün kendi bağlantısından gelen ve daha önce sonuç yaşamış kişi için ücret alınmaz. Reklam "reklam" etiketi taşır, reklam veren olarak aktör görünür. Teklif karşılaştırması, değer gösterimi ve arama sıralaması bundan etkilenmez (17.4). Ücret tutarı veridir (7.9).
9. **Kaynak ve yeni müşteri (v1.10).** (a) Reklam ya da kampanya bağlantısıyla gelen kişiye bir kez, eşit ağırlıklı "Kabul et / Reddet" ile sorulur. İzin verirse hangi bağlantıdan geldiği imzalı bir çerezle 30 gün tutulur; izin yoksa hiçbir çerez yazılmaz, yalnız kişiye bağlanmayan günlük iniş sayacı artar. Reklam tıklama kimliğinin değeri saklanmaz, yalnız türü. (b) Kaynak sınıfı çekirdekte, kayıt anında yeniden hesaplanır; istemciden gelen sınıfa güvenilmez: platform reklamı (kampanyanın sponsoru hizmeti veren aktör, kampanya sponsorca kabul edilmiş, tıklama kampanya tarihleri ve gün penceresi içinde), platform kampanyası, aktörün kendi bağlantısı, dış bağlantı, platform içi, bilinmiyor. (c) Yeni müşteri: aynı aktörle daha önce doğrulanmış sonucu, tamamlanmış randevu ya da siparişi, telefonuyla eşleşen iş emri, müşteri notu olmayan ve aktörün ekibinde olmayan kişi. Aktör "eski müşterim" derse yeni sayılmaz. (d) Kaynak ve yeni müşteri bilgisini yalnız hizmeti veren görür; müşteriye gösterilmez. (e) Sonuç başına tanıtım ücreti (17.8) yalnız şu hâlde harcanır: kaynak platform reklamı, kişi yeni müşteri, sonuç 7.10'a göre kesinleşmiş, aktör "eski müşterim" dememiş ve aynı kişi için daha önce ücret alınmamış; diğer her hâlde blokaj çözülür. Tutarı çekirdek, fiyat kuralından ve işin kaydından (tür, seçilen usta/uzman ya da kaynak, kalemler, değer) hesaplar (7.9). (f) Ölçüm hunisi iniş, misafir, kayıt, istek, onaylanan, gerçekleşen ve yeni müşteriyle gerçekleşen adımlarını kampanya harcamasıyla birlikte gösterir; kişisel veri içermez.
