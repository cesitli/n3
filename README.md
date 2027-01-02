# N3 (cesitliilanlar.com)

Sohbet-öncelikli, dinamik, LLM destekli platform. PostgreSQL 18 + pgvector, Python + FastAPI.

- `docs/N3-Anayasa.md`         : tek kural
- `docs/N3-Kanun.md`           : kanunun aradığı şartlar, kişiyi koruyan önlemler, avukat ve mali müşavir soruları
- `docs/N3-Sozlesmeler-v1.md`  : kodun bugünkü kart ve araç düzeni (kural değildir)
- `db/migrations/001_core.sql` : çekirdek şema (süper kullanıcıyla çalıştırın)
- `db/tests/002_smoke_test.sql`: duman testi (ROLLBACK, veri bırakmaz)
- `db/migrations/003_a2a.sql`  : A2A pazaryeri temeli, TASLAK (ajan kartı, yetki belgesi, ajanlar arası mesaj, sipariş, kredi defteri, konumlu arama). PostGIS ister.
- `db/tests/003_a2a_test.sql`  : 003 testi (ROLLBACK, veri bırakmaz)
- `db/migrations/004_places.sql`: yerel işletme rehberi (Overture açık verisi). 003'ü ister.
- `db/migrations/005_bookings.sql`: işletme randevu sayfası ve randevu istekleri (çifte randevuyu çekirdek engeller). 003'ü ister.
- `db/migrations/006_catalog.sql`: platform kataloğu (yol metinleri, kategori adları); tohum `db/seed/catalog.json`.
- `db/migrations/009_types.sql`: kullanımla büyüyen tür kataloğu (ürün/hizmet/işletme türleri, üst kategoriler); model yeni türü o anda kurar.
- `db/migrations/010_type_options.sql`: türlerin seçenekleri kullanımla büyür (marka → model gibi bağlı seçenekler dahil).
- `db/migrations/011_booking_resources.sql`: ekip ve kaynaklar; randevuda kişi/kaynak seçimi, kaynak başına çakışma denetimi.
- `db/migrations/012_orders.sql`: stok ve sipariş isteği; onayda stoktan düşer, bekleyen istek 24 saat adet tutar.
- `db/migrations/013_reviews.sql`: doğrulanmış yorumlar; yalnız tamamlanmış randevu/sipariş sonrası, iş başına bir kez.
- `db/migrations/014_rentals.sql`: kiralama; gün aralıklı rezervasyon (karavan, gelinlik, bungalov...), adet kadar.
- `db/migrations/018_crm.sql`: müşteri defteri; ayrı kişi kaydı yok, randevu/kiralama/siparişlerdeki iletişimden müşteri başına toplanır. İşletme yalnız not, etiket ve takip tarihi ekler (`core.customer_notes`); defterden çıkarma (KVKK).
- `db/migrations/017_admin.sql`: platform yönetimi; yöneticiler (ilki yalnız veritabanından eklenir, sonrakiler 069 ekranından), şikayet kuyruğu, kaldırma ve itiraz, dört göz onayı (toplu kaldırma), değiştirilemez denetim izi, maliyet ve katalog özetleri. Test: `db/tests/017_admin_test.sql`.
- `db/migrations/016_members.sql`: işletme alanı; üyelik ve izinler (yönetici, çalışan, muhasebeci). Davet tek kullanımlık bağlantı (SHA-256), üye işletme verisine yalnız `core.member_*` fonksiyonlarıyla, izin ve süre içinde erişir; randevu kararı sahip ve üye için tek kural (`core.decide_booking_as`). Test: `db/tests/016_members_test.sql`.
- `db/migrations/015_items.sql`: ürün kaydı (sektörden bağımsız referans kalem; kimlik alanlarını tür söyler: barkod, marka+model...) ve satıcı teklifleri; `core.offer_compare` birim başına aralık, örnek sayısı ve tarihle karşılaştırır (§17.2). Test: `db/tests/015_items_test.sql`.
- `db/migrations/022_cashbook.sql`: gelir-gider defteri; işletmenin kendi kaydı (para hareketi değil, platform para tutmaz). Yalnız eklenir, düzeltme ters kayıtla; tutar kuruş. Elle kayıt ya da "Deftere yaz": teslim edilen sipariş, saati geçmiş onaylı randevu/kiralama, birim maliyetli mal gelişi; tutarı çekirdek işin kendisinden okur. Kategoriler kullanımla büyür. Üye izinleri `cashbook.read` / `cashbook.write` (muhasebeci yalnız görür); aylık CSV dökümü. Test: `db/tests/022_cashbook_test.sql`.
- `db/migrations/023_cash_outcomes.sql`: defter kaynakları veriye taşındı. Her işlem türü (sipariş, randevu, mal gelişi, iş emri ...) kendi sonucunu `core.cash_outcomes`'a yazar (`core.cash_outcome_put` / `_void`); "Deftere yaz" yalnız bu tabloyu okur. Yeni işlem türü için defter kodu değişmez. Test: `db/tests/023_cash_outcomes_test.sql`.
- `db/migrations/024_work_orders.sql`: iş emri; sektörden bağımsız iş kaydı (ne, kimin için, ekipten kim, kalemler × işletmenin fiyatı, teslim günü, durum). Müşteri durum bağlantısından gördüğü tutarı onaylar (kalemler değişirse onay düşer); teslim edilen iş deftere aday olur. İzinler `workorder.read` / `workorder.write`; kişiye bağlı çalışan yalnız kendi işlerini görür. Değişmez geçmiş. Test: `db/tests/024_work_orders_test.sql`.
- `db/migrations/025_packages.sql`: abonelik ve paket; sektörden bağımsız kullanım hakkı (ad + kaç kullanım + kaç gün + işletmenin fiyatı). Satılan paket tanımın kopyasıdır; kalan hak yalnız eklenen kullanım defterinden türer (yanlış kullanım ters kayıtla geri alınır). Süreli paket bir kez yenilenir (abonelik). Satış/yenileme tutarı deftere aday olur (kaynak `package`), iptal adayı düşürür. Müşteri durum bağlantısından (`/pk/…`) kalan hakkını ve bitiş gününü görür. İzinler `package.read` / `package.write`. Test: `db/tests/025_packages_test.sql`.
- `db/migrations/026_signals.sql`: ön süzgeç (katman 0). Modelden önce Türkçe kelime ipuçları: aciliyet, zaman, bütçe yönü, konum biçimi. Kelimeler veridedir (`core.nodes`, kind `signal`; tohum `db/seed/signals.json`), koda sabit değildir. Tohum `proposed` yüklenir ve uygulama görmez; katalog yöneticisi /yonetim'de tek tek açar (denetim izine yazılır). Açık sinyal karar vermez: modele `on_sinyaller` ipucu olarak gider ve talebin kaydına (`constraints.signals`) ölçüm için yazılır. Test: `db/tests/026_signals_test.sql`.
- `db/migrations/027_esnaf_meslek.sql`: esnaf ve sanatkâr meslek kolları, rol sözlüğü olarak (Ticaret Bakanlığı Sektör-Meslek-NACE listesi, 2026.03: 11 sektör, 184 meslek kolu, 1534 NACE Rev. 2.1 kodu). Veridedir: sahipsiz `sector` ve `occupation` düğümleri, bağ `parents` ile, NACE kodları `nace` içinde referans olarak; tohum `db/seed/esnaf_meslek.json`. Liste yenilenince `python db/seed/esnaf_meslek_build.py <xlsx> --version <sürüm>` ve migration yeniden çalıştırılır (değişen güncellenir, düşen arşivlenir). `core.occupations_for_nace('47.79')` NACE kodundan meslek koluna. 003'ten sonra. Test: `db/tests/027_esnaf_meslek_test.sql`.
- `db/migrations/030_outcomes.sql`: sonuç kaydı (çekirdek denklemin "= Sonuç" kısmı). Her iş bir sonuçla kapanır: sonuç türleri veridedir (sahipsiz `outcome` düğümleri: teklifi seçtim, platformdan biriyle anlaştım, platform dışında hallettim, uygun kimse çıkmadı, vazgeçtim; yeni tür kod değişikliği istemez). İşi kapatan tek yol `core.close_intent`: `intents.result` + `state` yazar, açık teklif bağlantılarını iptal eder, `intent_closed` olayı bırakır. Teklif seçiminde esnaf ve tutar teklif kaydından okunur (istemciden değil); doğrulanmamış teklif uyarı onayı olmadan seçilemez (§14.4). `matched` yalnız talep sahibinin beyanıdır, ücret doğurmaz (§7.10). Arayüz: teklifler bloğunda "Birini seç", Bağlam'da "Bu işi sonuçlandır" (`GET /v1/jobs/{id}/outcome`). "Bu işi kapat" artık "Vazgeçtim" sonucudur. Test: `db/tests/030_outcomes_test.sql`, `tests/test_outcomes_db.py`.
- `db/migrations/031_actions.sql`: işlem sözlüğü (action_schema v1, çekirdek denklemin "n İşlem" kısmı). Hangi işlemler olduğu artık kodda değil veride: sahipsiz `action` düğümleri (`db/seed/actions.json`): yan (arayan/sunan), giriş (sohbet/sayfa), akış (`quote`, `listing`, `page_setup`), il+ilçe zorunluluğu, tür bağlama, karşı tarafın adı, modele giden tanım, üç ilkelle adımlar (tutma, ilerletme ve onay, deftere yazma), izinli sonuçlar, 029 gereksinim setleri, risk. Kod (`app/actions.py`) talep yollarını, yerel işleri, ilan akışını, plan cümlesini ve model istemindeki niyet listesini buradan okur; sözlük tohumdan farklıysa istem sürümüne iz eklenir (`converse/v14+<iz>`). Açılış: sağlık ve kapalı alanlar yalnız katalog yöneticisiyle (`/yonetim` → İşlemler), diğer model önerileri (`core.action_propose`), para ve hukuk dahil, 5 farklı kullanıcıda kendiliğinden (108). Sonuç bekçisi: iş, işleminin izin vermediği sonuçla kapatılamaz (Vazgeçtim her işte geçerli). Test: `db/tests/031_actions_test.sql`, `tests/test_actions.py`.
- `db/migrations/034_chat_erase.sql`: sohbet silme ve anonim öğrenme veri seti (KVKK). İşin kaydını silen yol `core.erase_chat`tir (olay günlüğünün tek kontrollü silme yolu, yalnız çağıranın kendi verisi); içeriksiz iskelet, sonuç türü, rıza/şart kanıtları ve işlem kayıtları kalır. Silmeden hemen önce kimlik, ad, iletişim, adres, kesin tarih çıkarılmış anonim örnek `core.learning_inbox`'a eklenir (`app/privacy/anonymize.py`); gece görevi örnekleri toplu ve karışık sırayla `core.learning_samples`'a taşır (uygulama rolleri ikisini de okuyamaz). Özel nitelikli, rızalı ve işletme sayfası işleri veri setine girmez; kullanıcı Panelim'den kapatabilir. Saklama süreleri gece görevidir (aşağıda). Test: `tests/test_privacy.py`, `tests/test_privacy_db.py`.
- `db/migrations/038_rooms.sql`: iş sohbeti (Sözleşmeler 3l). Teklif istenen her kişiyle işe bağlı bir oda: yazı mesajları, teklif kartı, eşleşme adımları (035), karşılıklı numara paylaşımı, şikâyet (017 kuyruğuna `message`, kanıt yalnız karşı tarafın mesajları) ve engelleme aynı akışta. Yeni tablo yok: mesajlar `events`, oda bağlantısı `auth_tokens`. Karşı taraf hesapsız, aynı `/q/<token>` adresinden girer (teklif tek kullanımlık kalır, sohbet açık kalır); talep eden "Haber ver" ile yeni oda bağlantısını kendi WhatsApp'ından iletir. Kural katmanı (`app/rooms`): numara, IBAN, bağlantı, kapora uyarısı; mesaj engellenmez. Silme 034 ile aynı. Test: `tests/test_rooms.py`, `tests/test_rooms_db.py`.
- `db/migrations/037_role_occupation.sql`: rol ↔ meslek kolu (çekirdek denklemin "n Rol" kısmı). Kullanıcının rolü (`role` düğümü) resmî meslek koluna `attributes.occupation` ile bağlanır. Kural önerir, kullanıcı seçer: `core.occupation_suggest(metin)` rol adından aday meslek kollarını sözlük ve harf benzerliğiyle sıralar (model çağrısı yok); bağı kullanıcı Panelim › Rollerim içinde kurar (`core.role_set_occupation`; öneriler ya da sektör → meslek kolu listesi). Kişisel ve hassas rollere bağlanmaz. Bağ 029 gereksinim setlerinin `occupation`/`sector` koşullarını besler (`roles.role_context`). 027'den sonra.
- `db/migrations/039_orgs.sql`: aktör türü ve tüzel kişilik, 1. aşama (çekirdek denklemin "Aktör" kısmı). Aktör türleri (kişi, işletme, yarı kurum, kurum, AI ve alt türleri) ile kurum üyelik rolleri (sahip, ortak, yönetici, çalışan, muhasebeci, üye) veridedir: sahipsiz `actor_type` ve `org_role` düğümleri, tohum `db/seed/actors.json`. Tüzel kişi bir `org` düğümüdür ve kendi verisinin sahibidir (owner_id = org). Kişi `core.org_members` ile bağlanır (davet bağlantısı `/kurum-davet/<token>`, kabul, çıkarma, ayrılma; son sahip ayrılamaz). "Hesap değiştir": rolü act_as olan üye (sahip, ortak, yönetici) Panelim › Kurumlarım'dan "Adına çalış" der; seçim `n3_as` çerezinde durur, yetki her istekte `core.org_can_act` ile yeniden denetlenir; istek kurumun kapsamında çalışır ve işi yapan kişi `app.actor_id` ile olaylara düşer (`actor_node_id`). Oturum, telefon, giriş ve güvenlik, Bilgilerim gibi uçlar her zaman kişinindir (`routes.PERSON_ONLY`). Onay isteyen türler (belediye, kamu kurumu) onaylanana kadar beklemede kalır. Bugünkü işletmeler (kişinin sayfası) olduğu gibi çalışır; taşıma, şube ve bayi sonraki aşamalardır. 038'den sonra.
- `db/migrations/040_org_adopt.sql`: aktör türü ve tüzel kişilik, 2. aşama: işletmeyi kuruma taşıma. Kurumun sahibi, Panelim › Kurumlarım › "İşletmemi buraya taşı" ile sayfası olan bir rolünü (rol, işleri, sayfaları, hafızası ve sayfaya bağlı randevu, sipariş, yorum, ekip, izin, stok, gelir-gider, iş emri, paket kayıtları) kuruma bir kez taşır (`core.org_adopt`; önce ön izleme). Kimlikler değişmez, yalnız sahip değişir: sayfa adresi, müşteri randevuları, bağlantılar ve 016 ekip izinleri aynen çalışır. Kişisel roldeki sayfada yalnız sayfa ve bağlı kayıtlar geçer. Para kaydı olan işler şimdilik taşınmaz; geri dönüş yok. Eklenebilir tablolarda yalnız bu taşıma sahip alanını değiştirebilir (`n3.owner_move`). 039'dan sonra.
- `db/migrations/041_reply_pool.sql`: sohbet yanıtlarının anonim tablosu. Yanıt kimseye hazır verilmez; 125'ten beri yalnız kişinin sohbeti sürdürdüğü yanıtlar sayılır ve modele örnek olur (`app/agent/replylearn.py`). Model yanıt veremezse selam kişinin kendi kayıtlarından kurulur.
- `db/migrations/042_org_badges.sql`: aktör türü ve tüzel kişilik, 3. aşama: kurum doğrulama rozetleri ve kurum onayı. Hangi kanıtın hangi kurum türüne açık olduğu `db/seed/org_badges.json` sözlüğündedir (vergi no, MERSİS, esnaf sicili, KOOPBİS, dernek/vakıf kütüğü, DETSİS, resmî alan adı, web sitesi). Sicil numarasını güven yöneticisi resmî kayda bakarak gerekçeyle onaylar ya da reddeder (`/yonetim` › Kurum doğrulamaları); alan adında kurum sitesine `/.well-known/cesitliilanlar-dogrulama.txt` dosyasını koyar, sistem görür (`app/orgs/domain.py`). Belediye ve kamu kurumu ancak "kurumu açar" işaretli bir rozet onaylanınca açılır. Bir değer bir rozette tek kurumda etkin olur; yönetici kendi kurumunda karar veremez. Rozetler işletme sayfasında "Doğrulanmış işletme / kurum" olarak görünür; sicil numarası gösterilmez. 041'den sonra.
- `db/migrations/043_org_branches.sql`: aktör türü ve tüzel kişilik, 4. aşama: şube. Şube kurumun içinde adlı bir yerdir (`branch` düğümü, kuruma `branch_of` bağı); kurumun işletme sayfaları şubelere `in_branch` bağıyla bağlanır (bağ sayfa özniteliğinde değil, yeniden yayında kaybolmaz). Sayfa zaten kendi randevusunu, siparişini, stoğunu, defterini ve ekibini (016) taşıdığı için şubenin ekibi ve stoğu şube sayfasınınkidir; şube çalışanı yalnız o sayfanın ekibine katılır. Kurum adına çalışırken Panelim'de "Şubeler": şube aç, düzenle, kapat (sayfalar şubesiz kalır, kayıt silinmez), sayfayı şubeye bağla. İşletme sayfasında şube adı ve "Diğer şubeleri" görünür. 042'den sonra.
- `db/migrations/044_org_dealers.sql`: aktör türü ve tüzel kişilik, 5. aşama: bayi. Marka (kurum adına) bayi davet bağlantısı açar (`/bayi-davet/<token>`, tek kullanımlık, 14 gün); bayi kurumunun yönetme yetkili üyesi kendi kurumlarından biriyle kabul eder. Bağ kurumlar arasıdır (`core.org_links`, iki taraf da kendi satırını görür); iki taraf da istediği an bitirir. Bayinin müşterileri, siparişleri ve defteri bayide kalır; marka son 30 günün sipariş özetini yalnız bayi izin verirse görür. Marka bir sayfasını bayi kataloğu seçer, bayi ürünleri "markanın önerdiği fiyat" olarak görür. Bayinin sayfasında "Yetkili bayisi", markanın sayfasında "Bayileri" görünür. 043'ten sonra.
- `db/migrations/045_item_fields.sql`: kalem alanları. İşletme sayfasındaki her ürün/hizmetin kendi türü olur (konut, gömlek, otomobil, cep telefonu, kol saati, ders, konaklama...) ve o türün alanları sorulur: oda sayısı ve metrekare, beden ve renk, yıl ve kilometre. Alanlar kodda değil türün kaydındadır (`fields`, üst türden miras; `item_words` kalem adından türü bulur). Bilinmeyen kalem türünü model alanlarıyla önerir, çekirdek denetler (`core.type_fields_check`); işletme kendi alanını da ekler. Cevaplar kalemde etiketiyle durur (`specs`); seçimli değerler türün seçenekleri olarak kullanımla büyür (010). 044'ten sonra.
- `db/migrations/046_org_agent.sql`: aktör türü ve tüzel kişilik, 6. aşama: kurumun AI vekili (çekirdek denklemin "Aktör: AI" kısmı). Vekil kurumun kendi aktörüdür: türü `ai` olan bir `agent` düğümü (owner_id = kurum); yaptığı iş olaylara kendi kimliğiyle düşer (`actor_kind` = `agent`), üyenin dokunuşu kişinin kimliğiyle. Ne yapabileceğini yetki belgesi (`mandate`, 003; değişmez, her değişiklik yeni sürüm) sınırlar; işler ve hassas konular (para, hukuk, sağlık) sözlüktedir (`db/seed/agent_skills.json`, sahipsiz `agent_skill` / `agent_risk` düğümleri). Kurum adına çalışırken Panelim'de "AI vekili": vekil mesaj bırakanları, onay bekleyen randevu/kiralama ve siparişleri toplar, kuralla onay/ret önerir, sayfadaki bilgiden (hizmetler, işletmenin yazdığı fiyat, saatler) WhatsApp cevap taslağı yazar; izin verilirse model daha doğal yazar ama çıktıdaki her sayı kaynakta geçmeli. Para/hukuk/sağlık geçen kayıtta içerik yazmaz. Vekil L0-L2 içinde kalır: onaylayan, reddeden ve kendi WhatsApp'ından gönderen üyedir (L3); gönderilen metin ve kim gönderdiği kayda geçer. İş başına tek taslak. 045'ten sonra.
- `db/migrations/047_agent_bargain.sql`: vekile pazarlık sınırı. Yönetme yetkili üye Yetki bölümünde sayfadaki her fiyatlı kalem için "en düşük fiyatım"ı yazar (yetki belgesinde `floors`; liste fiyatını aşamaz, yalnız kurumun kendi kalemi). Pazarlık ifadeleri sözlüktedir (`signals.bargain`: "son fiyat", "indirim", "kaça olur", "iner mi"…; sahipsiz `agent_signal` düğümleri); müşteri listenin altında bir fiyat söylerse de pazarlık sayılır. "Pazarlıkta karşı teklif yazar" işi açıksa vekil kuralla teklif yazar: müşterinin fiyatı sınırın üstündeyse kabul, değilse liste ile sınırın ortası (10 TL'ye yuvarlanır, sınırın altına inmez). Teklifi model yazmaz; çekirdek (`agent_draft_put`) sınırın altındaki, yetkisiz ya da modelle yazılmış teklifi reddeder. Sınır yoksa vekil fiyat söylemez, kaydı "Pazarlık" diye işaretleyip üyeye bırakır. Gönderen yine üyedir. 047 046'yı son hâliyle yeniden çalıştırır; ikisi de tekrar çalıştırılabilir. 046'dan sonra.
- `db/migrations/048_agent_page.sql`: kurumun vekili sayfada kendisi cevaplar (v1.7). Yönetme yetkili üye vekile "Sayfada soruları kendisi cevaplar" işini (`sayfada_cevap`, L2, varsayılan kapalı) verirse kurumun herkese açık işletme sayfasında "Sorunuz mu var?" kutusu çıkar: ziyaretçi konu seçer (fiyatlar, saatler, yer, randevu, sipariş; yalnız sayfada cevabı olanlar) ya da kısa soru yazar. Cevabı kural yazar, model çağrılmaz; yalnız sayfada yayımlı bilgi söylenir (işletmenin yazdığı fiyat, saatler, sayfadaki konum, randevu/sipariş yolu). Para, hukuk, sağlık ya da pazarlıkta vekil konuşmaz, mesaj bırakmaya yönlendirir; söz vermez, onaylamaz. Soru saklanmaz; her cevap konu ve sonuçla vekilin kimliğiyle kayda geçer (`agent_page_answer`), kurum başına günlük 2000 cevap sınırı vardır. Panelim'de son 7 günün özeti. Konu kelimeleri sözlükte (`signals`: price, hours, where, booking, order). Uç: `POST /v1/listings/{id}/ask` (oturum gerekmez, IP başına hız sınırı). 046'yı yeniden çalıştırır; 047'den sonra, tekrar çalıştırılabilir.
- `db/migrations/049_seeds.sql`: veri tohumları (yol haritası 6. adım): dış kaynaklardan sözlük doldurmanın tek yolu. Her kaynak bir paket dosyasıdır (`db/seed/sources/<kaynak>.json`): kaynak kaydı (yayıncı, sürüm, kullanım şartı, ne için, ne kadar, resmî mi) ve kayıtlar. Kaynak sahipsiz bir `data_source` düğümü olur; kayıtlar yalnız izinli sözlük türlerine yazılır: aktör alt türü (`actor_type`; tohum ana aktör türü açamaz, üstün onay şartı alt türe geçer) ve türün seçenek değeri (`option`; tür · alan · değer, bağlıysa üst değer: otomobil · model "Egea" ← marka "Fiat"). Resmî liste açık yüklenir; diğerleri önerilen bekler, katalog yöneticisi `/yonetim` › Veri tohumları'ndan kaynağın önerilenlerini açar ya da kaynağı kapatır (denetim izi; kapatılan kaynak yeniden yüklenmez). Yenilemede değişen güncellenir, düşen arşivlenir, geri gelen açılır; bir anahtar başka kaynağın kaydına dokunamaz. Tohum değerleri kartın seçeneklerine (010 `core.type_options`) ve işletme sayfası kalem formuna katılır; sayaç yalnız gerçek seçimdir, eşitlikte kaynak sırası. Fiyat hiçbir kaynaktan alınmaz (17.1). İlk paketler: kooperatif türleri (Ticaret Bakanlığı, resmî, 35 tür; "Kurum kur"da kooperatifin türü seçilir), otomobil marka/model (TSB kasko listesi, yalnız adlar; önerilen), cep telefonu markaları (Wikidata, CC0; önerilen). İkinci bölümde iki sözlük türü daha: resmî belge (`qualification`; MYK ulusal yeterlilikleri, resmî, 701 yeterlilik, belge zorunluluğu dayanağı ve tehlikeli iş işaretiyle) kamu birimi (`public_body`; DETSİS numarası, ad, üst birim), resmî sınıflama düğümü (`classification`; TÜİK'in
bütün sınıflamaları, aşağıda) ve ürün sınıfı (`product_class`; GS1 GPC ağacının 1-4. düzeyi, 6.472 sınıf; Türkçe adlar model çevirisi olduğu için önerilen, yönetici açmadan görünmez; yönetim satırında önerilenlerden örnek gösterilir). Anahtar kuraldan gelir: `scheme_kod` (`core.seed_code_key`). Üreticiler `python -m app.seeds.tsb --latest`, `python -m app.seeds.wikidata`, `python -m app.seeds.myk`, `python -m app.seeds.gpc`; kaynağa özgü ayarlar `db/seed/rules/*.json` (GPC Türkçe adları `db/seed/rules/gpc_tr.tsv`). 048'den sonra; tekrar çalıştırılabilir. Test: `tests/test_seeds.py`, `tests/test_seeds_db.py`.
- `db/migrations/050_seed_use.sql`: tohumların kullanımı. (1) Rolde "Belgelerim (MYK)": `/panelim` rol satırında kullanıcı rolüne sahip olduğu resmî belgeleri seçer (en çok 10; beyandır, belge numarası istenmez); öneriyi model değil kural çıkarır (`core.qualification_suggest`, rol adı ve meslek kolundan), tam liste sektör sektör (`GET/POST /v1/roles/{key}/qualifications`). Hassas role belge bağlanmaz; olay yazılır. (2) Ürün sınıfı: model yeni ürün türü kurarken ürünü GS1 ağacında bir sınıfa bağlar; adayları kural çıkarır (`core.product_class_suggest`, yalnız açık sınıflar), model yalnız bu adaylardan seçer, çekirdek denetler (`core.type_set_product_class`; yalnız modelin kurduğu, henüz sınıfsız tür). Sınıf kapı değil adrestir; sözlük açılmadıysa tür sınıfsız kurulur. 049'dan sonra; tekrar çalıştırılabilir. Test: `tests/test_role_qualification_db.py`, `tests/test_seeds_db.py`.
- `db/migrations/051_schema_types.sql`: koddaki sektör listeleri sözlüğe (yol haritası 7. adım). İşletme sayfasının arama motoru tipi (schema.org: `HairSalon`, `Plumber` ...) artık `app/seo.py` içindeki tabloda değil, türün kaydında (`attributes.schema_org`); türde yoksa üst türünden, hiçbirinde yoksa `LocalBusiness`. `core.catalog_check` biçimi denetler; tohum değeri yalnız türde henüz yoksa eklenir. Veritabanı dışında iki sözlük dosyası (`app/lexicon.py` açılışta okur ve denetler, bozuksa uygulama açılmaz): `db/seed/local_cards.json` (özel nitelikli konu sözcükleri: sağlık, siyasi görev, dernek; model yokken önerilen rol adı; rızalı hassas işte modelsiz kurulan yerel kartlar) ve `db/seed/chat_hints.json` (model yokken yedek kartın ön seçimi için yalnız genel fiiller, işletme rolü ipucu; ana ekranın örnek cümleleri işlemlerin kaydındadır, 081). Sektör adları (boya, tesisat, nakliye ...) koddan çıktı: model yokken iş tahmini katalog türlerinin talep köklerini kullanır, yeni tür eklenince tahmin de onu tanır. 050'den sonra; tekrar çalıştırılabilir. Test: `tests/test_lexicon.py`.
- `db/migrations/052_learning_split.sql`: yerel model (Bilge) 1. aşama, yeni sunucu gerektirmez (yol haritası 8. adım). 034'ün anonim örnekleri bir kez ve kalıcı olarak eğitim ya da değerlendirme kümesine ayrılır (`learning_samples.split`, örnek kimliğinden hesaplanır, yaklaşık %10 değerlendirme). `/yonetim` › Öğrenme veri seti: katalog ve denetim yöneticisi yalnız sayıları görür (örnek, küme, iş yolu, ay; metin yok; `core.admin_learning`). Uygulama tarafı `app/learning`: elle yazılmış, sürümlü altın küme `evals/niyet_v1.jsonl` (147 sentetik mesaj: iş yolu, katalog türü, hassas konu, vazgeçme/duygu etiketleri; kişisel veri yok) ve katman ölçümü `python -m app.learning.evaluate` (kural katmanı veritabanısız; `--layer model --database-url … --owner <hesap>` büyük modeli aynı istemle ölçer, her çağrı `llm_calls`'a `eval` amacıyla yazılır, hassas mesaj ve veri seti örneği yurt dışındaki modele gönderilmez). Kapsama, karar verdiğinde doğruluk, tür doğruluğu, hassas yakalama ve yanlış alarm ölçülür; yerel katman (gömme sınıflayıcı, küçük model) aynı arayüzle eklenir ve büyük modelin raporuyla karşılaştırılır (16.5). Dışa aktarım `sudo -u postgres python -m app.learning.export --database-url … --out /var/lib/n3/learning/<ay>`: sınıflama ve sohbet çiftleri, eğitim/değerlendirme ayrı dosyalarda (0600, depo dışında); aynı metin iki kümeye, altın kümedeki metin eğitime yazılmaz; yalnız sonuçla kapanan ya da soruları cevaplanan işin yolu etiket sayılır. 051'den sonra; tekrar çalıştırılabilir. Test: `tests/test_learning.py`, `tests/test_learning_db.py`.
- `db/migrations/053_rate_limits.sql`: paylaşımlı hız sınırı. `N3_RATE_BACKEND=db` iken sayaç PostgreSQL'de tutulur (UNLOGGED tablo, kayan pencere, anahtar SHA-256 özeti; uygulama yalnız `core.rate_hit` çağırır); süreç içi sayaç ilk süzgeç olarak kalır. Birden çok uvicorn işçisi ya da sunucu çalıştırılacaksa zorunludur, yoksa OTP dahil bütün sınırlar işçi sayısı kadar gevşer. Platform geneli günlük SMS tavanı `N3_SMS_DAILY_MAX` (varsayılan 10000). 052'den sonra; tekrar çalıştırılabilir. Test: `tests/test_ratelimit_db.py`.
- `db/migrations/054_similarity_indexes.sql`: benzerlik aramalarına trigram indeksi. Rızayla görünürlük önerileri (`match.suggestions`) aday kayıtları kısmi GIN indeksinden alır (eskiden her etkin kayıt taranıyordu: 400 bin kayıtta 974 ms → 15 ms); `core.reply_pool_match` `%` işleciyle var olan indeksi kullanır (200 bin çiftte 357 ms → 8 ms). Kayıt tablosu büyükse indeksi önce `CREATE INDEX CONCURRENTLY` ile kurun (dosyadaki not). 053'ten sonra; tekrar çalıştırılabilir.
- `db/migrations/055_credit.sql`: hizmet kredisi defteri ve ödeme kaydı. 1 kredi = 1 TL (KDV dahil), kuruş tam sayı. Defter yalnız eklenir (`core.credit_ledger`: topup, hold, release, spend, refund, card_refund, expire, adjust); her yükleme bir parti, harcama son kullanımı en yakın partiden başlar (FIFO); blokaj tam bir kez kapanır (harca ya da çöz), süresi geçen blokaj harcanmaz. Ödeme kaydı `core.payments` (ödeme kuruluşu, sipariş no, tutar, fatura bilgisi, KDV ayrımı, fatura durumu). Kredi yalnız ödeme kuruluşunun imzalı bildirimiyle yazılır (`core.payment_settle`, yalnız `n3_payments`/`n3_worker`); aynı bildirim ikinci kez bir şey yazmaz, tutar tutmazsa kayıt incelemeye düşer. Fatura yüklemede kesilir (ön ödeme; KDV o anda doğar, KDV K. 10/b): ödeme işlenince `invoice_issue` işi açılır. Fiyatlar ve politika veridir (`db/seed/credit.json`; tutar yok): her kalemin kuralı sabit tutar, işin değerinin yüzdesi (alt/üst sınırlı) ya da işin türüne/kaynağına göre tutar olabilir; iki ayrı finans yöneticisi açar (`admin_price_propose` / `admin_price_decide`, `admin_credit_policy_*`). Harcama kullanıcı onayıyla `core.credit_charge` (gördüğü tutar güncel değilse N3K04); sonuca bağlı ücretlerde hesap bir kez **kalıcı onay** verir (`core.credit_mandate_set`: kural sürümü + aylık bütçe), blokajı çekirdek açar (`core.credit_hold`, `core.credit_settle`; uygulamaya verilmez). Kullanılmamış kredi iade penceresinde karta iade edilir (`core.card_refund_request` → `psp_refund` işi). Mutabakat `core.credit_audit()`; rapor `core.admin_credit_report()` (6493 eşiği için son 12 ay yükleme). 003'teki kullanılmamış taslak defter (boşsa) kaldırılır. Kredi yalnız doğrulanmış kişi ve etkin kurum hesabında yüklenir ve harcanır. Tekrar çalıştırılabilir. Test: `db/tests/055_credit_test.sql`, `tests/test_credit.py`, `tests/test_credit_db.py`.
- `db/migrations/058_payments_worker.sql`: ödeme işçisinin dar fonksiyonları (`n3_payments`): karta iade işini alma/kapama (`payments_claim_refunds`, `payments_job_finish`; çökmüş işçinin işi 15 dk sonra geri alınır), bildirimi gelmeyen ödemeler (`payments_unsettled`), sonuçlanmamış karta iadeler (`payments_refunds_stuck`). İşçi `app/credit/worker.py`; adaptörler `app/payments/paytr.py` (asıl), `app/payments/iyzico.py` (yedek). 055'ten sonra; tekrar çalıştırılabilir. Test: `tests/test_payments.py`, `tests/test_credit_worker_db.py`.
- `db/migrations/059_invoices.sql`: fatura kesme (BirFatura e-Arşiv / e-Fatura). Ödeme işçisi `invoice_issue` işlerini alır (`payments_claim_invoices`); faturanın kimliği (ETTN) gönderimden önce ödeme kaydına yazılır ve değişmez, yanıtsız kalan gönderimden sonra önce aynı ETTN entegratöre sorulur (çift fatura olmaz). Sonuç `payment_invoice_record` (fatura no, tür EARSIV/EFATURA); kesilemeyen fatura finans tarafından `payments_invoice_requeue` ile yeniden kuyruğa alınır. Kredim'de "Faturayı aç" (`/v1/credit/payments/<sipariş>/fatura`, entegratörün PDF bağlantısına yönlendirir). Adaptör `app/invoices/birfatura.py`. 058'den sonra; tekrar çalıştırılabilir. Test: `tests/test_invoices.py`, `tests/test_invoice_db.py`.
- `db/migrations/060_stock_transfers.sql`: çoklu depo ve yerler arası transfer. `core.stock_depots` (satış sayfası olmayan depo; alımın gideri `book_listing` sayfasının kasasına yazılır), `core.depot_stock` (depo kalemleri, en az stok, tedarikçi), `core.stock_transfers` (gönderildi → teslim alındı / geri alındı). Stok hareketi artık sayfaya ya da depoya bağlanır (`transfer_out`, `transfer_in`, `transfer_back`); sayfadan transfer siparişlerde ayrılmış stoğun altına inemez, hedef sayfada olmayan kalem gönderilmez. Fonksiyonlar `depot_move`, `stock_transfer_send`, `stock_transfer_close`; uçlar `/v1/stock/depots…`, `/v1/stock/transfers…`. 023 ve 012'den sonra; tekrar çalıştırılabilir. Test: `tests/test_stock_db.py`.
- `db/migrations/061_action_record.sql`: sözlükte olmayan işlem. Model, isteğe uyan işlem yoksa (`kind = new_action`) işlemi JSON kaydı olarak önerir: ad, sorular, akış (`quote` | `listing` | `plan` | yeni `record`), risk. Çekirdek kaydı 031 kuralıyla denetler, anahtarı addan türetir ve `core.action_need` ile önerir; öneren kullanıcının işi bu tanımla hemen yürür (`app/agent/actionbuild.py`). Herkese açılma 031'deki gibi: 5 kullanıcı (108'den beri para ve hukuk da böyle). `record` akışı: bilgiler toplanır, özet belge hazırlanır, iş `prepared` ("Hazırlandı") sonucuyla kapanır; yasal belge kesilmez. 030 ve 031'i yeniden çalıştırır. Test: `tests/test_actionbuild.py`, `tests/test_action_build_db.py`.
- `db/migrations/062_documents.sql`: belge akışının gerçek sonucu. Onaydan sonra numaralı (kişi + işlem + yıl: 2026/0001), kalıcı belge kesilir (`core.documents`, `app/documents`). Hangi cevabın tutar, adet, oran (eklenen / düşülen) ya da "oranlar dahil mi" olduğunu işlemin sorusu söyler (031 `steps[].measure`, model `tur` olarak yazar); hesabı çekirdek yapar (`core.doc_calc`). Kesilen belge değişmez, yalnız iptal edilir; sahibi okuma bağlantısı açar (`/b/{token}`, yenisi eskisini kapatır). Sayfalar: `/belgeler`, `/belgeler/{id}` (yazdır / PDF). Para ya da hukuk riskli işlemde "resmî belge yerine geçmez" notu yazılır; e-Arşiv / e-Fatura kesilmez. 031'i yeniden çalıştırır. Test: `tests/test_documents_db.py`.
- `db/migrations/063_promotions.sql`: kampanya (indirim). İşletme yayındaki sayfasının fiyatlarına süreli indirim koyar: yüzde (1-90) ya da tutar (TL, birim başına), tüm kalemler ya da seçilenler, en çok 92 gün; duraklatılır, erken bitirilir; başlamış kampanyanın indirimi değişmez. Aynı kaleme birden çok kampanya uyarsa en çok indirim veren uygulanır (toplanmaz). Uygulama veride: `core.shop_orders` ve `core.bookings` satırı yazılırken tetikleyici kalem fiyatını kampanya fiyatına indirir (`list_price_try` ve `promo` kalemde kalır); toplam, gelir-gider ve müşteri defteri indirimli fiyatla yürür. Sayfanın yüzünde eski ve yeni fiyat birlikte görünür. Uçlar `/v1/promos…`, ekran `/kampanyalar` (`app/promos`). Test: `tests/test_promos_db.py`.
- `db/migrations/064_document_parts.sql`: belgenin tarafları ve kalemleri. İşlem belgede hangi parçaların olacağını söyler (031 `doc_parts`: düzenleyen, alıcı, kalemler; model `belge_bolumleri` olarak yazar). Özet onaylanınca taslak açılır: düzenleyen (ad/unvan, vergi dairesi, vergi/kimlik no, adres, telefon; bir kez yazılır, sonraki belgelerde gelir: `core.doc_issuers`), alıcı, kalemler (ad, miktar, birim, birim fiyat, oran; işletmenin sayfasındaki fiyatlı kalemlerden de eklenir). Hesabı çekirdek yapar (`core.doc_calc_items`: kalem başına oran, aynı oranlar gruplanır, düşülen oran ara toplamdan). Uçlar `GET /v1/jobs/{id}/document-draft`, `POST /v1/jobs/{id}/document`. 031'i yeniden çalıştırır. Test: `tests/test_documents_db.py`.
- `db/migrations/065_document_details.sql`: belgenin ayrıntıları. Kalem iskontosu (brüt toplam, iskonto, ara toplam ayrı satır), oran kesintisi (hesaplanan oranın kesilen kısmı, ör. 2/10; "Ödenecek tutar"), para birimi ve isteğe bağlı kur (kullanıcı yazar), belge tarihi, vade, açıklama, taraf e-postası, kullanıcının eklediği alanlar. Yazıyla tutar uygulamada hesaptan türetilir. Tutar sorusu ya da belge parçaları olan işlem artık soru-cevap ve özet kartı olmadan doğrudan bu formu açar (`documents.direct`). Ölçüsü yazılmamış eski tanımların soruları kendi sözcüklerinden ölçü alır (tutar, oran, dahil, kime). Test: `tests/test_documents_db.py`.
- `db/migrations/066_sponsored.sql`: sponsorlu yer (fiyat kalemi 055 `sponsored_slot_day`). İşletme yayındaki kendi kaydı için 1-30 gün satın alır; her gün fiyat kuralındaki tutar hizmet kredisinden harcanır (`core.sponsor_buy`; tutar istemciden alınmaz, görülen gün fiyatı değiştiyse 409, kredi yetmezse 402 ve hiçbir şey yazılmaz; aynı anahtar ikinci kez gelirse ilk satın alma döner). Süren sponsorluk varsa yeni günler onun bitişinden başlar. Satın alınan günlerde kayıt, konusu kullanıcının süren işine organik öneriyle aynı ölçüyle uyduğunda (pg_trgm, karşı taraf) ana ekran önerilerinin başında “Sponsorlu” etiketi ve “Neden?” açıklamasıyla görünür; iş başına en çok üç sponsorlu öneri (ana ekranda 6'da 3, iş ekranında 10'da 3), organik sıralama değişmez, kendi kaydı sahibine gösterilmez. Gösterim ve tıklama sayılır (kişiye bağlanmaz). Uçlar `GET/POST /v1/sponsored`, `POST /v1/sponsored/{id}/click`, `POST /v1/sponsored/seen`; ekran `/one-cikar` (`app/sponsor.py`, Araçlar'da “Öne çıkar”). Satış, finans yöneticileri `sponsored_slot_day` fiyatını açınca başlar. Test: `tests/test_sponsored_db.py`.
- `db/migrations/067_credit_offer.sql`: hizmet kredisinin herkese açık teklifi. `core.credit_offer()` oturumsuz okunur: yürürlükteki politikanın paketleri, iade süresi, KDV oranı, üst sınırlar ve metin sürümü (hesap ve bakiye yok). Politika açık değilse paket listesi boş döner (onaylanmamış fiyat yayımlanmaz, 7.9). `/fiyatlar` ve yasal sayfalar buradan okur. 055'ten sonra; tekrar çalıştırılabilir. Test: `db/tests/067_credit_offer_test.sql`, `tests/test_legal.py`.
- `db/migrations/068_page_types.sql`: "sayfa kurulumu" bir işletme türü değildir. Modelin daha önce kurduğu "İşletme sayfası kurulumu" gibi türleri arşivler (tohum türlerine ve "Web sayfası tasarımı" gibi gerçek işlere dokunmaz); uygulama artık böyle adları tür saymaz (`typebuild.is_generic`). Sayfa kurulumunda sabit tür listesi yoktur: işletme adını ya da tanıtımını yazınca `POST /v1/jobs/{id}/booking/types` katalogdan yakın türleri bulur, model bunlardan birini seçer ya da yeni türü hizmetleriyle tanımlar, çekirdek denetler. Bir şeye yapılan işler ("Kombi bakım montaj") `chat_hints.json` › `service_words` ile tanınır; ürün alanları, stok ve kiralık adet sorulmaz. 009'dan sonra; tekrar çalıştırılabilir. Test: `tests/test_page_type.py`, `tests/test_page_type_db.py`.
- `db/migrations/069_admin_settings.sql`: yönetim › kullanıcılar ve ayarlar (`/yonetim/ayarlar`, `app/admin/settings.py`). `owner` yetkisi olan yönetici, kişiyi tam telefon numarası ya da hesap kimliğiyle bulur (ada göre arama ve kullanıcı listesi yok), yönetici yapar, yetkilerini değiştirir, çıkarır; kimse kendi yetkisini değiştiremez, yeni yetki yalnız telefonu doğrulanmış hesaba verilir. `finance` yetkisi olan yönetici fiyat ve kredi politikası önerir, başkasının önerisini onaylar ya da reddeder, açık fiyatı kapatır. İki kişi kuralı 055'teki gibidir (öneren onaylayamaz); ayrıca onaylayan bakarken öneri değiştiyse karar 409 ile durur. Kalemler sahipsiz `price` düğümlerinden gelir, yeni kalem için kod değişmez. Her işlem ve her kişi araması denetim izine yazılır. Uçlar `GET /v1/admin/settings`, `POST /v1/admin/people/lookup`, `/people/{id}/roles`, `/prices/{key}/propose|decide|close`, `/credit-policy/propose|decide`. 055'ten sonra; tekrar çalıştırılabilir. Test: `db/tests/069_admin_settings_test.sql`, `tests/test_admin_settings_db.py`.
- `db/migrations/070_price_by_type.sql`: türe göre fiyat. Üst türe yazılan tutar altındaki bütün türlere geçer, ayrıca yazılan alt tür kazanır (kendisi, sonra en yakın üstü, sonra "listede olmayanlar"; o da boşsa kalem o tür için satışa kapalıdır). Sponsorlu yer (066) gün fiyatını kaydın türüyle hesaplar, `/one-cikar` her kaydın kendi fiyatını gösterir (`core.sponsor_quote`). Kalem neye göre fiyatlanabileceğini sözlükten söyler (`db/seed/credit.json` › `basis`), form yalnız onları sunar ve çekirdek ötekini reddeder. 069'u kendisi çalıştırır; 055, 066 ya da 069 yeniden çalıştırılırsa ardından bu da çalıştırılmalıdır. Test: `db/tests/070_price_by_type_test.sql`, `tests/test_sponsored_db.py`.
- `db/migrations/071_page_words.sql`: sayfa kurma işleminin adı "Sayfa kurmak" (kişisel ve rol sayfasında da aynı işlem; kaynak `db/seed/actions.json`). Kurulum formu bu sürümde sunulanlara göre akar: önce ne sunulduğu sorulur, kalem hizmet mi ürün mü adından ve türünden bulunur (`item_nature`, sözcükler `db/seed/chat_hints.json` › `service_words`), kullanıcı tek dokunuşla değiştirir (`service`). Hepsi hizmetse ürün modülleri (`Module.goods`: sipariş, kiralama) sorulmaz. Süre, stok ve kiralık adedi kendi modülünün adımındadır. Kişisel sayfada tür, sunulanlardan ve tanıtımdan bulunur; kişinin adı modele gitmez. 031 yeniden çalıştırılırsa gerekmez; tekrar çalıştırılabilir.
- `db/migrations/072_listing_steps.sql`: satan tarafın soruları ve ilan ücreti adımı, hepsi veride. İşlem sözlüğünde (`db/seed/actions.json`) fiyat tek tutar olarak sorulur (`measure`, `short`, `later`: "Fiyatı sonra konuşalım") ve yayından önce ücretli bir adım vardır (`price`: 055 fiyat sözlüğündeki kalemin anahtarı, `listing_fee`). Kalemin fiyatı açılana kadar adım "şu an ücretsiz" görünür. Fiyat açılınca tutar özette ve yayın kartında gösterilir, kullanıcı onaylayınca kredi harcaması ile yayın aynı işlemde yapılır; ödenen 14 gün içinde kaldırıp yeniden yayınlamak ücretsizdir (`app/fees.py`). Tür kataloğunda çevredeki kolaylıklar gayrimenkulün alanıdır; satılan şeyin türü nesneden bulunur (ev → konut, emlakçı değil). Modelin sormadığı alanlar özetten önce tek kartta sorulur (`app/agent/listing_card.py`). 031'i yeniden çalıştırır; tekrar çalıştırılabilir. Test: `tests/test_listing_card.py`, `tests/test_listing_fee_db.py`.
- `db/migrations/073_payment_settings.sql`: ödeme kuruluşu ayarı (`/yonetim/ayarlar` › Ödeme ayarları, `app/admin/psp.py`). Asıl ve yedek kuruluş, açık/kapalı, test modu ve ödeme şekilleri sahipsiz `payment_policy` düğümündedir; kuruluş ve şekil sözlüğü `db/seed/payments.json`. Bir finans yöneticisi önerir, başkası onaylar (bakarken öneri değiştiyse 409); açık kuruluşu tek finans yöneticisi hemen kapatabilir. Hepsi kuralın eskisi ve yenisiyle denetim izine yazılır. Gizli anahtar veritabanına ve ekrana hiç gelmez, `.env`'de kalır; ekran yalnız "tanımlı / eksik" gösterir. "Bağlantıyı sına" kuruluşa var olmayan bir siparişi sorar (ödeme oluşmaz). Ödeme adımı `core.payment_settings()` okur (`{"primary","backup","providers":{"paytr":{"enabled","test_mode","methods":["card","eft"]}},"tester"}`); onaylı ayar yoksa `NULL` döner ve `.env`'deki `N3_PSP` geçerlidir. Test modunda para çekilmeden kredi yüklendiği için o kuruluş yalnız yöneticiye açılır (`tester`). 069'dan sonra; tekrar çalıştırılabilir, onaylı ayar korunur. Uçlar `POST /v1/admin/payments/propose|decide`, `/v1/admin/payments/{kuruluş}/close|check`. Test: `db/tests/073_payment_settings_test.sql`, `tests/test_admin_settings_db.py`.
- `db/migrations/074_bank_transfer.sql`: doğrudan havale/EFT (`app/credit/transfer.py`). Ödeme ayarına şirketin banka hesabı (`transfer`) eklenir; aynı iki kişilik onayla açılır. Müşteri siparişe özel açıklama koduyla kendi bankasından gönderir (`core.payments`, `psp = 'havale'`), finans yöneticisi `/yonetim/ayarlar` › Gelen havaleler'de bankada gördüğü tutarı yazıp onaylayınca kredi `core.payment_settle` ile yazılır. İadeler aynı bölümde elle kapatılır; ödeme işçisi havaleye karışmaz. 073'ten sonra; tekrar çalıştırılabilir, **073 yeniden çalıştırılırsa 074 de çalıştırılmalı**. Uçlar `POST /v1/credit/payments/{sipariş}/havale`, `/v1/admin/transfers/{ödeme}/decide`, `/v1/admin/transfers/refunds/{işlem}`. Test: `db/tests/074_bank_transfer_test.sql`, `tests/test_admin_settings_db.py`.
- `db/migrations/075_credit_packages.sql`: kredi paketleri ekrandan düzenlenir (`/yonetim/ayarlar` › Kredi paketleri, `app/admin/packages.py`): ekle, sil, sırala, açıklama maddeleri, açık/kapalı. Paketler kredi politikasının `packages` parçasıdır (`{"amount_kurus","open","notes"}`); `packages_kurus` bundan üretilir ve yalnız açık paketleri yöneticinin sırasıyla verir, ödeme onu okumaya devam eder. Aynı iki kişilik onay ve denetim izi geçerlidir; paketler ile koşullar ayrı önerilir, başkasının öteki parçadaki bekleyen önerisi ezilmez (409). İade ve geçerlilik maddelerini sayfa politikadan kendisi ekler. Fiyatlar sayfası önbellek yüzünden en geç bir dakikada yenilenir. 069'dan sonra; tekrar çalıştırılabilir, **055 ya da 067 yeniden çalıştırılırsa 075 de çalıştırılmalı**. Uç `POST /v1/admin/credit-packages/propose` (karar `/credit-policy/decide`). Test: `db/tests/075_credit_packages_test.sql`, `tests/test_admin_settings_db.py`, `tests/test_legal.py`.
- `db/migrations/076_pay_and_publish.sql`: ilan ücretini paket almadan ödeme. Kredi yetiyorsa ücret krediden düşer (072). Yetmiyorsa kullanıcı aynı adımdan `/kredim?is=<iş>` ekranına gider ve yalnız o ücreti kartla ya da havaleyle öder (`topup_spend`). Ödeme gelince `core.payment_settle` aynı işlemde krediyi yazar, ücreti düşer, fatura işini açar ve ilanı yayına alır (`core.paid_publish`); havalede bunu finans yöneticisinin onayı başlatır. Yayınlanan içerik, ödemeden önce onaylanan önizlemedir (işte `on_payment`). İş kapandıysa, ilan zaten yayındaysa ya da fiyat değiştiyse ücret düşülmez, tutar kredi olarak kalır. Uçlar `GET/POST /v1/jobs/{id}/pay`. 074'ten sonra; tekrar çalıştırılabilir, **055 ya da 074 yeniden çalıştırılırsa 076 da çalıştırılmalı**. Test: `db/tests/076_pay_and_publish_test.sql`, `tests/test_listing_fee_db.py`.
- `db/migrations/077_bonus_credit.sql`: paketlerde hediye kredi. `/yonetim/ayarlar` › Kredi paketleri formunda "Hediye kredi" (`packages[].bonus_kurus`). Fatura ve ödeme yalnız ödenen tutardır; hediye defterde ayrı `bonus` partisidir. Sipariş açılırken `core.payments.bonus_kurus`'a yazılır, ödeme geçerli olunca tetikleyici aynı işlemde krediyi ekler (`payment_settle` değişmez). Önce ödenen kredi harcanır; yükleme iade edilince kalan hediye iptal olur. 076'dan sonra; tekrar çalıştırılabilir, **055 ya da 075 yeniden çalıştırılırsa 077 de çalıştırılmalı**. Test: `db/tests/077_bonus_credit_test.sql`, `tests/test_admin_settings_db.py`, `tests/test_legal.py`.
- `db/migrations/078_action_words.sql`: "Ne yapmak istiyorsun?" kartı ve modelsiz tahmin işlem sözlüğünden. İşlem kaydına `choice` (kartta görünen metin) ve `words` / `weak_words` (cümleden işlemi bulan kökler) eklendi; koddaki sabit kategori, zaman ve kök listeleri kalktı (`app/agent/stored.py`). Tekrar soru ve dayanaksız bilgi denetimi `app/agent/settle.py` (Sözleşmeler 5.6-5.8). 031'i yeniden çalıştırır; 077'den sonra, tekrar çalıştırılabilir. Kurulmadan da çalışır (kökler tohumdan okunur). Test: `db/tests/078_action_words_test.sql`, `tests/test_settle.py`, `tests/test_dynamic_cards_db.py`.
- `db/migrations/079_templates.sql`: şablonlar (tür × işlem). Sorular kullanımla oluşur: modelin sorduğu soru önce yalnız o kullanıcıya, 5 farklı kullanıcı yanıtlayınca herkese şablon olur; işe yarayan öne geçer, boş bırakılan düşer; tutar ve hukuk soruları yönetici onayı bekler (Sözleşmeler 6.1). Kişisel bilgi soruları karttan çıkar (`db/seed/question_guard.json`). Kurulmadan da çalışır (şablonsuz). 078'den sonra; tekrar çalıştırılabilir. Test: `tests/test_templates.py`, `tests/test_templates_db.py`.
- `db/migrations/080_template_admin.sql`: şablon yönetimi (`/yonetim/sablonlar`, katalog yetkisi). Tür × işlem sorularını listele, ara, onayla, düzenle, ekle, kapat; tutar ve hukuk soruları yalnız buradan açılır; her karar denetim izine yazılır (`app/admin/templates.py`). 079'dan sonra; tekrar çalıştırılabilir (079 yeniden çalıştırılırsa 080 de çalıştırılmalı). Test: `tests/test_admin_templates_db.py`.
- `db/migrations/081_page_setup.sql`: sayfa kurulumu veriden gelir ve kullanımla öğrenir. Adım sırası, fiyat birimleri, boş formun gün ve saatleri, modül sözcükleri, ana ekranın örnek cümleleri ve teklif verenin zaman seçenekleri `db/seed/actions.json` içindedir. Yayınlanan sayfanın türü, yetenekleri, saatleri, birimleri ve sunduklarının adları (fiyatsız) `core.setup_use` tablosuna yazılır; aynı türde 5 işletmede görülen değer o türde önerilir (`app/agent/pagelearn.py`). Yönetim ekranındaki İşlemler bölümünden düzenlenir; düzenleme, tohum yeniden çalışınca da kalır (`core.action_edits`). 031'i de çalıştırır; 080'den sonra; tekrar çalıştırılabilir. Test: `tests/test_page_setup.py`, `tests/test_page_setup_db.py`.
- `db/migrations/082_page_fees.sql`: sayfa yayını (`page_publish`) ve randevu formu (`booking_form`) iki ayrı ücret kalemi. İkisi de fiyatsız yüklenir; `/yonetim/ayarlar` üzerinden fiyat açılana kadar ücretsizdir. Form ücreti ödenmeden sayfa yayına girer, randevu ve kiralama formu kapalı durur (`attributes.form_locked`). Kredi yetiyorsa krediden, yetmiyorsa yalnız o ücret ödenerek açılır; ücret 90 günü kapsar. Hangi modüllerin formu olduğu işlem kaydındadır (adımın `opens` alanı). 031 ve 076'yı da çalıştırır; 081'den sonra; tekrar çalıştırılabilir (055, 074 ya da 076 yeniden çalıştırılırsa 082 de çalıştırılmalı). Test: `tests/test_page_fees_db.py`.
- `db/migrations/083_item_units.sql`: fiyat birimi kalemin kendisinden gelir ve işletme kendi birimini yazar (`core.unit_ok`: kısa sözcük; para birimi ve bağlantı olamaz). Öneri sırası: aynı türde 5 işletmenin o kalemde kullandığı, türün kaydı (yeni türde model yazar), işlem kaydındaki `setup.unit_words` (`/yonetim` › İşlemler). Sipariş satırı birimle yazılır ("2 kg Bal"). Bu dosya 031 ve 081'i de çalıştırır; 045 yeniden çalıştırılırsa bu da çalıştırılmalı.
- `db/migrations/084_page_renewal.sql`: yayın süresi biten işletme sayfası. Sayfa 30 gün daha bağlantısıyla açılır; işletmenin açtığı telefon ve adres (`attributes.contact`) ile istek formları kapalıdır. Sahibine son 14 günde ve bittikten sonra yenileme önerilir (iş sayfası, iş listesi, Panelim); yenileme aynı kaydı uzatır, adres ve yorumlar korunur. Yayın ücreti açıksa yenileme de o ücrettir. Bu dosya 076'yı yeniden çalıştırır ve yayındaki sayfaların işini 30 gün uzatır; tekrar çalıştırılabilir.
- `db/migrations/085_chat_independent.sql`: işlem sohbetten bağımsızdır (KVKK). "Bu sohbeti sil" (`POST /v1/jobs/{id}/erase`) ve Panelim → "Tüm sohbet geçmişimi sil" yalnız konuşmayı siler (`core.erase_talk`); iş, ilan, teklif, bağlantı, randevu ve belge durur, açık iş sürer. Henüz iş doğmamış taslak (`core.intent_has_work` = false) sohbetiyle birlikte gider. Kapanmış işin kaydını silmek ayrı düğmedir: "Bu işin kaydını sil" (`POST /v1/jobs/{id}/erase-record`, süren işte 409). 085 kurulmadan sohbet silme 503 döner, eski (işi silen) yola düşmez. Test: `tests/test_privacy_db.py`.
- `db/migrations/087_admin_names.sql`: yönetim ekranında kişi adı "Bilgilerim"den gelir (`attributes.profile.name`), yoksa düğümün adı; ikisi de yoksa "Adı yazılmamış hesap". Yönetici listesi, kişi arama, bekleyen öneri ve denetim izi için geçerlidir.
- `db/migrations/088_scenes.sql`: ilan sahnesi. Logodaki adam ilandaki işi yapar (bisiklete biner, evi kiraya verir). Sahne ilana değil tür × işlem × yan üçlüsüne aittir (`core.scenes`): bir kez üretilir, aynı türdeki bütün ilanlar kullanır; hiçbir tür ya da işlem için kod yoktur. Yayına giren tekil ilan sahnesini sıraya koyar, arka plan görevi (`python -m app.scenes.worker`) üretir: model duran sahneyi ve hareketini JSON olarak önerir, çekirdek denetler (`app/scenes/schema.py`) ve SVG çizer (`draw.py`; betik ve stil yok), model resme iki kez bakıp ilanı anlatıp anlatmadığını puanlar (ikisi de 5 üzerinden en az 4, toplamı en az 9 olmalı). En çok üç çizim yapılır. Hiçbir çizimi geçmeyen sahne 30 dakika sonra baştan çizilir; üçüncü çalışmada da olmazsa kapanır. Kapanmış sahneyi yeniden denemek: `UPDATE core.scenes SET status = 'pending', tries = 0, locked_at = NULL WHERE status = 'failed' AND body IS NULL`. Sahne yokken ilanın başlığı düz tabeladadır; yayın sahneyi hiç beklemez. Modele yalnız türün ve işlemin adı gider. Adres: `/sahne/<kimlik>.svg` (`?duran=1` hareketsiz; "hareketi azalt" tercihinde o gösterilir). Kötü çıkan sahneyi kapatmak: `UPDATE core.scenes SET status = 'failed' WHERE id = '<adresteki kimlik>'`. 087'den sonra; tekrar çalıştırılabilir. Test: `tests/test_scenes.py`, `tests/test_scenes_db.py`.
- `db/migrations/089_retention_keeps_jobs.sql`: saklama süresi yalnız konuşmayı siler (KVKK, v1.18). Gece görevi (`python -m app.privacy.retention`) kapanmasından 36 ay geçen işin artık yalnız sohbetini siler; iş kaydı (başlık, cevaplar, ilan, teklif, yazışma) kullanıcı silene kadar durur. İş doğmamış taslak ve oturumu bitmiş misafirin verisi eskisi gibi tümüyle silinir. 089 kurulmadan görev süresi dolan işlere dokunmaz. 085'ten sonra; tekrar çalıştırılabilir. Test: `tests/test_privacy_db.py`.
- `db/migrations/090_free_first.sql`: ilk X yayın ücretsiz. Yönetim › Kullanıcılar ve ayarlar › Fiyatlar'da kalemin "Her hesaba ilk kaç yayın ücretsiz" alanı; fiyatla birlikte iki finans yöneticisi açar. Hak hesap ve kalem başına sayılır (`core.fee_waivers`), bitince ücret önceki gibi alınır. 055 ya da 070 yeniden çalıştırılırsa bu da çalıştırılmalı.
- `db/migrations/091_package_contents.sql`: paketin içeriği ve satış koşulları: ad, tanıtım, etiket, öne çıkarma, satış tarihi, kim alabilir, hesap ve adet sınırı, ilk yüklemeye özel, bağlantıyla satılan paket ve hizmet hakları (`core.fee_grants`). Hazır başlangıçlar `app/admin/package_templates.json`'dadır, tutar içermez. 090'dan sonra; 055, 070, 075, 077 ya da 090 yeniden çalıştırılırsa bu da çalıştırılmalı. Test: `db/tests/091_package_contents_test.sql`, `tests/test_package_contents_db.py`.
- `db/migrations/092_right_limits.sql`: paket hakkının fiyat sınırı ("5 ilan, ücreti 25 TL'ye kadar olanlar"). 091'den sonra; 091 yeniden çalıştırılırsa bu da çalıştırılmalı. Test: `db/tests/092_right_limits_test.sql`, `tests/test_package_contents_db.py`.
- `db/migrations/094_search_policy.sql`: arama motorlarında görünürlük türün tanımında (`search`: default | consent | never) ve giriş sayfalarındaki işi başlatan cümleler (`journey.start`). 093'e bağlı değil. Çalıştırılmazsa giriş sayfaları açılır ama işi başlatan düğmeler görünmez. Test: `tests/test_seo.py`, `tests/test_booking_db.py`.
- `db/migrations/095_type_phrases.sql`: türün işlem başına cümlesi (`say`: "Ev almak istiyorum"); ana ekran örnekleri ve giriş sayfasındaki alım, satım, kiralama düğmeleri buradan. 094'ten sonra. Çalıştırılmazsa yalnız hizmet işlemlerinin (teklif, randevu) örnekleri ve düğmeleri görünür. Test: `tests/test_seo.py`.
- `db/migrations/096_role_templates.sql`: ana ekranın Rol satırı için meslek olmayan yaygın roller (`role_template`, `db/seed/role_templates.json`: Ev sahibi, Kiracı, Öğrenci ...) ve kullanımdan doğan ortak roller (`core.shared_roles`: en az 5 farklı kişide kabul edilmiş, özel nitelikli olmayan roller; yalnız ad ve sayı döner). 095'ten sonra. Çalıştırılmazsa Rol satırında yalnız meslek kolları görünür. Test: `tests/test_flow_db.py`.
- İlan, talep ve sayfa metni (migration yok; `app/agent/listing_text.py`): yayın adımında model verilen bilgilerden kısa bir metin önerir, eksik en çok iki bilgi metnin içinde boşluk olarak durur ve dokununca tamamlanır; sahibi onaylamadan yayına girmez. Çekirdek her cümleyi dayandığı bilgiyle karşılaştırır, kaynaksız sayı, ad ya da iddia taşıyan cümleyi atar (`db/seed/text_guard.json`). Metin işin `constraints.text` alanında, yayındaki kaydın `text` alanındadır. İşletme sayfasında aynı kutu tanıtım yazısını (`intro`) doldurur. Kişi başına günlük öneri sınırı `N3_LISTING_TEXT_DAILY_LLM_CALLS` (40), sohbet hakkından düşmez. Test: `tests/test_listing_text.py`, `tests/test_listing_text_db.py`.
- `db/migrations/097_product_listing.sql`: ürün ilanı (`app/agent/listing_face.py`): yeni üst tür `urun` ve türlerin `listing` kaydı. Altındaki türler (elektronik, aksesuar, giyim ve modelin sonradan açtıkları) ilanda ürün adı, fiyat ve seçeneklerle görünür. Çalıştırdıktan sonra uygulamayı yeniden başlatın.
- `db/migrations/098_listing_questions.sql`: ilanı zenginleştiren sorular: türün `listing.fields` listesi (giyimde mevsim, nerede giyilir, desen). 097'den sonra çalıştırın; kayıtta liste varsa dokunmaz. Çalıştırdıktan sonra uygulamayı yeniden başlatın.
- `db/migrations/099_type_local_places.sql`: alt türün kendi yerel işletme tanımı (tırnak, güzellik: talep kökleri, Overture kategorileri, listede görünen adı). 098'den sonra; kayıtta alan varsa dokunmaz. Çalıştırılmazsa bu işlerde işletmeler üst türden (kuaför) aranır, adında işin kendisi geçenler öne gelir. Çalıştırdıktan sonra uygulamayı yeniden başlatın.
- `db/migrations/100_place_categories.sql`: işletme eşlemesi elle yazılmaz. Rehberdeki bütün kategoriler (`core.place_categories`), kategorisi olmayan türün modelle bir kez seçilen kategorisi (`core.type_set_places`, `app/agent/typeplaces.py`) ve işin satan mı arayan mı olduğunu belli eden sözcükler (`side_words`, işlem kaydında). 099'dan sonra, ama önce rehber yeni betikle bir kez yeniden doldurulur (Yerel işletmeleri doldurma): model eksik listeden seçmesin.
- Öneriler iş başlar başlamaz görünür (migration yok; `GET /v1/jobs/{id}/finds`, `app/agent/match.py` finds): sorular sürerken işin içinde, pencere kapanınca sohbette, ana ekranda "İşlerine uygun" altında. Uyan sayfalar, yayındaki kayıtlar ve rehberdeki işletmeler. Ana ekran bütün süren işlere bakar (`app/agent/suggest.py`): önce her işten birer kart, sonra ikinciler, iş başına en çok 3 yayındaki kayıt ve 3 rehber işletmesi; plan işleri de dahil, Arşiv'dekiler en sonda. Her işin sekmesinde o işin 6 kaydı durur (en çok 3'ü sponsorlu, `groups`); kaydırma yoktur, "Hepsini göster" karışık listenin kalanını açar, önerisi çıkmayan işler altında yazılır. İş ekranında 10 kayıt; hepsi inceleme penceresinde ayrıntısıyla (yayındaki kaydın kendi sayfası, rehberdeki işletmenin adresi, telefonu, yol tarifi ve hazır mesajı). Yer bilinmiyorsa sorulur; aynı roldeki önceki işin yeri yalnız aramada kullanılır, işe yazılmaz. Test: `tests/test_places_db.py`, `tests/ekran/test_akislar.py`.
- Giriş sayfalarında rehberdeki işletmeler (migration yok): Overture açık verisinden yüklenen üye olmayan işletmeler ad, tür, ilçe, telefon, adres ve web sitesiyle listelenir (kaynak ve lisans yazılır, "Sayfanı aç" ve kaldırma isteği bağlantısı); rehberde işletmesi olan ilçe sayfası dizine girer ve site haritasına eklenir. Site haritası 40.000 adresi aşınca harita dizini olur (`/sitemap/<n>.xml`). Test: `tests/test_flow_db.py`.
- Yapay zekâ asistanları için site metni (`app/llms.py`, migration yok): `/llms.txt` kısa dizin, `/llms-full.txt` hepsi, `/llms/<bölüm>.txt` (türler, meslekler, belgeler, ürünler, aktörler, sayfalar). Elle yazılmaz, sabit değildir: her saat veritabanındaki etkin ve herkese açık sözlüklerden (katalog, resmî meslek kolları ve NACE, MYK yeterlilikleri, ürün ve hizmet sınıfları, aktör türleri) ve aramaya açık sayfalardan yeniden kurulur. Yönetici bir sözlük kaynağını açınca metin kendiliğinden büyür. Test: `tests/test_seo.py`, `tests/test_flow_db.py`.
- `db/migrations/056_attribution.sql`: kaynak takibi ve iki taraflı sonuç onayı. Reklam ya da kampanya bağlantısıyla gelen kişiye bir kez çerez izni sorulur (eşit ağırlıklı Kabul et / Reddet); izin verirse hangi bağlantıdan geldiği imzalı çerezle (`n3_ft` ilk, `n3_lt` son dokunuş, 30 gün; tercih `n3_rz`) tutulur, izin yoksa yalnız anonim günlük iniş sayacı (`core.touch_daily`) artar. Kampanya parametreleri: `n3c=<kod>` (platform kampanyası/reklamı), `utm_*`, tıklama türü (`gclid`, `fbclid`, `ttclid`; değeri saklanmaz), `k=p` (işletmenin kendi linki; paylaş düğmesi ekler). Kaynak sınıfı çekirdekte yeniden hesaplanır (`core.touch_resolve`). Her randevu, kiralama ve siparişin genel bir sonuç kaydı (`core.results`) vardır: kaynak, yeni müşteri, işin içeriği (tür, usta/kaynak, kalemler, değer) ve iki tarafın ayrı cevapları (`core.result_attest`, yalnız eklenir, 10 dk içinde geri alınır). Bir taraf cevap verip öteki hatırlatmaya rağmen süresinde itiraz etmezse sonuç kesinleşir; farklı cevaplar `/yonetim`de güven yöneticisine düşer. Panelim'in en üstünde "Gerçekleşti mi?" bölümü; işletmenin randevu/sipariş satırlarında kaynak ve "Yeni müşteri" rozeti. Yönetim: kampanya oluşturma (finans), sponsor onayı (`/v1/campaigns`), huni (`/v1/admin/funnel`, CSV). Sonuç kaydı kuruma taşıma (040) ve misafir birleşmesiyle (008) birlikte taşınır. Gece görevi `python -m app.results.sweep`. Tanıtım ücretinin kredi defterine bağlanması ayrı migration'dadır (057, 055_credit'ten sonra). 052'den sonra; tekrar çalıştırılabilir. Test: `db/tests/056_attribution_test.sql`, `tests/test_attribution.py`, `tests/test_attribution_db.py`.
- `db/migrations/007_phone_verify.sql`: telefon doğrulaması (SMS kodu) ile numarayı hesaba bağlama. 001'i ister.
- `db/migrations/008_merge_guest.sql`: kayıtlı numarayla başka cihazdan girilince misafir işlerini hesaba taşıma. 007'yi ister.
- `db/places/load_overture.sql`: `python -m app.places.etl` çıktısını yükler (güncelle / arşivle)
- `db/migrations/101_place_loader.sql`: işletme rehberini dosyasız yükleme: bekleme tabloları, tek seferde geçiş (`core.places_apply`) ve dar `n3_places` rolü. 100'den sonra. Test: `tests/test_places_load.py`.
- `db/migrations/102_counterparts.sql`: her işin karşı tarafı (`app/agent/counterparts.py`): işletme önerisi türe değil rol × tür × işlem × konuya bakar (telefon + tamir = telefon tamircisi, ev + satmak = emlak ofisi, plan = gidilecek yer). Model rehberdeki kategorilerden bir kez seçer, cevap tarifin özetiyle herkes için saklanır. Ana ekran modeli beklemez: bekleyen işler (`pending`) ayrı istekle dolar. 101'den sonra; çalıştırılmazsa eskisi gibi yalnız türün eşlemesine bakılır (satan ve türü olmayan işe işletme çıkmaz). Çalıştırdıktan sonra uygulamayı yeniden başlatın. Test: `tests/test_counterparts_db.py`, `tests/ekran/test_akislar.py`.
- `db/migrations/103_guide_claims.sql`: rehberdeki işletme işlem yapılabilir (`app/places/guide.py`): giriş sayfasındaki satır pencere açar, müşteri o işletmeyle işi başlatır, sahibi telefonuyla kaydolup işletmeyi üzerine alır (kanıt: listedeki numara), tamamlanan iş puan bırakır. 102'den sonra; çalıştırılmazsa pencere ve iş başlatma çalışır, sahip tarafı ve puan gizli kalır. Çalıştırdıktan sonra uygulamayı yeniden başlatın. Bekleyen başvurular `/yonetim` ekranında "İşletme başvuruları" bölümündedir (güven yetkisi). Test: `tests/test_guide_db.py`, `tests/ekran/test_ana_ekran.py`.
- `db/migrations/104_booking_tools.sql`: randevunun geri kalanı (`app/agenda`, `app/agent/booking.py`): saat değiştirme (müşterininki işletme onaylayınca geçer), işletmenin elle yazdığı randevu, iptal süresi, müşteriye sorular, kişiye göre fiyat, çevrim içi görüşme bağlantısı, kendiliğinden onay (v1.33; kapalı gelir) ve `/takvim` ekranı ile Google / Apple / Outlook'un okuduğu .ics adresi. 103'ten sonra; çalıştırılmazsa randevu eskisi gibi alınır, takvim ekranı ve saat değiştirme çalışmaz. Çalıştırdıktan sonra uygulamayı yeniden başlatın. Test: `tests/test_booking_tools_db.py`, `tests/ekran/test_takvim.py`.
- `db/migrations/105_booking_more.sql`: randevuda birden çok kişi (grup hizmeti: aynı saate dolana kadar yazılır), ek hizmetler, hizmete özel gün ve saat, özel günler, randevu arası boşluk, saate göre fiyat farkı, düzenli randevu (her hafta aynı saat, birlikte onay ve iptal), dolu güne bekleme listesi ve kapora (v1.34: doğrudan işletmenin hesabına, IBAN yalnız onaylı randevunun müşterisine). Hepsi kapalı gelir. 104'ten sonra; çalıştırılmazsa eski randevular çalışır, yeni ayarlardan yararlanan istekler olmaz. Test: `tests/test_booking_more_db.py`, `tests/ekran/test_randevu_ek.py`.
- `db/migrations/106_listing_words.sql`: cümleyle arama (Sözleşmeler 1.10) için yayındaki kayıtların sözcük dizini (`core.listing_words`: ad, tür, görünen bilgiler, sunulanlar). 105'ten sonra; çalıştırılmazsa arama yine çalışır, yalnız en yeni 600 kayda bakar.
- `db/migrations/107_type_limits.sql`: meslek kısıtları (meslek kanunları, v1.35; `app/limits.py`): tür kaydındaki `closed` ve `license` alanları; hukuk ve sağlık türlerini ekler, bu türlerde sponsorlu yer, tanıtım, kampanya ve yorumu veritabanında durdurur. 106'dan sonra, depo kökünden çalıştırılır; tekrar çalıştırılabilir. Çalıştırılmazsa formdaki ve teklif yolundaki kısıtlar yine geçerlidir, veritabanı koruması olmaz. Test: `tests/test_limits.py`, `tests/test_limits_db.py`, `tests/ekran/test_meslek_kisiti.py`.
- `db/migrations/108_action_rules.sql`: yeni işlemler proje sahibine sorulmadan açılır (v1.36; `app/agent/actionbuild.py`). Para ve hukuk işlemleri de öneren kullanıcıda hemen yürür, 5 kullanıcıda herkese açılır; sağlık ve kapalı alanlar (`db/seed/action_areas.json`: işe alım, bağış) yöneticiyi bekler; öneride deftere yazan adım olamaz. İşlemin kendi sonuç adı (`result`, "Aidat toplandı") iş kapanırken kayda yazılır. 031'i yeniden çalıştırır. 107'den sonra, depo kökünden çalıştırılır; tekrar çalıştırılabilir. Çalıştırılmazsa öneriler eski kuralla kaydedilir, işlemin kendi sonuç adı olmaz. Test: `tests/test_actionbuild.py`, `tests/test_action_build_db.py`.
- `db/migrations/109_action_results.sql`: her işlem kendi sonucuyla biter ("Satıldı", "Kiralandı", "Randevu onaylandı"). Ad işlemin kaydındadır (`db/seed/actions.json`, `result`); platformda gerçekleşen her başarılı kapanışta kayda yazılır, ana ekranda, işin denkleminde ve "Bu iş ne oldu?" kartında görünür. 108'den önce modelin kurduğu belge işlemlerine ad ekler, "Sayfa kurmak" ile aynı iş olan "İşletme sayfası kurmak" kaydını kapatır (silmez). 031'i yeniden çalıştırır. 108'den sonra, depo kökünden çalıştırılır; tekrar çalıştırılabilir. Çalıştırılmazsa eski sonuç adları görünür. Test: `tests/test_seo.py`, `tests/test_outcomes_db.py`, `tests/test_actionbuild.py`.
- `db/migrations/110_place_pages.sql`: site haritasına giren ilçe sayfalarının hazır özeti (`core.place_pages`). Harita sunucu yeniden başlayınca bütün rehberi tür tür taramaz, hemen açılır; özet rehber yüklenince yenilenir (101'i yeniden yükler). Çalıştırılmazsa rehber bir kez okunur: harita ilk açılışta yavaştır, sonuç aynıdır.
- `db/migrations/111_dictionary_types.sql`: resmî meslek kolları ve ürün sınıfları iş türü olur (`db/seed/dictionary_types.json`, `python -m app.seeds.dictypes` üretir). Sayfaları açılır, yalnız içerik gelince Google'a ve site haritasına girer; ana ekran listelerinde görünmez. Çalıştırılmazsa bu türler yoktur, gerisi aynı çalışır.
- `db/migrations/113_order_address.sql`: siparişte teslimat adresi (KVKK, v1.41; `app/agent/orders.py`, `app/privacy/seal.py`). Hangi teslim şeklinin adres istediği veridedir (sahipsiz `delivery_kind` düğümü, `address`). Adres uygulamada şifrelenir (`N3_SEAL_KEY`, yazılmamışsa `N3_HMAC_KEY`'den türetilir), işletme onayladıktan sonra görür ve her görüntüleme kayda geçer. Onaylanmadan biten istekte hemen silinir; onaylanan siparişte 114 ile işlem kaydı kadar (10 yıl) saklanır. Çalıştırılmazsa sipariş eskisi gibi adressiz alınır. Test: `tests/test_order_address_db.py`.
- `db/migrations/114_seller_orders.sql`: ürünü sohbetten ya da ilandan kartla satın alma (tüketici mevzuatı, v1.42; `app/deals.py`, `app/agent/sellers.py`, `app/agent/orders.py`). Doğrulanmış satıcı bilgisi (`core.sellers`), siparişin koşulları, ödeme kaydı (`core.deal_payments`), kargo takip numarası, cayma, iade ve karta geri ödeme; iade edilemeyen mal türleri veridir (sahipsiz `return_exempt` düğümü). Onaylanan siparişin adresini 10 yıl saklar. 113'ten sonra çalıştırılır; tekrar çalıştırılabilir. Çalıştırılmazsa ürün ilanı satış yapmaz, işletme sayfası siparişi eskisi gibi çalışır. Test: `tests/test_seller_orders_db.py`, `tests/ekran/test_ilan_siparis.py`.
- `db/migrations/115_work_rooms.sql`: siparişin, randevunun ve kiralamanın içinden yazışma (v1.43; `app/rooms/work.py`). Yeni tablo yok; mesajlar `events` içinde durur.
- `db/migrations/116_supply_catalog.sql`: tedarikçi kataloğu (`app/supply`). `core.supply_feeds` bağlantıyı şifreli, dosyanın son halini sıkıştırılmış tutar; ürünler `nodes` içinde sıradan ilandır.
- `db/migrations/117_supply_types.sql`: günlük ürün türleri (takı, telefon aksesuarı, mutfak ...; kaynak `db/seed/product_types.json`). Tedarikçi kategorisi okuma sırasında bu türlere eşlenir (`app/supply/types.py`).
- `db/migrations/118_supply_sources.sql`: tek ürün, altında tedarikçileri (v1.44; `app/supply/same.py`). Tedarikçi başına stok, alış ve okunma saati `core.supply_sources` içinde durur.
- `db/migrations/120_supply_texts.sql`: katalog ürünlerine özgün metin (v1.45; `app/supply/texts.py`). Metinler onaylanana kadar yalnız `core.supply_texts` içinde durur. Çalıştırılmazsa katalog eskisi gibi tedarikçinin metniyle çalışır.
- `db/migrations/121_supply_send.sql`: siparişi tedarikçiye siteden iletme (v1.46; `app/supply/send.py`, `gates.py`). Hesap anahtarları `core.supply_accounts` içinde şifreli, iletimin durumu `core.supply_sends` içinde durur. Çalıştırılmazsa sipariş eskisi gibi elle iletilir.
- `db/migrations/122_supply_sweep.sql`: katalogda kullanılmayan resimlerin temizliği ürünleri resim başına değil bir kez okur (`core.supply_photos_sweep`). Çalıştırılmazsa büyük katalogda temizlik bitmez; görev onu 60 saniyede bırakır, eski resimler silinmeden kalır.
- `db/migrations/123_listing_speed.sql`: çok ürünlü hesapta ve büyük rehberde ekranların hızı: kısmi indeksler ile `core.listing_posts`, `core.role_listings`, `core.places_find`, `core.places_far` (gerekçe 119 ile aynı). Uyan kayıt çok olunca rehber en uygun işletmeleri, arama (`core.listing_find`) istenen yer, tutar ve sıraya uyanları bütün kayıtların içinden seçer. Site çalışırken kurulur, yeniden başlatma istemez. Çalıştırılmazsa ekranlar eski, yavaş yoldan çalışır ve çok kayıtta yalnız en yeni 600 ilana bakar.
- `db/migrations/124_meaning.sql`: anlamla eşleştirme. Süren işin karşılığı harf benzerliğiyle değil anlamıyla bulunur ("kapıda kaldım" → çilingir). `core.listing_vectors` yayındaki kayıtların vektörünü, yanını ve ilini tutar (`core.nodes`'a yazılmaz); `core.listing_near` yalnız karşı tarafta, önce işin ilinde arar. Vektör uyanı olmasa da bir şeyler getirdiği için adayı yapay zekâ bir kez okur, kararı `core.job_matches`'ta durur ve öneriler onu gösterir (`match.suggestions`): uyan başta, uymayan hiç gösterilmez; henüz okunmamış kayıt ancak aranan şey onda yazıyorsa ya da türü işin türüyse görünür. Arama her zaman işten herkese açık kayıtlara doğrudur, işler birbirinde aranmaz. Özel nitelikli iş girmez; kapanan işin vektörü ve kararları silinir. Görev `python -m app.meaning.worker`; çalışmıyorsa adaylar harf benzerliğinden gelir ve aynı denetimden geçer. 123'ten sonra; pgvector 0.8 ya da yenisi.
- `db/migrations/125_word_learning.sql`: sözden öğrenme (`app/agent/wordlearn.py`). İş gerçekleşen bir sonuçla kapanınca anlatımındaki sözcüklerin hangi işlem ve türe çıktığı sayılır (`core.word_learned`: yalnız sözcük başı, işlem, tür, kişi sayısı); 5 farklı kişide görülen bağ yeni gelene ipucu olur. Model onu `ogrenilen` anahtarında görür, kişinin kendi sözü ve geçmişi önce gelir; model yokken kuralın bulamadığı işlem ve tür bununla bulunur. Ad, yer, sayı, cümle ve özel nitelikli iş girmez; "verilerim öğrenmede kullanılmasın" diyen hesap katılmaz; sohbeti silinen işin sözcükleri (`core.word_use`) silinir. Sohbette de öğrenir (`app/agent/replylearn.py`): selam ve hâl hatır yanıtından sonra kişi sohbeti sürdürdüyse yanıt iyi gitmiş sayılır, kişi başına bir kez; benzer mesajlarda 5 iyi yanıt birikince model onları `iyi_giden_yanitlar` anahtarında örnek olarak görür. Kişinin geçmişinden bir sözcük taşıyan yanıt yazılmaz. Ayrıca rehber araması için il ve kategoriyi birlikte tutan indeks (`btree_gin`) ve aynı sonucu yalnız gereken adları inceleyerek veren `core.places_find`. 124'ten sonra.
- `db/migrations/126_learn_now.sql`: öğrenme beklemez (v1.47). Biten iş ve iki saattir yazılmayan işsiz sohbet, kişisel bilgilerinden arındırılıp aynı gece veri setine geçer (`python -m app.privacy.retention`, `anonymize.learn`); önceden yalnız silinirken (30 gün / 3 yıl sonra) alınıyordu. Yalnız v5 aydınlatma metnini görmüş kişi girer; öğrenmeye katılmayan hesap, özel nitelikli iş ve karşı tarafla yazışma girmez. `core.learn_marks` aynı konuşmanın ikinci kez girmesini önler. Kapatmak için `N3_LEARN_NOW=false`. 125'ten sonra.
- `db/migrations/127_full_meaning.sql`: anlam kaydın bütün metninden okunur. 124'te açıklamanın yalnız ilk 200 harfi giriyordu; artık özellikler, seçenekler, işletme sayfasının sundukları ve açıklamanın tamamı girer, fiyat yine girmez. Eski kayıtlar bir kez yeniden okunur (`core.listing_vectors_again`); sırası gelene kadar eski anlamıyla aranır. Görev yeniden başlatılır. 124'ten sonra.
- `db/migrations/128_feedback.sql`: ekran görüntülü geri bildirim (`app/feedback.py`, `app/web/static/bildir.js`). Kişi "Bildir"e dokununca gördüğü ekranın resmi tarayıcının içinde çizilir (ekran paylaşma izni istenmez, dış kütüphane yoktur), kişi bir ya da birkaç neden seçip gönderir, resim kendiliğinden gider; not yazmak isteğe bağlıdır. Telefon, e-posta, adres ve şifre kutuları resimde kapalıdır. Yönetim ekranında (`trust`) resmiyle listelenir, bir sonuca bağlanır, sonuç kişinin ana ekranına döner. Nedenler ve sonuçlar `db/seed/feedback.json`'dadır; yenisi satır eklenerek gelir. Resim sonuçtan 30 gün, en geç 180 gün sonra gece göreviyle silinir. Çalıştırılmazsa pencere "Geri bildirim henüz açılmadı" der, site etkilenmez.
- `db/migrations/129_job_news.sql`: süren işe sonradan gelen karşılık haber olur (`app/meaning/news.py`). Eşleştirme görevi (124) işten sonra yayına giren bir kaydın işi karşıladığına karar verince `core.job_news`'e yazar; kişi siteye girince ana ekranında bir kez görür (`GET /v1/news`). Arayana yeni ürün ya da firma, sunana yeni talep. SMS ve e-posta gitmez. Güven yöneticisi karar bekleyen geri bildirim sayısını da orada görür. 128'den sonra; ardından site ve anlam görevi yeniden başlatılır. Çalıştırılmazsa haber çıkmaz, öneriler sürer.
- `db/migrations/130_admin_speed.sql`: yönetim sayfasındaki veri tohumu sayıları kayıtları kaynak başına değil bir kez okur; sayfa beklemeden açılır, sonuç aynıdır. Tek başına çalışır (049'dan sonra her an), ardından yeniden başlatma gerekmez.
- `db/migrations/131_health_open.sql`: sağlıkta genel alanlar (meslek kanunları). `core.type_closed` alt türün kaydındaki `open` alanını tanır: diyetisyen, psikolog ve fizyoterapistten teklif istenebilir; konuşma terapisti, odyolog, podolog, ergoterapist, ebe, evde hemşirelik, optik ve bakıcı türleri eklenir. 107'den sonra; ardından site yeniden başlatılır. Test: `tests/test_limits.py`, `tests/test_limits_db.py`.
- `db/migrations/132_test_payment_no_invoice.sql`: test ödemesine fatura kesilmez. Ödeme kuruluşu test modundayken test kartıyla yapılan ödeme kredi yazar ama para çekilmez; bildirim işlendikten sonra `core.payment_mark_test` ödemenin fatura durumunu "yok" yapar, bekleyen fatura işini kapatır. Bu dosyadan önce işlenmiş test ödemeleri için elle: `SELECT core.payment_mark_test('<sipariş no>');` (kesilmiş faturaya dokunmaz). 131'den sonra; ardından site yeniden başlatılır. Test: `tests/test_credit_db.py`.
- `db/migrations/133_admin_invoices.sql`: Yönetim › Kullanıcılar ve ayarlar › Faturalar (yalnız finans yöneticisi). Kesilemeyen, sırada bekleyen ve panelde iptal edilen faturalar ile son kesilenler listelenir. "Yeniden kes" faturayı yeniden sıraya koyar; istenirse önce fatura bilgisi düzeltilir (kendi ödemesinin bilgisini başka bir finans yöneticisi düzeltir). Kesilmiş e-Arşiv faturası değiştirilemez: BirFatura panelinde iptal edilir, burada "Panelde iptal ettim" ile işaretlenir (kullanıcı artık açamaz), sonra yeni ETTN ile yeniden kesilir. Her işlem denetim izine yazılır; eski fatura numarası ve ETTN orada kalır. Fatura durumuna `cancelled` eklenir. 132'den sonra; ardından site yeniden başlatılır. Test: `tests/test_admin_invoices_db.py`, `tests/ekran/test_yonetim.py`.
- `db/migrations/134_payment_requests.sql`: Yönetim › Kullanıcılar ve ayarlar › Müşteri ödemeleri (yalnız finans yöneticisi, `app/admin/payreq.py`). **Ödeme isteği:** yönetici müşterinin cep numarasını, tutarı ve ne için olduğunu yazar; numara saklanmaz (yalnız özeti). Ekran bağlantıyı ve hazır mesajı verir (kopyala, WhatsApp); SMS gönderilmez, çünkü Netgsm hattı yalnız doğrulama kodu içindir. Bu numarayı doğrulamış hesap isteği Kredim'de (`/kredim?istek=<id>`) görür ve ödeme kuruluşunun formuyla kendisi öder (`POST /v1/credit/requests/{id}/pay`); kredi ve fatura her zamanki gibi yazılır. Tutar paket olmak zorunda değildir, yükleme üst sınırları aynıdır, paket hediyesi ve hakkı yoktur (`purpose = 'request'`), doğrudan havale bu yolda açılmaz. **Elle ödeme kaydı:** nakit ya da siparişsiz bankaya gelen para; bir finans yöneticisi önerir, başkası onaylar (öneren ve hesap sahibi onaylayamaz). Onayda ödeme `psp = 'havale'` olarak açılıp hemen işlenir; iadesi havale iadesi gibi yönetimden kapatılır. Kurumsal faturada tevkifat sınırının üstü kaydedilmez. Uçlar `POST /v1/admin/pay-requests`, `/pay-requests/{id}/cancel`, `/manual-payments`, `/manual-payments/{id}/decide`. 133'ten sonra; ardından site yeniden başlatılır. Test: `tests/test_pay_requests_db.py`, `tests/ekran/test_yonetim.py`.
- `db/migrations/135_equation_use.sql`: ana ekrandaki Kim × Rol × Ne × İşlem satırları gerçek kullanımdan sıralanır. `core.equation_use` son işlerden (rol, tür, işlem) başına kişi sayısını verir (en az 5 farklı kişi; hassas rol ve iş, silinen iş sayılmaz). Önce kişinin kendi işleri, sonra bunlar, sonra modelin o rol için önerisi gelir (`app/equation.py` live, `GET /v1/equation/live`; model rol başına günde bir). 134'ten sonra; ardından site yeniden başlatılır. Çalıştırılmazsa sıra kişinin kendi işleri ve modelin önerisinden çıkar.
- `db/migrations/136_gaps.sql`: sistemin yapamadığı işler (`app/gaps.py`, Anayasa tek kural). Model bir işi bugün yapamadığını söyleyince, istenen işlem açılamayınca, ne istendiği anlaşılamayınca, kişi "yanlış anladın" deyince, yapay zekâ yanıt vermeyince ve iş süresini sonuçsuz doldurunca (gece görevi) kişisel bilgisi çıkarılmış kısa bir adla yazılır. Yakın yazılan adlar tek satırda toplanır, kaç farklı kişinin yaşadığı sayılır. Yönetim › "Yapamadıklarımız ve çözüm önerilerim" (katalog yöneticisi): yapılsın, artık yapılıyor, zararlı ya da kanuna aykırı, eksik değil. İşaretler ve kararlar `db/seed/gaps.json`'dadır. Özel nitelikli konuda metin yazılmaz, öğrenmeye katılmayan hesap sayılmaz, kişi bağı bir yıl sonra silinir. `POST /v1/admin/gaps/{id}`. Gece görevi (`app.privacy.retention`) eksikleri gruplar, nedenini bulur ve çözüm önerir (`core.gap_fixes`); yönetici Yönetim ekranında yalnız öneriye karar verir, `POST /v1/admin/gaps/look` geceyi beklemeden inceletir.
- `db/migrations/137_job_steps.sql`: adımlı iş (`app/agent/steps.py`). Hiçbir kalıba uymayan ya da birden çok adım isteyen ihtiyaç (`solve`, akış `steps`) ilana ya da teklife çevrilmez: model hedefi ve en çok 8 adımı çıkarır, her adımın sahibi vardır (sistem, kişi, başkası). Sırası gelen sistem adımı kendiliğinden yazılır (dilekçe, plan, tablo; gerekiyorsa kanun ve rehber okunur), kişi kendi adımını işaretler, başkasının adımı gerekiyorsa kendi teklif ya da ilan işini açar ve o iş kapanınca adım biter. Sohbete yazılan söz adımları yeniler, olmayan adımın yerine başka yol konur. Hepsi bitince "İhtiyacın karşılandı mı?" sorulur: evet işi kapatır, hayır eksik olarak yazılır (136). 030 ve 031'i de çalıştırır. Uçlar: `GET/POST /v1/jobs/{id}/steps`.
- `db/migrations/138_licenses.sql`: mesleki belge onayı (`app/licenses.py`), kişi ve kurum için, her meslekte. Kişi belgesini sohbette yazar, güven yöneticisi veren kurumun kaydına bakıp ücretsiz onaylar; "Belgesi kontrol edildi" sayfada, listede ve tekliflerde görünür, süresi geçince kalkar. Kanunun aradığı meslekte (tür kaydında `check`) sayfa onayı bekler. Kredi paketine "yalnız belgesi onaylı hesap" seçeneği ekler. `db/seed/catalog.json` dosyasını okur, depo kökünden çalıştırılır.
- `db/migrations/139_customer_contact.sql`: müşteri kaydı. Faturayla birlikte ilçe ve cep telefonu da entegratöre gider; telefon bizdeki ödeme kaydından fatura kesilince ya da ödeme tutmayınca silinir. Ödeme formunda isteğe bağlı hediye izni (`app/credit/gifts.py`): ad, telefon ve adres şifreli saklanır, kişi Kredim'den geri alır, finans yöneticisi `/yonetim/ayarlar`da görür (her açılış denetim izinde). Çalıştırılmazsa ödeme eskisi gibi yürür, ilçe ve telefon yazılmaz, hediye izni sorulmaz.
- `db/migrations/140_auctions.sql`: açık artırma (`app/agent/bidding.py`). İşlem kaydında `bid` adımı olan her ilan yayındayken teklif toplar: başlangıç fiyatı, en az artış ve süre ilanda yazar, son dakikada gelen teklif süreyi uzatır. Süre bitince en yüksek teklif kazanır, teklif yoksa iş "Satılmadı" diye kapanır, satıcı ilanı kaldırırsa teklifler düşer. Teklif veren numarasını doğrulamış olmalıdır; kazananın adını ve numarasını yalnız satıcı görür, kaybedenlerinki 30 gün sonra silinir. Teslim ve ödeme iki tarafın onayıyla tamamlanır; platform para tutmaz. Süresi dolanları site dakikada bir, gece görevi de ayrıca kapatır. 030 ve 031'i yeniden okur, `db/seed/actions.json` dosyasını okur, depo kökünden çalıştırılır; 139'dan sonra, ardından site yeniden başlatılır. Çalıştırılmazsa ilanlar eskisi gibi görünür, teklif alınmaz. Test: `tests/test_bidding_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/141_reverse_auction.sql`: ters ihale ve her işleme tür. Ters ihalede alan kişi tavan fiyatını yazar, verenler düşürerek teklif verir, süre bitince en düşük teklif kazanır; teklif gelmezse iş "Teklif gelmedi" diye kapanır. Açık artırmayla aynı kuralları kullanır, yönünü işlem kaydındaki `bid.best` söyler (`high`, `low`). Sohbette kurulan her yeni işlem de bir ürün ya da hizmet türüne bağlanır; eskiden önerilenler bu dosyayla işaretlenir. 140'ı da kurar (ayrıca çalıştırmak gerekmez), depo kökünden çalıştırılır, ardından site yeniden başlatılır. Çalıştırılmazsa ters ihale açılmaz. Test: `tests/test_bidding_db.py`, `tests/test_actionbuild.py`, `tests/ekran/test_acik_artirma.py`. Haber (`bidding.news`, göç istemez): teklif geldi, teklifin geçildi, kazandın, başkası kazandı, ilan kaldırıldı, sıra sende. Her zaman o anki durumdan kurulur, kişinin kendi yaptığı haber olmaz; görülen durum `bid_news_seen` olayıyla kaydedilir.
- Haberler (`app/news.py`, göç istemez): karşı tarafın yaptığı ve süresi gelen her iş iki tarafa da ana ekranda bir kez söylenir. Randevu ve kiralama (istek, onay, ret, iptal, saat değişikliği, kapora), sipariş (ödeme, kargo, iade, para iadesi), teklif, ilgi, mesaj, eşleşme adımı, plan cevabı, ekip ve bayi daveti, belge, satıcı ve işletme başvurusu kararı, havale, yorum. Ayrıca hatırlatır: yaklaşan randevu (bir gün ve iki saat kala; işletmeye günün özeti), süresi dolmak üzere olan istek, cevapsız kalıp düşen istek, biten ilan, sonucu sorulan iş, boşalan gün, izin isteği, aranacak müşteri. Hangi olayın haber olduğu ve cümlesi `db/seed/news.json` dosyasındadır; kod iş türü bilmez. Göçle yeni bir olay eklenip bu dosyaya yazılmazsa `tests/test_news_db.py` düşer. Görülen haber `news_seen` olayıyla kaydedilir; kayıtta yeni bir şey olursa yeniden söylenir. Test: `tests/test_news_db.py`, `tests/ekran/test_haberler.py`.
- `db/migrations/142_push.sql`: site kapalıyken bildirim (`app/push.py`, `app/web/static/sw.js`). Kişi haberlerin altındaki öneriden ya da Panelim > Bildirimler'den açar. Tarayıcının bildirim servisine (Google, Apple, Mozilla, Microsoft) yalnız boş bir dürtme gider; yazıyı cihaz kendi oturumuyla siteden alır. Aynı haber iki kez dürtmez, gece (23-08) yalnız bekletilemeyenler gider, çıkış yapılınca ya da izin kalkınca cihazın adresi silinir. Ayrı ayar istemez: anahtar `N3_HMAC_KEY`'den türetilir (değişirse herkes bildirimi yeniden açar). Sunucunun `fcm.googleapis.com`, `*.push.services.mozilla.com`, `web.push.apple.com`, `*.notify.windows.com` adreslerine çıkabilmesi gerekir. iPhone yalnız ana ekrana eklenen sitede izin verir. Aynı göç, fiyatı yazılmamış ürüne sipariş verilememesini de düzeltir. Çalıştırılmazsa bildirim önerilmez. Test: `tests/test_push_db.py`, `tests/ekran/test_haberler.py`.
- `db/migrations/143_bid_list.sql`: ilan sayfasında "3 teklif · 2 kişi" satırına basınca teklifler tek tek açılır: tutar, tavandan ya da başlangıçtan farkı, zamanı. İlan sahibi ayrıca hangi tekliflerin aynı kişiden geldiğini ve o kişinin burada tamamladığı iş sayısını görür; ad ve numara yine yalnız kazananınki, süre bitince. Teklif verme koşullarında bu yazar (koşul sürümü `b2`), eski koşulla verilmiş teklifte iş sayısı görünmez. Çalıştırılmazsa ayrıntı "henüz kurulmadı" der. Test: `tests/test_bidding_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/144_bid_fee.sql`: teklif ücreti, teklifte şart, kazananın görünmesi, cevapsız kalan ilan, seçmeli depozito. Ters ihaleye ve açık artırmaya teklif veren ilan başına bir kez `bid_fee` kalemini öder (kredi); kalem kapalı yüklenir, iki finans yöneticisi Yönetim > Fiyatlar'dan açana kadar teklif ücretsizdir, "ilk X ilan ücretsiz" yazılabilir. İlan kaldırılırsa ya da ilan sahibi cevap vermezse ücret döner. Süre bitince kaybedenler kazananın kısaltılmış adını, tutarını ve şartını görür (koşul sürümü `b3`; eski koşulla verilmiş teklifin adı görünmez). Taraflardan biri 3 gün içinde "görüştük" demezse iş "İlan sahibi cevap vermedi" diye kapanır, bir gün sonra hatırlatılır, sonraki ilanında kaç kez cevap vermediği yazar. Kazanan "beni aramadı" derse o da kayda geçer. İlan sahibi isterse `bid_deposit` kadar depozito ayırır ("Güvenceli ilan"): yalnız cevapsız kapanışta yanar, site teklif verenlere aynı tutarı eşit bölüp hediye kredi verir; öteki her durumda döner. Bu kalem de kapalı yüklenir. 140, 141 ya da 090 yeniden çalıştırılırsa bu da çalıştırılmalı. Test: `tests/test_bidding_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/145_next_bid.sql`: kazanan vazgeçerse ya da ulaşılamazsa ilan sahibi "Sıradakine sor" der; sıradaki en iyi teklifin sahibine kendi tutarıyla sorulur (süre işlem kaydında, `bid.next`), kabul ederse iş ona geçer, istemezse ya da süre dolarsa bir sonrakine sorulur. Kazanıp bırakmak kişinin sonraki tekliflerinde ilan sahibine görünür (koşul sürümü `b4`); ilan sahibinin "olmadı" sözüne kazanan 3 gün içinde itiraz edebilir. Depozito (`bid_deposit`) kişi başınadır: ilan sahibi kaç kişilik ayıracağını işlem kaydındaki seçeneklerden (`bid.places`) seçer, süre bitmeden ekleyebilir; önce teklif veren o kadar kişi güvencelidir, sonrakiler bunu görerek teklif verir; cevapsız kapanışta yalnız güvenceli teklif verenlerin payı yanar. 144 yeniden çalıştırılırsa bu da çalıştırılmalı. Test: `tests/test_bidding_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/146_owner_quits.sql`: teklif toplayan vazgeçerse. Kazanan belliyken işi kapatınca ("Ben vazgeçtim") teklif verenlerin ücreti döner ve hepsine haber gider; teklif aldıktan sonra vazgeçmek aynı roldeki sonraki ilanlarında teklif vermeden önce yazar. Yönetimin gizlediği ilan, kazananın bıraktığı iş ve "bu kişiyle olmadı" sayılmaz. Test: `tests/test_bidding_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/147_deal_talk.sql`: anlaşan iki taraf sitede yazışır, iş bu yazışmadan izlenir. 115'teki konuşma kazanan teklifte (`deal`) ve ilana ilgi bildirmede (`interest`) de vardır; numara gösterilmez, mesajda numara, e-posta ve bağlantı geçmez (`app/rooms` `leaks`). Gün, yer, tutar ve şart önerilir, öteki kabul edince geçerli olur (`deal_offer`, `deal_answer`; hangi koşullar: işlem kaydındaki `bid.agree`). Sıranın kimde olduğu yazışmadan çıkar (`core.deal_turn`), ilan sahibinin ilk mesajı "görüştük" yerine geçer. Susan tarafa hatırlatılır, sonra iş sonuçla kapanır (`core.deals_follow`, süreler `bid.follow`): hiç cevap vermeyen kazanan düşer ve sıradakine sorulabilir, tek taraf onayladıysa onun sözüyle (`one_word`), iki taraf da sustuysa kimse suçlanmadan (`no_word`). Randevu, sipariş ve ilgide WhatsApp düğmesi yalnız karşı tarafın hesabı yoksa kalır. 031'i de yeniler. Test: `tests/test_deal_talk_db.py`, `tests/ekran/test_acik_artirma.py`.
- `db/migrations/148_deal_fails.sql`: "olmadı" cevabı. Anlaşan iki taraftan biri konuşmada işin neden olmadığını seçer (sebepler, kusur ve cevap süresi işlem kaydındaki `bid.fail`), öteki "doğru", "öyle değil" ya da yeni gün der. Doğruysa iş o sebeple kapanır; sözler çelişirse iş sürer ya da anlaşmazlıkla kapatılır. Kusur yalnız karşı taraf kabul ettiyse ya da hiç yazmadıysa kayda geçer; koşulda anlaşamamak ve elde olmayan engel kimsenin kaydına geçmez. Uçlar: `POST /v1/talks/deal/{ref}/fail`, `/part`. 031'i de yeniler. Test: `tests/test_deal_fails_db.py`, `tests/ekran/test_acik_artirma.py`. Teklif ücreti: ilan sahibi yüzünden biten işte herkesinki, sözler çeliştiyse yalnız kazananınki döner.
- `db/migrations/149_deal_fee.sql`: işlem ücreti iki taraftan eşit (işlem kaydındaki `bid.share`, fiyat kalemi `match_fee`; kapalıyken yoktur). İlk sözden önce kredi ayrılır, iş tamamlanınca ikisinden de kesilir; kusursuz biterse döner, yarıda bırakan varsa yalnız ondan kesilir. Kural ilan yayınlanırken donar. Öteki teklif verenler için: kazanıp bırakanın teklifleri sırası gelenin tutarında sayılmaz, kazananla anlaşılan tutar sıradaki teklifin gerisine düşmez.
- `db/migrations/150_result_share.sql`: işlem ücreti her sonuç kaydına (056) bağlandı; randevu, kiralama ve siparişte yalnız işletme öder (fiyat kalemi `job_fee`; kapalıyken yoktur). Tutar onaylanırken görülür (`X-N3-Share`) ya da Kredim'deki kalıcı izinle sormadan ayrılır; iş gerçekleşince kesilir, gerçekleşmezse ve iadede döner. Karşı tarafın adımı ücret yüzünden durmaz. 149'dan sonra, site yeniden başlamadan önce yüklenir; 031'i kendisi yeniler.
- Hangi adımın çalıştırılmadığı `/yonetim` başında "Kurulum" bölümünde yazar (`app/setup_check.py`; yalnız sahip görür): her işlevin son tanımı veritabanındakiyle karşılaştırılır. Yalnız veri ekleyen bir adım buradan anlaşılmaz.
- `db/migrations/119_listing_find.sql`: cümleyle arama ve benzer kayıt önerisi, satır güvenliği altında da indeksi kullanır (`core.listing_find`, `core.listing_like`). Bir hesabın çok ürünü ötekileri aday listesinden düşürmez. Çalıştırılmazsa ikisi de eski, yavaş yoldan çalışır.
- `db/seed/place_offers.json`: rehberdeki işletmenin penceresinde gösterilen "bu türde sık sunulanlar" (`app/places/ask.py`). Veritabanına yüklenmez, göç istemez; yeni tür ya da kategori satır eklenerek gelir, uygulama yeniden başlayınca geçerli olur.
- `db/roles/create_api_login.sql`: uygulamanın bağlanacağı `n3_api` giriş rolü
- `db/roles/create_places_login.sql`: rehber yükleyicinin `n3_guide` giriş rolü (yalnız bekleme tabloları ve geçiş fonksiyonu)
- `db/roles/create_payments_login.sql`: ödeme bildirimi için `n3_pay` giriş rolü (yalnız ödeme sonucu, iade sonucu, fatura durumu)
- `app/` : Dilim 1 API iskeleti (aşağıda)
- `tests/`: birim ve uçtan uca testler

Durum: şema PG18.7 + pgvector üzerinde 8/8 duman testi geçti. Dilim 1 API iskeleti 21 testle doğrulandı.

## Kod yapısı

| Klasör | Ne yapar |
|---|---|
| `app/db` | Bağlantı havuzu. Her istek kendi işleminde `set_config('app.owner_id', ..., true)` yapar (RLS, PgBouncer uyumlu). Model çağrısı sırasında bağlantı havuza döner (`detached`); öncesinde `FOR UPDATE` ile kilitlenen iş satırı (`watch`) dönüşte yeniden kilitlenir, arada değiştiyse HTTP 409. |
| `app/cards` | CardEnvelope + 15 bileşen şeması, doğrulama, cevap doğrulama, çekirdek kartları (onay, kişi seçimi, esnaf kartı, karşılaştırma). |
| `app/llm` | Tek LLM katmanı. `fake` (internetsiz, kural tabanlı) ve `deepseek`. Her çağrı `llm_calls`'a yazılır; iletişim bilgisi maskelenir; özel nitelikli veri açık rıza olmadan kaydedilmez; rızalı veri modele yalnız `N3_LLM_TRANSFER_BASIS` aktarım dayanağı varsa gider (KVKK md.6 ve 9). |
| `app/tools` | Araç kaydı. Her aracın seviyesi (L0-L3) kodda sabit; L2+ telefon doğrulaması, L3 açık onay ister. Her çağrı `events`'e iz bırakır. |
| `app/agent` | Sohbet: her turda model kısa bir yanıt ve 1-2 soruluk küçük kart önerir (en çok 4 tur), sonra çekirdek özet/onay → rehberden kişi seçimi → magic link + wa.me → teklif → karşılaştırma. Niyet türüne göre yol (`journeys.py`; yollar işlem sözlüğünde, `app/actions.py`; metinler katalogda): hizmet, satış, alım, kiralama, randevu. Selam, sohbet ve vazgeçme cümlelerini model kurar, talep açılmaz; sabit metin yalnız model yanıt veremezse (Sözleşmeler 1.8). |
| `app/api` | HTTP uçları. |
| `app/places` | Yerel işletme rehberi (açık veri: Overture Maps Places). İş türü seçimi (`trades.py`; türlerin kendisi katalogda), metinden il/ilçe, ilçede az sonuç varsa il geneline genişleyen arama, aktarım betiği (`etl.py`). |
| `app/web` | Vekil arayüzü (`/`): "Ne halletmemi istersin?" → tek cümle (yazı veya ses) → iş kartı + plan + takip ve esnafın teklif sayfası (`/q/{token}` tarayıcıda). Düz HTML/CSS/JS, derleme adımı yok. Logo `static/logo.svg` (telefonda `logo-kisa.svg`), sekme ve telefon simgesi `simge.svg`, `simge-180.png`, `favicon.ico`; yazma kutusundaki adam `index.html` içinde, hali `data-mood` ile (`chat.js` `mood`). |

## Uçlar (Dilim 1)

| Uç | Açıklama |
|---|---|
| `POST /v1/session/guest` | Misafir oturumu. Gövde: `{"privacy_notice_ack": true, "notice_version": "v1"}`. httpOnly çerez döner. |
| `POST /v1/phone/start` | `{"phone": "05xx..."}` → SMS ile 6 haneli kod (yalnız +90 cep; IP, numara, hesap başına sınırlı) |
| `POST /v1/phone/verify` | `{"code": "123456"}` → `status: linked` (hesap doğrulandı, oturum 180 gün) veya `exists` (numara başka hesapta) |
| `POST /v1/session/login` · `/logout` · `/logout-others` | Numara + şifre (`remember`), iki aşamalıda `status: code` sonra `/v1/phone/verify`; çıkış önceki misafir oturumuna döner |
| `POST /v1/me/password` · `/v1/me/two-factor`, `GET /v1/me/devices`, `POST /v1/me/devices/{id}/logout` | Şifre belirle/değiştir, iki aşamalı giriş, cihazlarım |
| `GET`/`POST /v1/me/profile`, `GET /v1/me/requirements/{key}` | Bilgilerim (ad soyad, e-posta, il/ilçe, adresler, fatura); bir adımın (signup, order, payout…) eksik alanları |
| `POST /v1/phone/switch` | `exists` sonrası kullanıcı onayıyla o hesaba geçer. `{"merge": true}` (varsayılan) bu tarayıcıdaki misafir işlerini (talepler, geçmiş, hafıza, teklif bağlantıları, randevular) o hesaba taşır |
| `POST /v1/chat` | `{"message": "...", "intent_id": null}` → `{reply, card, suggestions, intent_id}`. Süren talebin `intent_id`'si verilirse mesaj o talebe ek bilgi olur. |
| `POST /v1/chat` · arama | "Sadece mavi renkli bmw 500000 e kadar" gibi bir cümlede iş açılmaz; `screen` içinde `results` bloğu döner (uyanlar sıralı, yakınlar nedeniyle). `after` + `drop`: ekrandaki listeyi kısa bir ekle daraltır. `start: true`: arama sayılmaz, iş açılır. |
| `POST /v1/search` | `{"q": "...", "drop": ["w1"]}` → `{reply, screen}`. Listeden bir ölçüt çıkarılınca aynı arama onsuz yapılır; model çağrılmaz, kayıt yazılmaz. |
| `POST /v1/cards/answer` | Kart cevabı → `{reply, card}`: sonraki soru, özet, sonra kişi seçimi |
| `POST /v1/intents/{id}/providers` | Rehberden seçilen kişiler (`contacts`) ve/veya listeden seçilen yerel işletmeler (`places`, düğüm kimlikleri), toplam en çok 5 → her biri için `wa.me` bağlantısı; sabit hatlı işletmede `tel` + kopyalanacak `link` (göndermeyi kullanıcı yapar) |
| `GET /` | Sohbet sayfası (mobil uyumlu) |
| `GET /q/{token}` | Esnafın teklif kartı (token'ı tüketmez). Tarayıcıdan açılınca sayfa, aksi halde JSON döner. |
| `POST /q/{token}` | Esnafın teklifi (tek kullanımlık, "doğrulanmamış" etiketli) |
| `GET /v1/intents/{id}/quotes` | Karşılaştırma kartı |
| `GET /v1/jobs/{id}/rooms` · `/rooms/{oda}` | İş sohbeti (038): odalar (son mesaj, okunmamış) ve bir odanın akışı; `POST .../messages`, `/contact`, `/report`, `/block`, `/nudge`, `/summary` |
| `POST /q/{token}/messages` · `/contact` · `/report` · `/block` | Karşı tarafın aynı odadaki eylemleri (hesapsız, bağlantıyla) |
| `GET /v1/jobs/{id}/match` | Kimlere soralım: platform kayıtları, yerel işletmeler (`local`), görünürlük, gelen ilgiler |
| `POST /v1/jobs/{id}/place` | İşin il/ilçesi `{"city": "Samsun", "district": "Terme"}` (yerel işletmeleri buna göre gösterir) |
| `GET /v1/places` | Konum seçici: 81 il; `?city=Samsun` ile tüm ilçeler (işletme sayısıyla); `&district=İlkadım` ile mahalle/köyler |
| `POST /v1/places/locate` | "Konumumu bul": `{"lat", "lon"}` → en yakın il/ilçe/mahalle. Koordinat saklanmaz. |
| `GET/POST /v1/jobs/{id}/booking` | İşletmenin randevu sayfası: kurulum (hizmetler + süre/fiyat, günler, saatler, ara, kapasite, konum), `publish` + `accept_terms` ile yayın |
| `POST /v1/jobs/{id}/booking` + `draft: true` · `/booking/discard` · `/booking/preview` | Yayındaki sayfada değişiklik önce taslağa yazılır (`constraints.booking_edit`); `GET .../booking` → `draft.changes` (canlıya göre değişenler, kalem kalem). `publish: true` taslağı canlıya geçirir, `discard` atar. `preview`: verilen kurulumdan müşterinin göreceği sayfa (yayındaki yoldan, hiçbir şey yazılmaz). Taslakta elle yazılmayan stok siparişlerle güncel kalır |
| `POST /v1/jobs/{id}/booking/renew` | Sayfanın yayın süresini uzatır (son 14 günde kalan süreye ekler); süresi bittiyse aynı adreste yeniden açar. Ücreti varsa `expected_kurus` |
| `POST /v1/jobs/{id}/booking/off` · `/convert` | Sayfayı yayından kaldırır · talep olarak açılmış "randevu vereceğim" işini randevu sayfasına çevirir |
| `GET /v1/listings/{id}/slots?services=A\|B&day=` | Müsaitlik (oturumsuz): seçilen hizmetlerin süresine göre günler ve saatler; kim aldığı görünmez |
| `POST /v1/listings/{id}/book` | Randevu isteği (`create_hold`, L2): ad + numara yalnız işletmeye; saat en çok 24 saat tutulur |
| `POST /v1/bookings/{id}/decide` · `/cancel`, `GET /v1/bookings` | İşletme onaylar (`confirm_booking`, L3) / reddeder; iki taraf iptal eder; randevularım |
| `GET /v1/bookings/{id}/slots` · `POST /v1/bookings/{id}/move` | Saat değiştirme: işletmeninki hemen geçer, müşterininki yeni bir istektir, onaylanana kadar eski randevu durur |
| `GET /v1/bookings/{id}/takvim.ics` | Onaylı randevuyu takvime ekleme (bir gün ve iki saat önce hatırlatır) |
| `GET /v1/calendar?start=&end=&listing_id=` · `POST /v1/calendar` | İşletmenin takvimi ve özet sayılar · elle randevu (`add_booking`, L1) |
| `POST /v1/calendar/link` · `GET /takvim/{anahtar}.ics` | Takvim bağlantısı aç / kapat; adres bir kez gösterilir, müşterinin numarası hiç yoktur |
| `GET /v1/jobs` | Süren işler (vekil görünümü): başlık, durum cümlesi, ilerleme, bağlantı ve teklif sayıları; `done`: son 60 günde sonuçlananlar (sonucun sözlükteki adıyla, kaydı silinenler hariç); `viewer.verified`: misafir mi (arayüz giriş / kayıt düğmelerini her ekranda gösterir); `starts`: ana ekrandaki "Ne yapalım?" fiilleri (işlem sözlüğünden, sohbetten açılan talep yolları) ve örnek cümleler (`chat_hints.json`) |
| `GET /v1/jobs/{id}` | İş kartı: bilinenler, çekirdeğin kurduğu plan adımları, bekleyen kart; `equation`: işin denklemi (rol, tür, işlem ve olası sonuçlar; adlar sözlüklerden gelir). Sonuçlanmış iş salt okunur döner: `closed: true`, `result` (sonucun sözlükteki adı, tarih), `equation.result`; kart ve plan yok. Sonuçsuz kapanan ya da kaydı silinen iş 404; `work`: sohbet silinince iş durur mu, `talk_erased`: sohbeti silinmiş mi |
| `POST /v1/jobs/{id}/edit` | Onaylanmış (yayındaki) işin bilgilerini düzenleme kartı: aynı sorular, verilen cevaplar seçili gelir (en çok 5 soru, kalanı sonraki kartta). Cevabı `/v1/cards/answer` alır; iş, yayındaki kayıt ve henüz cevaplanmamış teklif bağlantıları güncellenir. Aşama, gelen teklifler, adres, bitiş tarihi ve ücret değişmez. Teklif seçildiyse 409 |
| `GET /v1/jobs?archived=true` | Arşiv: 48 saattir (`N3_DRAFT_TTL_HOURS`) dokunulmayan, özeti onaylanmamış taslaklar. Silinmez. |
| `POST /v1/chat` · başka işlem | Süren işin sohbetinde (`intent_id`) başka bir iş istenirse ayrı iş açılır ve yanıtta `spawned: [{intent_id, title, existing?}]` döner; süren iş değişmez. `parent`: "Başka bir işlem başlat" ile açılan yeni işin nereden başladığı. `GET /v1/jobs/{id}` bağı `children` (başlık, durum, sonuç) ve `parent` olarak verir. Test: `tests/test_flows_db.py` |
| `POST /v1/jobs/{id}/restore` | Arşivdeki taslağı süren işlere geri alır |
| `POST /v1/me/memories/{id}` | Hafıza önerisine karar: `{"accept": true}` hatırla, `false` bir daha önerme |
| `GET /v1/me/tools` | Sol kenardaki Araçlar: rolün sayfası ("Sayfam") ve verisi olan işletme araçları (müşteri defteri, stok, defter …), adres, tek satır durum ve bekleyen sayısıyla (`badge`). Panelle aynı kural; bozuk bir araç özeti listeyi düşürmez `more`: henüz kaydı olmayan ama sayfaya uyan araçlar, ne işe yaradıklarıyla |
| `GET /v1/roles/{key}` | Sağdaki Rol sekmesi: o rolün sayfası, yaptıkları, hatırlananlar, hızlı işleri, araçları (`tools`, `more`), mesleği ve belgeleri |
| `GET /is/{id}` | İş sayfası (yol tabanlı adres). Yayındaki bir kayıtsa başlık ve özet Open Graph etiketi olarak sunucuda yazılır (WhatsApp önizlemesi). Eski `#is-<id>` adresleri kendiliğinden çevrilir. |
| `GET`/`POST /v1/me/seller` | Satıcı bilgim: unvan, vergi, telefon, adres, IBAN; doğrulama durumu |
| `POST /v1/jobs/{id}/order` | Ürün ilanından siparişi aç, ayarla, kapat: adet, teslim şekli ve ücreti, kargoya verme süresi |
| `POST /v1/orders/{id}` | Sipariş adımları: onay, ret, ödeme, kargo, teslim, iptal, iade |
| `GET /v1/listings/{id}/seller` | Sipariş adımında gösterilen satıcı bilgisi (oturumsuz, saklanmaz; IBAN yok) |
| `POST /v1/admin/sellers/{id}` | Güven yöneticisi: satıcı bilgisini doğrula, reddet, geri al |
| `GET /v1/listings/{id}` | Yayındaki kaydın herkese açık yüzü (oturum gerekmez; kimlik ve iletişim yok) |

## Sunucuda çalıştırma

```bash
# 1) Kodu al
cd /home/cesitliilanlar.com
git clone https://github.com/cesitli/n3.git   # ilk kez; sonra: cd n3 && git pull
cd n3

# 2) Uygulama rolü (bir kez). Şifreyi kendiniz seçin.
sudo -u postgres psql -p 5436 -d n3_dev -v api_password='GUCLU_SIFRE' -f db/roles/create_api_login.sql

# 3) Python ortamı
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'

# 4) Ayarlar
cp .env.example .env
nano .env     # N3_DATABASE_URL içindeki şifre, N3_HMAC_KEY vb.

# 5) Çalıştır (yalnızca yerelden erişilir)
uvicorn app.main:app --host 127.0.0.1 --port 8000
# Deneme: curl http://127.0.0.1:8000/health   ->  {"ok":true,"llm":"deepseek","version":"60eb962"}
```

### Yük artınca: birden çok işçi

Tek uvicorn işçisi yerelde yaklaşık 300 istek/sn veriyor. Daha fazlası için işçi sayısını artırın; önce paylaşımlı
hız sınırını açın, yoksa OTP dahil bütün sınırlar işçi sayısı kadar gevşer:
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/053_rate_limits.sql
# .env:  N3_RATE_BACKEND=db   N3_DB_POOL_MAX=20
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 4    # proxy-headers varsayılan açık (127.0.0.1)
```
Her işçinin kendi havuzu vardır: işçi sayısı × `N3_DB_POOL_MAX`, PostgreSQL `max_connections` değerinin
(ya da arada PgBouncer varsa onun havuzunun) altında kalmalı. Model çağrısı sırasında bağlantı havuza döndüğü için
(`app/db/pool.py`, `detached`) işçi başına 10-20 bağlantı yeter.

**Her `git pull` sonrası süreci yeniden başlatın** (`sudo systemctl restart n3`). Sayfa dosyaları (JS/CSS)
diskten anında yenilenir ama Python uçları ancak yeniden başlatınca gelir; aksi halde yeni sayfa eski sunucuda
olmayan bir uca gider ve "Bu adım şu an açılamadı" (eskiden "Not Found") görünür. Kontrol:
`curl -s http://127.0.0.1:8000/health` içindeki `version`, `git rev-parse --short HEAD` ile aynı olmalı.

**Yeni migration'ları pull'dan sonra uygulayın.** Panelim her bölümü ayrı okur: bir bölüm hata verirse (çoğunlukla
kurulmamış bir migration) o bölüm görünmez, panelin üstünde "Panelin bazı bölümleri şu an gösterilemiyor" yazar ve
`/v1/me` yanıtındaki `unavailable` listesi bölümün adını verir (`results` → 056, `credit` → 055). Ayrıntı günlükte:
`journalctl -u n3 | grep "panel bolumu gosterilemedi"`.

### Yerel işletmeleri doldurma (Overture Maps)

Platformda henüz kayıt yokken "Platformda uygun kişiler" bloğu, talebin il/ilçesindeki gerçek işletmeleri
(Overture Maps açık verisi) gösterir ve "Bunlara teklif bağlantısı hazırla" ile seçilenlere magic link hazırlar.

Kurulum tek komuttur, bir kez çalıştırılır (`git pull`dan sonra):
```bash
cd /home/cesitliilanlar.com/n3 && scripts/rehber_kur.sh
```
Betik `100` ve `101`i yükler, dar yetkili `n3_guide` rolünü açıp `.env`e yazar, tüm Türkiye'yi doldurur ve her gece 04:20'de
yeni sürüm denetimini açar (`/etc/cron.d/n3-rehber`, günlük `/var/log/n3-rehber.log`). Sonrasında elle iş yoktur: Overture her
ay yeni sürüm çıkarır, `python -m app.places.load` onu görünce yükler, sürüm aynıysa hiçbir şey yapmadan çıkar.

- **Ara dosya yok:** satırlar kaynaktan okundukça veritabanındaki bekleme tablosuna yazılır, `/tmp` kullanılmaz.
- **Tek seferde geçiş:** hepsi gelene kadar eski rehber kullanımdadır; yarıda kalırsa değişmez. Artık olmayan işletme arşivlenir.
  Rehberin yarısından çoğunu arşivleyecek veri reddedilir (bilerek yapılıyorsa `--kucult`).
- **Ölçülen (1,7 milyon işletme):** ilk yükleme yaklaşık 5, yenileme 7 dakika; görev 0,75 GB bellek kullanır; veritabanı ilk
  yüklemede yaklaşık 1,5 GB, ilk yenilemede 1,1 GB daha büyür (sonraki yenilemeler aynı yeri kullanır); yenileme sırasında geçici olarak 2,1 GB ister.
  Başlamadan diskte 8 GB, bellekte 1,5 GB boş yer aranır, yoksa başlamaz.
- Hangi kategorilerin alınacağı bir listede yazmaz: `db/seed/rules/overture_yerler.json`daki dallar (sağlık, inanç, resmî
  daire, doğal yer gibi) dışında hepsi alınır. Uygulama il/ilçe listesini 10 dakika önbellekte tutar.

Yalnız bir ili elle, dosyadan yüklemek gerekirse (olağan yol değil; `sudo -u postgres` dosyayı okuyabilmelidir):
```bash
D=$(mktemp -d -p "$HOME") && chmod 755 "$D" &&
python -m app.places.etl --il Samsun --csv "$D/isletmeler.csv" && chmod 644 "$D/isletmeler.csv" &&
sudo -u postgres psql -p 5436 -d n3_dev -v csv="$D/isletmeler.csv" -f db/places/load_overture.sql && rm -r "$D"
```

### Veri tohumları (049)

Dış kaynaklardan gelen sözlükler (kooperatif türleri, otomobil marka/model, telefon markaları, MYK yeterlilikleri,
GS1 GPC ürün ağacı) paket dosyalarıdır:
`db/seed/sources/*.json`. Hepsi tek migration'la yüklenir; yeni bir kaynak yalnız yeni bir paket dosyasıdır.
```bash
cd /home/cesitliilanlar.com/n3 && . .venv/bin/activate
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/049_seeds.sql     # bütün paketler (tekrar çalıştırılabilir)
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/050_seed_use.sql  # rolde belge, türde ürün sınıfı
# Paketleri yenilemek (internet gerekir):
pip install -e '.[etl]'                      # openpyxl (TSB Excel'i için)
python -m app.seeds.tsb --latest             # TSB kasko listesinin son ayı -> db/seed/sources/tsb_otomobil.json
python -m app.seeds.wikidata                 # Wikidata telefon markaları -> db/seed/sources/wikidata_telefon.json
python -m app.seeds.myk                      # MYK ulusal yeterlilikleri -> db/seed/sources/myk_yeterlilik.json
python -m app.seeds.gpc                      # GS1 GPC son yayını -> db/seed/sources/gpc_urun_agaci.json
python -m app.seeds.tuik                     # TÜİK CPA 2.2 (siniflama.tuik.gov.tr) -> db/seed/sources/tuik_cpa.json
python -m app.seeds.tuik --hepsi             # TÜİK'in diğer bütün sınıflamaları (50 liste) -> db/seed/sources/tuik_<şema>.json
python -m app.seeds.tuik --sema nace isco    # yalnız bu sınıflamalar
python -m app.seeds.detsis --deneme          # DETSİS (yalnız Türkiye'den açılır): ilk birkaç istek, ham cevaplar kesif/'e
python -m app.seeds.detsis                   # DETSİS ana kurumları -> db/seed/sources/detsis_kurumlar.json
python -m app.seeds.detsis --dosya detsis_ham.json   # aynısı, tarayıcıda toplanan cevaplardan (aşağıya bakın)
python -m app.seeds.kesif detsis             # site yapısını kaydeder -> kesif/detsis.tar.gz
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/049_seeds.sql
```
GPC'nin yeni yayınında Türkçesi olmayan bir ad gelirse üretici durur ve adları listeler: önce
`db/seed/rules/gpc_tr.tsv`'ye (ingilizce<TAB>türkçe) eklenir. DETSİS (kurum kodları) ve TÜİK (CPA) sunucuları
yurt dışı bağlantıya cevap vermiyordu; TÜİK'in yeni sınıflama sitesi (siniflama.tuik.gov.tr) açık: `app.seeds.tuik`
resmî Türkçe CPA 2.2'yi (5.824 sınıf, 6 düzey) tek istekte alır ve paket açık yüklenir. Ürün sınıfı önerisi her
sınıflamanın kendi en alt iki düzeyinden aday çıkarır. Aynı sunucudaki diğer bütün sınıflamaların en güncel
sürümü de (faaliyet NACE altılı 2026, meslek ISCO-08, eğitim ISCED, sağlık ICD-10/11 ve ICF, dış ticaret GTİP 2026,
SITC, BEC, ürün CPC/PRODTR/TAORBA, amaç COICOP/COFOG, bölge İBBS ve ülke kodları, çevre EWC/CEPA, kamu sektörü
2026/2, bütçe sınıflandırmaları, Locarno...; 50 liste, ~110 bin kayıt) `classification` türüyle, hiyerarşisiyle
(düzey ve üst kod) resmî yüklenir. Hangi listenin alındığı ve şema adı `db/seed/rules/tuik_siniflamalar.json`'dadır;
yeni liste ya da sürüm yalnız oraya yazılır. Kod -> ad ve yol `core.classification_lookup('nace', '43.34')`, adla
arama `core.classification_search('isco', 'aşçı')` (050). Kurumu açan rozette (belediye, kamu kurumu) güven
yöneticisi kurum adının kamu sektörü listesindeki karşılığını da görür. DETSİS'in sitesi yalnız Türkiye'den açılır: `app.seeds.detsis`
sitenin kendi sayfalarının kullandığı açık servisten ana kurumları (varsayılan 4 düzey) DETSİS numarası, üst birim,
statü ve hiyerarşiyle alır (`public_body`, resmî). Servis (`yetkiliapi.detsis.gov.tr`) yurt dışı sunucuya da
bağlantı açmaz; o zaman `app/seeds/detsis_tarayici.js` Türkiye'den www.detsis.gov.tr açıkken tarayıcı konsoluna
(F12 › Console) yapıştırılır, aynı gezintiyi yapıp `detsis_ham.json` indirir; üretici `--dosya` ile o dosyadan
aynı paketi yazar (servise gitmez). Kurum DETSİS rozeti isteyince güven yöneticisi numaranın resmî
kayıttaki adını görür (050 `core.public_body_lookup`); onay yine yöneticinindir.
Resmî olmayan paketler (TSB'den kuralla çıkarılan model adları, Wikidata, GPC'nin Türkçe adları) önerilen yüklenir ve `/yonetim` ›
Veri tohumları'nda "… kaydı aç" denene kadar hiçbir yerde görünmez. Kaynak tamamen kapatılabilir; kapatılan
kaynak sonraki yüklemelerde atlanır. Uygulamayı yeniden başlatmak gerekmez: seçenekler her istekte okunur.

### Randevu sayfası (işletmeler)

"Kuaför salonum için randevu vereceğim" gibi cümleler talep olarak açılmaz: çekirdek bunu **randevu sayfası** işine
çevirir (rakip işletme listesi gösterilmez). Kurulum için bir kez:
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/005_bookings.sql && sudo systemctl restart n3
```
Daha önce talep olarak açılmış böyle bir işin sayfasında "Evet, randevu sayfası kur" düğmesi çıkar.

### Katalog: kullanımla büyüyen türler (veritabanında)

Ürün, hizmet ve işletme türleri sabit bir liste değildir. Her tür `core.nodes` içinde sahipsiz bir `type`
düğümüdür; üst kategoriler de türdür (`parents`, birden çok üst olabilir). Yol metinleri (`journey`) ve kategori
adları (`place_category`) da katalogdadır. Kod yalnız akışları (teklif, randevu, ilan) ve kuralları bilir.

- Cümle bilinen bir türe uyuyorsa hazır bilgi kullanılır (model çağrılmaz).
- Uymuyorsa model türü **o anda** kurar (ad, üst kategori, kökler, yerel işletme kategorisi, işletme ise hazır
  hizmetler). Çekirdek denetler: üst kategori yalnız var olanlardan, işletme kategorisi yalnız rehberde bulunanlardan seçilir, özel nitelikli
  alan (sağlık vb.) tür olarak açılmaz, kullanıcı başına günde en çok 20 yeni tür. Tür o işte hemen çalışır.
- Benzer adlı tür zaten varsa yenisi açılmaz, o kullanılır. 5 farklı kullanıcının kullandığı yeni tür
  kendiliğinden ortak listeye geçer (`tier`: `seed` → tohum, `emerging` → yeni, `shared` → ortak).
- Senin onayın gerekmez; istemediğin türü arşivlersin.

Kurulum (depo klasöründen, 006'dan sonra bir kez; tekrar çalıştırılabilir):
```bash
cd /home/cesitliilanlar.com/n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/009_types.sql && sudo systemctl restart n3
journalctl -u n3 -n 50 | grep katalog      # "katalog: db (50 tür, 10 işletme türü)" görünmeli
```
Bakım:
```bash
PSQL="sudo -u postgres psql -p 5436 -d n3_dev"
$PSQL -c "SELECT key, label, tier, users, parents, overture FROM core.catalog_types LIMIT 50"   # yeniler önce
$PSQL -c "SELECT core.catalog_archive('type', 'istenmeyen_tur')"                                 # kaldır
# Düzenle (tüm nitelikleri verin; örnek: yeni bir hazır hizmet eklemek)
$PSQL -c "SELECT core.catalog_put('type', 'berber', (SELECT attributes FROM core.nodes WHERE owner_id IS NULL AND kind='type' AND name='berber') || '{\"label\": \"Berber salonu\"}')"
```
Türün işletme kategorisi yazılı değilse ilk gerektiğinde model, rehberde gerçekten bulunan kategorilerden seçer ve tür kaydına
yazar (tür başına tek çağrı, `llm_calls.purpose = type_places`; "uyan yok" da yazılır). Yanlış seçimi silmek yeniden sordurur:
`$PSQL -c "UPDATE core.nodes SET attributes = attributes - 'overture' - 'search_label' WHERE owner_id IS NULL AND kind = 'type' AND name = 'otomobil'"`. 009 yüklenmemişse uygulama `db/seed/catalog.json` tohumuyla çalışır; yeni tür
kurulamaz ama akış bozulmaz.

#### Seçenekler kullanımla büyür (010)

Kartta seçilen seçenek işin türüne yazılır (alan = kart sorusunun id'si, ör. `marka`; değer yazımdan bağımsız:
"iPhone 13" = "iphone13"). Model sonraki kartı kurarken o türde en sık seçilen değerleri görür ve önce onları
sunar; bağlı alanlarda (marka → model) yalnız kullanıcının üst cevabına uyanlar gelir.
- Bir değer en az 2 farklı kullanıcı seçince görünür; kullanıcının kendi yazdığı ("Diğer") değer 3 kullanıcıda.
- Özel nitelikli işler, serbest metin, telefon/e-posta gibi bilgi içeren değerler yazılmaz; kimin seçtiği okunmaz.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/010_type_options.sql && sudo systemctl restart n3
$PSQL -c "SELECT * FROM core.type_options('telefon')"        # türün görünen seçenekleri
$PSQL -c "DELETE FROM core.type_values v USING core.nodes t WHERE t.id = v.type_id AND t.name = 'telefon' AND v.field = 'model' AND v.k = 'istenmeyen'"   # bir değeri sil
```
010 yüklenmemişse akış bozulmaz; yalnız seçenekler birikmez.

#### Ekip ve kaynaklar (011)

İşletme sayfasında randevu açıkken "Ekip ve kaynaklar" eklenebilir: usta, uzman, saha, oda, araç… Her birinin
adı, görevi/uzmanlığı, verdiği hizmetler ve (isteğe bağlı) kendi günleri ve saatleri olur. Müşteri hizmeti seçince
yalnız o işi yapanlar çıkar; "Farketmez" derse o saatte boş olan ilk kişi atanır. Her kaynak aynı anda tek randevu
alır; kaynak varsa sayfanın "kapasite" ayarı kullanılmaz. Çakışmayı veritabanı denetler (`core.request_booking`).
Yalnız görünen ad tutulur (telefon, e-posta, fotoğraf yok).
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/011_booking_resources.sql && sudo systemctl restart n3
```
011 yüklenmeden de sayfalar çalışır; yalnız kişi seçerek randevu istenemez.

#### Stok ve sipariş isteği (012)

Sayfada "Sipariş verilebilsin" açıkken her kaleme (seçenekliyse her seçeneğe) stok yazılabilir; boşsa sınırsız.
Teslim şekilleri: gelip alma, adrese teslim, kargo (ücretini işletme yazar). Müşteri adet ve teslim şekli seçip
sipariş İSTEĞİ bırakır; bekleyen istek en çok 24 saat adet tutar, işletme onaylayınca stoktan düşer, onaylı sipariş
iptal olursa geri gelir. Fiyat ve toplam veritabanında sayfanın kendi listesinden hesaplanır. Platform ödeme almaz;
ödeme taraflar arasında (telefon/WhatsApp) konuşulur. Teslimat adresi 113 ile sorulur.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/012_orders.sql && sudo systemctl restart n3
```

#### Siparişte teslimat adresi (113)

Adrese teslim ve kargoda alıcıdan açık adres, il ve ilçe istenir; gelip almada sorulmaz. İşletme onaydan önce yalnız il
ve ilçeyi görür, onaylayınca "Teslimat adresini göster" ile adresin tamamını açar.
```bash
pip install -e .    # cryptography eklendi
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/113_order_address.sql && sudo systemctl restart n3
```
- Anahtar: `.env` içine `N3_SEAL_KEY` (en az 32 karakter) yazmanız önerilir: `python -c "import secrets; print(secrets.token_hex(32))"`.
  Yazılmamışsa `N3_HMAC_KEY`'den türetilir. Anahtar sonradan değiştirilirse eski adresler okunamaz; yedeğini saklayın.
- Süre (114): onaylanan siparişin adresi `N3_ORDER_ADDRESS_KEEP_DAYS=3653` gün (10 yıl). Onaylanmadan biten istekte hemen silinir.
  Silmeyi gece görevi yapar (`python -m app.privacy.retention`, aşağıda); görev kurulu değilse adresler silinmez.

#### Ürünü sohbetten satın alma (114)

Alıcı "Siyah M beden tişört istiyorum" yazar; tek eşleşmede satın alma kartı açılır (ürün, seçilen beden ve renk, kargo dahil
toplam, adres) ve ödeme aynı kartta yapılır. Aynı kart ilanın kendi sayfasında da vardır. Ödeme `/yonetim`'de kayıtlı olan
mevcut sanal POS'tan geçer, ayrı anahtar istemez. Ödeme bildirimi gelince sipariş kesinleşir; satıcı kargo takip numarasını
yazar, iptal ve iadede para karta kendiliğinden döner (kredi işçisi yapar, aşağıda; `app/credit/worker.py`).
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/114_seller_orders.sql && sudo systemctl restart n3
```
- Satıcı: ilanın iş sayfasında "Satışa aç" ve "Satıcı bilgim" (unvan, vergi numarası, telefon, adres). Güven yöneticisi
  `/yonetim` ekranında doğrulayınca ilan satışa açılır; bilgi değişirse eskisi geçerli kalır, yenisi onay bekler.
- Vergi numarası `app/legal/sirket.json`'daki şirketinkiyle aynı olan satıcı bugünkü POS'la satar. Başka satıcı için ödeme
  kuruluşunun pazaryeri hizmeti gerekir; açılana kadar ilanında kartla satış açılmaz, nedeni satıcıya yazar.
- Eksik: alıcıya ürün faturasını satıcı kendisi keser; satıcı bilgisinin yıllık yeniden doğrulanması elle yapılır.

#### Siparişin içinden yazışma (115)

Siparişin, randevunun ve kiralamanın iki tarafı "Mesaj yaz" ile o kaydın içinden yazışır; yeni mesaj Panelim'de uyarı olarak
çıkar. Konuşma, kayıt sonuçlandıktan 30 gün sonrasına kadar açıktır; `N3_CLOSED_JOB_RETENTION_DAYS` dolunca gece görevi siler.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/115_work_rooms.sql && sudo systemctl restart n3
```

#### Tedarikçi kataloğu (116)

Satıcı bayisi olduğu tedarikçinin ürün bağlantısını (XML) sohbete yapıştırır; kategori, fiyat kuralı ve teslimi seçer, örnek
fiyatları görüp bir kez onaylar. Ürünler onun ilanı olur, stok ve fiyat saatte bir yenilenir (`app/supply`).
Sipariş ödenince satıcı "Tedarikçiye ilet" ile hazır bilgiyi tedarikçinin paneline girer.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/116_supply_catalog.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/117_supply_types.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/118_supply_sources.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/119_listing_find.sql
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/120_supply_texts.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/121_supply_send.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/122_supply_sweep.sql && sudo systemctl restart n3
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/123_listing_speed.sql   # birkaç dakika sürebilir, site açık kalır
# crontab: */10 * * * * cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.supply.worker >> $HOME/n3-supply.log 2>&1
```
- Kayıt dosyası `$HOME/n3-supply.log`: istek adresleri (bayi anahtarı taşır) yazılmaz. Tek ürünün hatası o ürünü bekletir, 25'ten çoğu görevi durdurur; nedeni dosyadadır.
- Siparişi siteden iletmek için satıcı katalog kartında iki anahtar yapıştırır: tedarikçinin API anahtarı ve kargo hizmetinin API anahtarı. Fiyat ve kargo takibi aynı zamanlı görevle sorulur. Yeni tedarikçi ya da kargo hizmeti `db/seed/supply_services.json` içine yazılır; konuştuğu dil yeniyse `app/supply/gates.py` içine bir sınıf eklenir. Denemeler taklit hizmetle çalışır (`tests/sahte_hizmet.py`), gerçek sipariş açılmaz.
- Bir kataloğun sırası en çok 18 dakika sürer, sonra bırakılır ve kaldığı yerden yeniden alınır. 122'den önce başlayıp takılmış temizlikler şununla durdurulur (yayındaki ürünlere dokunmaz):
  `sudo -u postgres psql -p 5436 -d n3_dev -c "SELECT count(pg_cancel_backend(pid)) FROM pg_stat_activity WHERE state = 'active' AND query LIKE 'SELECT core.supply_photos_sweep%' AND now() - query_start > interval '2 minutes'"`
- Görev kurulmazsa katalog ilk yayında dolar ama yenilenmez ve 24 saat sonra ürünler satıştan kalkar.
- Bağlantı `N3_SEAL_KEY` ile şifreli durur; bu anahtar değişirse satıcı bağlantısını yeniden yapıştırır.
- Bir katalogda en çok `N3_SUPPLY_MAX_ITEMS` ürün yayında olur (varsayılan 20.000). Resimler veritabanında durur: ürün
  başına 0,3-0,5 MB; 15 bin üründe 4-7 GB yer ayrılır. İlk yayın parça parça ilerler, ürünler hazır oldukça satışa çıkar. Yeni bir dosya biçimi `db/seed/feed_fields.json`'a alan
  adı eklenerek tanınır.
- Özgün metin: aynı görev yayındaki her ürüne bir kez metin yazdırır (10 ürün iki çağrı, aynı anda dört parti), satıcı kartta
  örnekleri görüp hepsini bir kez onaylar. Satıcı başına günlük sınır `N3_SUPPLY_TEXT_DAILY_LLM_CALLS` (5000; 0 kapatır).
  15 bin ürün yaklaşık 3.000 çağrı ve 2,5-5 dolardır. Yasak sözcükler `db/seed/feed_fields.json` `text_never` içindedir.
- Bilgisi az ürün: tedarikçi ad dışında bir şey yazmadıysa ya da metin kısa kaldıysa aynı görev ürünün ilk 3 fotoğrafına bakar
  (ürün başına bir çağrı; fotoğraf, ad ve kategori modele gider). Açıkça görünen renk, parça ve üzerinde okunan ölçü kaynağa eklenir,
  metin aynı denetimden geçer ve satıcı onaylar. Fotoğraf adla uyuşmuyorsa ürün kapalı kalır. Sınır `N3_SUPPLY_LOOK_DAILY_LLM_CALLS`
  (8000; 0 kapatır); 5.500 ürün 3-6 dolardır. Fotoğraftan yazılan metin, ancak satıcı onları bir kez onayladıktan sonra kendiliğinden yayına girer.
- Eksik: siparişin tedarikçiye kendiliğinden iletilmesi, seçenek başına ayrı stok, aynı ürünün satıcılarıyla tek satırda
  görünmesi (13.19 j) ve ürünün ikinci satıcısı ya da yorumuyla Google'a açılması (13.19 f; kendi metniyle açılır). Katalog yayın ücreti (7.20) için fiyat açılmadı, ücretsizdir.

#### Doğrulanmış yorumlar (013)

Yorumu yalnız işletmenin onayladığı ve saati geçmiş randevunun ya da teslim edilmiş siparişin müşterisi bırakır:
iş başına bir kez, 30 gün içinde, puan (1-5) ve en çok 200 karakterlik not. Panelde "★ Puan ver" olarak çıkar.
Sayfada yazanın kimliği görünmez ("Doğrulanmış müşteri · sipariş"). İşletme yorumu silemez, bir kez yanıt yazar;
yazan kendi yorumunu kaldırabilir. Model yorum üretmez, özetlemez, puan vermez.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/013_reviews.sql && sudo systemctl restart n3
```

#### Kiralama (014)

Sayfada "Gün seçip kiralayabilsin" açılınca her kalemin yanına kiralık adedi yazılır (fiyat günlüktür).
Müşteri kalemi, ilk ve son günü seçer; aynı günlere en çok adet kadar kiralama tutulur (bekleyen + onaylı),
işletme onaylar. Kiralama saat randevularını kapatmaz. En çok 30 gün; toplam yalnız "günlük fiyat × gün".
Ödeme ve teslim platform dışında konuşulur.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/014_rentals.sql && sudo systemctl restart n3
```

#### Müşteri defteri (018)

Panelim'de "Müşteri defteri" (`/musteriler`): müşteri başına iş sayısı, son ve sıradaki ziyaret, yazdığın
fiyatlarla tutar; not, etiket, takip ("bugün / yarın / 7 gün sonra ara"). Takip günü gelince Panelim'de uyarı
çıkar; asistana "Bugün kimi aramalıyım?" ya da "Zeynep'e not: boyada hassas, 30 gün sonra ara" denebilir
(yazma, onay kartıyla). Toplu mesaj yok.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/018_crm.sql && sudo systemctl restart n3
```

#### Platform yönetimi (017)

`/yonetim` yalnız yöneticilere açılır; her bölüm yöneticinin alanına göre gelir (güven ve güvenlik, katalog,
maliyet, denetim). İlk yönetici yalnız veritabanından eklenir:
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/017_admin.sql
sudo -u postgres psql -p 5436 -d n3_dev -c "SELECT core.admin_grant('<kişi node id>', '{trust,catalog,finance,owner}')"
```
Kişi kimliği: o kişi numarasını doğruladıktan sonra `/yonetim` sayfasını açınca "Hesap kimliğin" olarak görür.
Kaldırma ve itiraz kararlarının gerekçesi zorunludur ve içerik sahibine gösterilir; itirazı, kaldıran yönetici
inceleyemez. Bir kişinin tüm sayfalarını kaldırmak iki ayrı yöneticinin onayıyla çalışır.

#### Ekip ve yetkiler (016)

Yayındaki işletme sayfasının altında "Ekip ve yetkiler": sahip kişi davet eder (yönetici, çalışan, muhasebeci),
izinleri hazır gelir, istenirse değiştirilir. Davet bağlantısı (`/davet/...`) 7 gün geçerli ve tek kişilik;
açan kişi numarasını doğrulayıp katılır, Panelim'de "Çalıştığın işletmeler" altında işletmeyi açar (`/ekip/...`).
Çalışan ekipteki bir kişiye bağlanırsa yalnız onun randevularını görür. Muhasebeci yalnız görür, erişimi süreli.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/016_members.sql && sudo systemctl restart n3
```

### Telefon doğrulaması (SMS)

L2 adımlar (teklif bağlantısı, randevu isteği) doğrulanmış telefon ister. Doğrulanmamış kullanıcı böyle bir
adımda `403` + `X-N3-Need: phone` alır; sayfa doğrulama penceresini açar, kod doğrulanınca isteği kendisi yineler.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/007_phone_verify.sql
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/008_merge_guest.sql
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/028_password_login.sql
# .env: önce deneme  ->  N3_SMS_PROVIDER=console   (kod: journalctl -u n3 -f | grep n3.sms)
#       sonra canlı   ->  N3_SMS_PROVIDER=netgsm, N3_NETGSM_USERCODE/PASSWORD/MSGHEADER, N3_DEV_ALLOW_UNVERIFIED_L2=false
#       ya da       ->  N3_SMS_PROVIDER=twilio, N3_TWILIO_ACCOUNT_SID/AUTH_TOKEN, N3_TWILIO_MESSAGING_SERVICE_SID (veya N3_TWILIO_FROM)
#       Twilio Verify ->  N3_SMS_PROVIDER=twilio_verify, N3_TWILIO_ACCOUNT_SID/AUTH_TOKEN, N3_TWILIO_VERIFY_SERVICE_SID
sudo systemctl restart n3
```
Sağlayıcı `app/sms/` altında tek arayüzdür (`send(numara, metin)`); kodu çekirdek üretir ve doğrular, yalnız
HMAC'i saklanır. Başka sağlayıcı eklemek tek dosyadır.

**Şifreyle giriş (028).** Numara bir kez SMS ile doğrulanır; hemen ardından şifre belirlenir ve sonraki girişler
numara + şifreyle olur (SMS gerekmez). Şifre scrypt ile özetlenir; 5 yanlış denemede hesap 15 dk kilitlenir.
"Şifremi unuttum" = SMS koduyla giriş; böyle açılan oturum 15 dk içinde eski şifre sormadan yenisini belirler.
İsteyen Panelim'den **iki aşamalı girişi** açar (şifre + SMS kodu); bu hesaplarda yalnız SMS ile giriş kapalıdır.
Başkasının cihazında: "Beni hatırla" işaretsizse oturum 1 gün sürer ve tarayıcı kapanınca biter; giriş öncesi
o tarayıcıdaki misafir oturumu saklanır ve **çıkışta geri gelir** (cihaz sahibinin işleri hesaba karışmaz).
Panelim > Giriş ve güvenlik: şifre, iki aşama, çıkış ve **Cihazlarım** (her oturum; kaba cihaz adı, son kullanım,
tek tek ya da hepsinden çıkış). Tam tarayıcı kimliği ve IP saklanmaz.

**Doğrulanmış kişiye yeniden doğrulama sorulmaz.** Aydınlatma metni yeniden onaylanınca geçerli oturum korunur (yeni misafir
açılmaz). Oturum kapanmışsa sayfa sessizce misafire dönmez, numara + şifreyle giriş önerir (tarayıcıda yalnız `n3_uye=1`
tutulur). www'li adres `N3_PUBLIC_BASE_URL`'deki ada yönlendirilir (`app/hosts.py`): çerez iki ad arasında bölünmez.

**Hesap bilgileri, aşamalı (029).** Hangi bilginin ne zaman istendiği kodda değil veridedir:
`db/seed/profile_fields.json` alan sözlüğünü (`profile_field`) ve gereksinimleri (`requirement`) tanımlar; 029
bunları platform düğümü olarak yükler (tekrar çalıştırmak günceller). Gereksinim `applies_to` ile eşleşir
(`{"stage":"signup"}`, `{"action":"order"}`, `{"role":"*"}`, meslek/sektör anahtarları); hiçbir rol ya da meslek
koda yazılmaz. Kayıtta: doğrulanmış telefon, şifre, ad soyad (il/ilçe isteğe bağlı). İlk alışveriş/hizmette
adres, fatura, e-posta istenir, saklanır ve sonra hazır gelir. Ödeme kartını ödeme kuruluşu saklar. Satıcıdan
ilk ödeme öncesi istenecek TC/vergi no, IBAN, belgeler (`store: vault`) tanımlıdır ama ödeme sistemi ve şifreli
saklama gelene kadar **kaydedilmez**. Puan, yorum, üyelik tarihi sistemce üretilir.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/029_profile_fields.sql   # repo dizininden
sudo systemctl restart n3
```

### Yapay zekâ gerçekten çalışıyor mu?

```bash
python -m app.llm.check                      # DeepSeek'e küçük bir istek atar: TAMAM / HATA (örn. HTTP 401 = anahtar yanlış)
journalctl -u n3 -n 100 | grep n3.           # "LLM cagrisi basarisiz" veya "yedek kart" uyarıları
sudo -u postgres psql -p 5436 -d n3_dev -c "SELECT provider, status, count(*) FROM core.llm_calls
  WHERE created_at > now() - interval '1 day' GROUP BY 1,2"
```
`N3_LLM_PROVIDER=fake` ise uygulama açılışta günlüğe "yapay zeka KAPALI" uyarısı yazar.

### Hizmet kredisi ve ödeme (055)

Kapalı devre hizmet kredisi: yalnız platformun kendi hizmetlerinde (ilan, sponsorlu yer, sonuç başına tanıtım,
eşleşme ücreti) harcanır; kişiler arası aktarım, nakde çevirme, cüzdan ve emanet yok. Sohbette "100 lira yükle",
"faturam nerede" denince yerinde açılır; aynı parça `/kredim` adresinde de vardır
(Panelim › Bilgilerim & Güvenlik › Hizmet kredisi): bakiye, yükleme, kalıcı onaylar, yüklemeler (fatura, karta
iade), hareketler.
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/055_credit.sql      # repo dizininden
sudo -u postgres psql -p 5436 -d n3_dev -v pay_password='GUCLU_SIFRE' -f db/roles/create_payments_login.sql
# .env: N3_PAYMENTS_DATABASE_URL=postgresql://n3_pay:GUCLU_SIFRE@127.0.0.1:5436/n3_dev
#       deneme -> N3_PSP=fake, N3_PSP_FAKE_SECRET=$(openssl rand -hex 32)   (gerçek para yok)
#       canlı  -> kuruluş ve ödeme şekilleri Yönetim › Kullanıcılar ve ayarlar ekranından; onaylı ayar yoksa N3_PSP=paytr | iyzico
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/058_payments_worker.sql   # ödeme işçisi
sudo systemctl restart n3
```
**Ödeme kuruluşları (058).** PayTR asıl, iyzico yedek; ikisinin anahtarı da girilebilir. Anahtarı
girilmiş her kuruluşun bildirimi, iadesi ve sorgusu çalışır (asıl değiştirilince yarım kalan ödeme de kapanır).
*Yeni* yüklemenin kuruluşu ve müşteriye açık ödeme şekilleri tek yerden okunur (`app/payments/settings.py`): önce
`/yonetim/ayarlar` ekranında onaylanmış ayar (073, `core.payment_settings()`), yoksa `N3_PSP` (yalnız kart). Şekil, asıl kuruluş
hazır değilse yedekten açılır. Test modundaki kuruluş onaylı ayarda yalnız yöneticiye açıktır (para çekilmeden kredi
yazılır). Yeni adaptörün alabildiği şekiller `payments.CAPABILITIES`, ekran bilgisi `settings.METHODS` içindedir.

Kart bilgisi platforma hiç gelmez: kuruluşun formu `/kredim` ödeme adımının içinde çerçevede (iframe) açılır, bizim
kart alanımız yoktur. `frame-src` izni yalnız `/kredim` sayfasındadır ve bütün https adreslerine açıktır, çünkü 3D
Secure çerçeveyi kartın bankasına götürür. Dönüş adresi `/odeme-sonuc/<sipariş>` hiçbir şey yazmaz, üstteki adıma haber
verir. Bu yanıta ve işlem penceresinin
çerçevede açtığı ana ekran ile `/is/...` yanıtlarına vekil sunucuda (nginx, CDN) `X-Frame-Options: DENY` eklemeyin (`SAMEORIGIN` olur).
- **Doğrudan havale (074)** kuruluş istemez: `/yonetim/ayarlar` › Ödeme ayarları'nda IBAN girilip onaylanınca açılır, kuruluşlar
  kapalıyken de çalışır ve açıkken PayTR'nin EFT'sinin yerine geçer. Ödeme karekodunu platform üretmez (TR Karekod Yönetmeliği md. 5:
  yalnız ödeme hizmeti sağlayıcıları); bankanın bu IBAN için verdiği karekodun görseli yüklenir, tutarı ve kodu müşteri yazar.
- Havale/EFT (PayTR ayrı iFrame belirteci, `payment_type=eft`) mağazada ayrıca yetki ister. Ekrandan açmadan önce
  PayTR'ye iade API'sinin havale ödemesini de iade edip etmediğini sorun; "karta iade" bu ödemelerde aynı uca gider.
- PayTR: Mağaza paneli › Bilgi'den `N3_PAYTR_MERCHANT_ID`, `N3_PAYTR_MERCHANT_KEY`, `N3_PAYTR_MERCHANT_SALT`.
  Panelde Bildirim URL'si: `https://<alan>/v1/payments/callback/paytr` (imzalı, sunucudan sunucuya; yanıt `OK`).
- iyzico: `N3_IYZICO_API_KEY`, `N3_IYZICO_SECRET_KEY` (sandbox: `N3_IYZICO_BASE_URL=https://sandbox-api.iyzipay.com`).
  Sonucu kullanıcının tarayıcısı `.../callback/iyzico` adresine getirir; bu imzasızdır, sonuç her zaman
  iyzico'ya sunucudan sorularak (`checkoutform/auth/ecom/detail`) yazılır. iyzico alıcı için TCKN alanı ister;
  platform TCKN toplamaz, `N3_IYZICO_IDENTITY_NUMBER` yer tutucudur (canlıdan önce iyzico ile teyit edilmeli).
- Deneme ortamı: `N3_PSP_TEST_MODE=true` (kuruluşun test modu). Canlıda `false`: imzası geçerli test bildirimine düz `OK`
  dönülür ama kredi ve fatura oluşmaz, sipariş "başarısız" kapanır (günlükte `canli modda test bildirimi`). PayTR'nin
  canlı moda geçişi test ödemesinin bildirimine `OK` dönülmesini bekler; mutabakat sorgusu da test ödemesini krediye çevirmez.
  İmzası tutmayan bildirim her zaman 400 ile reddedilir.

**Kurumsal ve yasal sayfalar (ödeme kuruluşu başvurusu).** Oturum açmadan, betiksiz, sunucuda kurulan ve dizine açık
sayfalar: `/fiyatlar` (satın alınabilir kredi paketleri, KDV ayrımı, "Satın al" → `/kredim?paket=<kuruş>`; paket orada seçili
açılır), `/hakkimizda`, `/iletisim`, `/mesafeli-satis-sozlesmesi`, `/on-bilgilendirme-formu`, `/teslimat-iade-ve-iptal`,
`/gizlilik-ve-kvkk` (KVKK aydınlatma metni ve çerezler). Hepsi alt bilgiden bağlıdır (ana ekran, aydınlatma ekranı, paneller,
yasal sayfalar); kredi yükleme formundaki onay kutusu ön bilgilendirme formuna ve sözleşmeye bağlanır. Kod `app/legal`,
metinler `app/legal/metinler/*.html` (`{{alan}}` yer tutucuları; avukat metni burada düzeltir). Satış koşulları (paketler, iade
süresi, KDV, üst sınırlar, metin sürümü) yürürlükteki politikadan (067) okunur; politika kapalıyken paket ve fiyat
gösterilmez, metinler tohum koşullarıyla kurulur. "Satın al" politika açıkken görünür. `N3_PSP`
ayarlı değilse (başvuru incelemede) satın alma adımları (paket, telefon doğrulama, fatura bilgisi, sözleşme onayı) sonuna kadar
yürünür; son adımda sipariş özeti, ödeme şekli seçimi ve formun yerinde bir önizleme durur. "Öde" denince "Ödeme altyapısı
onay sürecinde" yazar; sipariş, kredi ya da fatura bilgisi kaydedilmez (`credit.topup_preview`).
**Canlıdan önce:** `app/legal/sirket.json` içindeki köşeli parantezli değerleri (unvan, adres, il, telefon, e-posta, KVKK
e-postası, vergi dairesi/no, MERSİS, yürürlük tarihi) doldurun; doldurulmayan alan sayfada sarı işaretli görünür
(`python -c "from app import legal; print(legal.missing())"`). Metinler taslaktır, avukat onayından geçmelidir.

**Ödeme işçisi** (`python -m app.credit.worker`, 5 dakikada bir; `N3_PAYMENTS_DATABASE_URL` ile `n3_payments`
rolünde çalışır, tek tur yapar ve çıkar, aynı anda iki kopya zarar vermez):
```bash
# crontab: */5 * * * * cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.credit.worker >> /var/log/n3-payments.log 2>&1
```
- Karta iade (`psp_refund` işleri): kuruluş iade ederse sonuç yazılır; kesin hatada ya da son denemede kredi aynı
  partiye geri yazılır; geçici hatada 10, 20, 30 dk arayla yeniden denenir. İstek gitti ama yanıt gelmediyse
  (zaman aşımı) **tekrar denenmez** (çift iade riski): iş kapanır, iade açık kalır, denetim
  `card_refund_open` yazar. Finans kuruluş panelinden bakar ve `n3_pay` rolüyle sonucu yazar:
  iade görünüyorsa `SELECT core.card_refund_settle('<op>', true, '<kuruluş ref>')`, görünmüyorsa
  `SELECT core.card_refund_settle('<op>', false, NULL)` (kredi geri yazılır). İkisi de bir kez yazar.
- Mutabakat: bildirimi 5 dk–3 gün içinde gelmemiş ödemeler kuruluşa sorulur, sonuç bildirimle aynı yoldan bir kez
  yazılır (süresi dolmuş sayılan ödemenin geç gelen parası da krediye yazılır).
- Zamanlanmış görevler ve denetim (aşağıdaki fonksiyonlar) her turda çalışır; denetim sorunları günlüğe `ERROR`.

**Fatura (059, BirFatura).** Her başarılı yüklemenin faturası ödeme işçisinde kesilir (VUK 231/5: 7 gün içinde).
```bash
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/059_invoices.sql
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/060_stock_transfers.sql   # çoklu depo, transfer
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/061_action_record.sql     # sözlükte olmayan işlem
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/062_documents.sql         # belge: numara, hesap, paylaşım
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/063_promotions.sql        # kampanya (indirim)
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/064_document_parts.sql    # belge: taraflar ve kalemler
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/065_document_details.sql    # belge: iskonto, kesinti, döviz, vade
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/066_sponsored.sql           # sponsorlu yer (gün satın alma)
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/067_credit_offer.sql        # /fiyatlar: herkese açık kredi paketleri
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/068_page_types.sql          # "sayfa kurulumu" türlerini arşivle
# .env: N3_INVOICE=birfatura, N3_BIRFATURA_API_KEY, N3_BIRFATURA_SECRET_KEY, N3_BIRFATURA_INTEGRATION_KEY
#       (BirFatura paneli > API Bilgileri > Yeni API Bilgisi > "Kendim Kullanacağım", kapsam "EFaturaV2 Belge İşlemleri")
```
- Bireysel alıcı: e-Arşiv; TCKN alınmaz, nihai tüketici numarası (`N3_INVOICE_PERSON_TAX_NO`, varsayılan 11111111111)
  gider. Kurumsal alıcı: VKN e-Fatura mükellefiyse (GİB etiketi sorgulanır) e-Fatura, değilse e-Arşiv.
- Tek satır: `N3_INVOICE_ITEM_NAME` ("Hizmet kredisi (ön ödeme)"), `N3_INVOICE_ITEM_CODE`, KDV %20; tutar ödenen
  tutarın aynısı (KDV dahil). Fatura tarihi kesildiği gün (İstanbul saati), sipariş tarihi ödeme günü.
- KDV tevkifatı (ticari reklam, kod 625, 3/10): kurumsal alıcıda KDV dahil tutar yılın sınırını aşarsa fatura
  tevkifatlı kesilmeli. Otomatik fatura ve ödeme bunu yapmaz; bu yüzden kurumsal alıcı sınırın üstünde yükleyemez (kart
  ve havale, sipariş açılmaz). Sınır `N3_WITHHOLDING_LIMIT_KURUS` (varsayılan 1200000 = 12.000 TL, 2026); her yıl VUK 232
  fatura sınırına eşittir, yeni yılın tutarı yayımlanınca güncellenir. Bireysel alıcıda tevkifat yok.
- `N3_INVOICE=off` iken fatura işleri sırada bekler; açılınca kesilir. 6 günden uzun bekleyen fatura denetimde
  `invoice_late` olarak görünür.
- Geçici hata (bağlantı, 5xx, zaman aşımı): 10 dk × deneme arayla (en çok 6 saat) yeniden; yeniden denemede önce aynı
  ETTN sorulur. Bilgi hatası (ör. hatalı vergi dairesi): ödeme "Fatura bekliyor" olur, iş kapanır, günlüğe `ERROR`.
  Finans bilgiyi BirFatura panelinde düzeltip faturayı orada keserse sonucu `n3_pay` ile yazar:
  `SELECT core.payment_invoice_set('<ödeme id>', true, '<fatura no>', NULL)`; ya da yeniden denetir:
  `SELECT core.payments_invoice_requeue('<ödeme id>')` (aynı ETTN).
- Canlıdan önce: BirFatura test hesabıyla (entegrasyon@birfatura.com) bir e-Arşiv ve bir e-Fatura kesip yanıt
  alanlarını (özellikle `GetOutBoxDocumentByUUID` belge numarası) doğrulayın; karta iade edilen kredinin
  faturadaki karşılığı mali müşavirle netleşene kadar iade faturası otomatik değildir.
Fiyat ve politika tohumda **tutarsız** ve `proposed` gelir: iki ayrı finans yöneticisi açmadan yükleme kapalıdır.
Bunlar `/yonetim/ayarlar` ekranından yapılır (069). Ekran kullanılamazsa psql ile (her biri kendi hesabıyla; `F1`, `F2` finans yöneticilerinin kişi kimliği):
```sql
SET ROLE n3_app;
SELECT set_config('app.owner_id', 'F1', false);
SELECT core.admin_credit_policy_propose(NULL, 'ilk politika');   -- NULL: tohumdaki kurallar (db/seed/credit.json)
SELECT core.admin_price_propose('listing_fee', '{"kind":"fixed","amount_kurus":2000}', 'ilan ücreti');
SELECT set_config('app.owner_id', 'F2', false);
SELECT core.admin_credit_policy_decide(true, 'onay');
SELECT core.admin_price_decide('listing_fee', true, 'onay');
```
Kural biçimleri: `{"kind":"fixed","amount_kurus":N}` · `{"kind":"percent","bps":500,"min_kurus":a,"max_kurus":b}`
· `{"kind":"by_key","field":"type_key|source|resource","amounts":{"anahtar":N},"default_kurus":N}`.
Zamanlanmış görevler (ödeme işçisi her turda çalıştırır; işçi rolüyle elle de çağrılabilir): `core.credit_release_expired()`, `core.credit_expire_due()`,
`core.payment_expire_stale()`; günde bir `core.credit_audit()` boş dönmeli.

## Testler

Hepsi tek komutla, GitHub'da her PR'da çalışan kontrolle aynı (yaklaşık 2 dakika). Deneme veritabanlarını kendisi kurar ve siler,
var olan veritabanına dokunmaz; onaylı ekranları (`docs/Onayli-Ekranlar.md`) telefon ve bilgisayar boyutunda gerçek tarayıcıda dener:
```bash
sudo apt install postgresql-18 postgresql-18-pgvector postgresql-18-postgis-3
pip install -e '.[dev,ekran]' && playwright install chromium
scripts/kontrol.sh                         # hepsi
scripts/kontrol.sh tests/ekran             # yalnız ekranlar; N3_EKRAN_KAYIT=/tmp/ekran görüntüleri yazar
```
Kendi veritabanınızla, elle:

```bash
pytest tests/test_cards.py tests/test_redact.py        # veritabanı gerekmez
# Uçtan uca (ayrı bir test veritabanı önerilir):
sudo -u postgres createdb -p 5436 n3_test
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/001_core.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/002_listings.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/003_a2a.sql      # önce: sudo apt install postgresql-18-postgis-3
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/003_a2a_test.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/004_places.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/005_bookings.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/006_catalog.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/007_phone_verify.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/008_merge_guest.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/009_types.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/010_type_options.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/011_booking_resources.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/012_orders.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/013_reviews.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/014_rentals.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/016_members.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/017_admin.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/018_crm.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/030_outcomes.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/031_actions.sql
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/032_plan_flow.sql   # planlama akışı (030 + 031'i yeniden çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/033_plan_poll.sql   # plan katılım / oylama bağlantısı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/034_chat_erase.sql   # sohbet silme, anonim veri seti, saklama süreleri
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/035_match_steps.sql  # eşleşme sonrası adımlar
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/036_typed_routes.sql # tür her işte
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/037_role_occupation.sql # rol ↔ meslek kolu
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/038_rooms.sql        # iş sohbeti (oda)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/039_orgs.sql         # aktör türü ve tüzel kişilik (kurum adına çalış)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/040_org_adopt.sql    # işletmeyi kuruma taşıma
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/041_reply_pool.sql   # sohbet yanıtlarının anonim tablosu (125)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/042_org_badges.sql   # kurum doğrulama rozetleri ve kurum onayı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/043_org_branches.sql # şubeler
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/044_org_dealers.sql  # bayiler
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/045_item_fields.sql  # kalem alanları
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/046_org_agent.sql    # kurumun AI vekili
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/047_agent_bargain.sql # vekile pazarlık sınırı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/048_agent_page.sql     # vekil sayfada cevaplar
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/049_seeds.sql          # veri tohumları
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/050_seed_use.sql       # rolde belge, türde ürün sınıfı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/051_schema_types.sql   # arama motoru tipi türün kaydında
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/052_learning_split.sql  # veri setinde eğitim/değerlendirme ayrımı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/053_rate_limits.sql    # paylaşımlı hız sınırı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/054_similarity_indexes.sql  # benzerlik aramalarına indeks
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/055_credit.sql        # hizmet kredisi defteri (repo dizininden; tohum db/seed/credit.json)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/055_credit_test.sql        # defter kuralları (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/056_attribution.sql    # kaynak takibi ve iki taraflı sonuç onayı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/058_payments_worker.sql  # ödeme işçisi (karta iade, mutabakat)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/059_invoices.sql       # fatura kesme (BirFatura)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/060_stock_transfers.sql # çoklu depo, transfer
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/061_action_record.sql   # sözlükte olmayan işlem
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/062_documents.sql       # belge: numara, hesap, paylaşım
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/063_promotions.sql      # kampanya (indirim)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/064_document_parts.sql   # belge: taraflar ve kalemler
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/065_document_details.sql   # belge: iskonto, kesinti, döviz, vade
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/066_sponsored.sql          # sponsorlu yer (gün satın alma)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/067_credit_offer.sql      # herkese açık kredi teklifi
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/068_page_types.sql        # "sayfa kurulumu" türleri
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/069_admin_settings.sql    # yönetim: kullanıcılar ve ayarlar
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/069_admin_settings_test.sql     # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/070_price_by_type.sql     # türe göre fiyat (069'u da çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/070_price_by_type_test.sql      # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/067_credit_offer_test.sql       # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/071_page_words.sql        # sayfa kurma işleminin adı
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/072_listing_steps.sql     # satan tarafın soruları, ilan ücreti adımı (031'i de çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/073_payment_settings.sql  # ödeme kuruluşu ayarı
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/073_payment_settings_test.sql   # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/074_bank_transfer.sql     # doğrudan havale (073'ten sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/074_bank_transfer_test.sql      # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/075_credit_packages.sql   # kredi paketleri (069'dan sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/075_credit_packages_test.sql    # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/076_pay_and_publish.sql   # ilan ücretini paket almadan ödeme (074'ten sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/076_pay_and_publish_test.sql    # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/077_bonus_credit.sql     # paketlerde hediye kredi (076'dan sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/077_bonus_credit_test.sql      # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/078_action_words.sql     # yol kartı ve tahmin kökleri işlem sözlüğünden (031'i de çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/078_action_words_test.sql      # (yalnız okur)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/079_templates.sql     # tür × işlem şablonları (078'den sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/080_template_admin.sql  # şablon yönetimi (079'dan sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/081_page_setup.sql  # sayfa kurulumu veriden (031'i de çalıştırır, 080'den sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/082_page_fees.sql  # sayfa yayını ve randevu formu ücreti (031 ve 076'yı da çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/083_item_units.sql  # fiyat birimi kalemden gelir, işletme kendi birimini yazar (081'i de çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/084_page_renewal.sql  # yayın süresi biten sayfa ve yenileme (076'yı da çalıştırır)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/085_chat_independent.sql  # sohbet silmek işi silmez
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/086_page_images.sql  # sayfa görselleri: logo, kapak, kalem görseli
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/087_admin_names.sql  # yönetim ekranında ad Bilgilerim'den gelir (069'dan sonra)
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/087_admin_names_test.sql   # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/088_scenes.sql  # ilan sahneleri (tür × işlem)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/089_retention_keeps_jobs.sql  # saklama süresi iş kaydını silmez
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/090_free_first.sql  # ilk X yayın ücretsiz
sudo -u postgres psql -p 5436 -d n3_test -f db/tests/090_free_first_test.sql   # (ROLLBACK, veri bırakmaz)
sudo -u postgres psql -p 5436 -d n3_test -f db/migrations/093_listing_photos.sql  # ilan ve talep resimleri (086'dan sonra)
N3_TEST_ADMIN_URL='postgresql://postgres@/n3_test?host=/var/run/postgresql&port=5436' pytest tests
```
Not: uçtan uca test `postgres` kullanıcısıyla bağlanır; bu yüzden komutu `sudo -u postgres` ile ya da `postgres` rolüne şifre vererek çalıştırın.

### Saklama süreleri (gece görevi, 034, 089)

Günde bir kez çalıştırın (systemd timer ya da cron). Süresi dolan sohbetin önce anonim örneği alınır, sonra silinir;
yeterince örnek biriktiyse (`N3_LEARNING_BATCH_MIN`, varsayılan 20) veri setine karışık sırayla geçer.
```bash
cd /home/cesitliilanlar.com/n3 && . .venv/bin/activate && python -m app.privacy.retention
# crontab: 30 3 * * * cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.privacy.retention >> /var/log/n3-retention.log 2>&1
```
Süreler: işe dönüşmeyen sohbet `N3_LOOSE_CHAT_RETENTION_DAYS=30`, kapanmış işin sohbeti (üyenin iş kaydı kalır, 089)
`N3_CLOSED_JOB_RETENTION_DAYS=1095`, misafir oturumu bittikten sonra `N3_GUEST_GRACE_DAYS=7`. Süreyi değiştirirseniz
aydınlatma metnini (`app/web/static/index.html`) de güncelleyin.

### Sonuç onayı (gece görevi, 056)

Her 15 dakikada bir çalıştırın: süresi dolan bekleyen istekleri kapatır, cevap penceresi açılan sonuçlar için hatırlatma kuyruğa yazar (`core.jobs`, `result_nudge`), cevap süresi dolanları kesinleştirir ve süresi geçen çelişkileri "doğrulanmadı" yapar.
```bash
# crontab: */15 * * * * cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.results.sweep >> /var/log/n3-results.log 2>&1
```

### İlan sahneleri (arka plan görevi, 088)

Kurulum: `pip install -e .` (Pillow eklendi), `088_scenes.sql`, sonra görevi 10 dakikada bir çalıştırın. Görev kurulmazsa
site aynen çalışır; ilanlar düz tabelayla görünür.
```bash
# crontab: */10 * * * * cd /home/cesitliilanlar.com/n3 && .venv/bin/python -m app.scenes.worker >> /var/log/n3-scenes.log 2>&1
```
Bir sahne 3-6 model çağrısıdır ve bir kez üretilir. Masraf tavanı: `N3_SCENE_DAILY_MAX` (24 saatte en çok kaç üretim;
varsayılan 40, 0 = kapalı). Çağrılar `llm_calls`'a `purpose = 'scene'` ile yazılır, kullanıcının günlük hakkından düşmez.

### Anlamla eşleştirme (arka plan görevi, 124)

Vektör modeli (`multilingual-e5-large`, küçültülmüş hâli, 1024 sayı, MIT lisansı) sunucuda çalışır; vektör için metin dışarı gitmez.
Yalnız bu görev yükler (yaklaşık 1,2 GB bellek, 550 MB disk). Kurulmazsa site aynen çalışır.
```bash
cd /home/cesitliilanlar.com/n3 && .venv/bin/pip install -e '.[anlam]'
.venv/bin/python -m app.meaning.model        # modeli indirir ve bu işlemcide dener; "Deneme: geçti" yazmalı
sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/124_meaning.sql && sudo systemctl restart n3
# crontab: */5 * * * * cd /home/cesitliilanlar.com/n3 && flock -n $HOME/n3-anlam.kilit .venv/bin/python -m app.meaning.worker >> $HOME/n3-anlam.log 2>&1
```
Görev sürekli çalışır; crontab yalnız durduysa yeniden başlatır (`flock` ikinci kopyayı engeller). `git pull` sonrası:
`pkill -f app.meaning.worker`, en geç 5 dakikada yeni kodla açılır. Yapay zekâ yalnız yeni bulunan adaylar için çağrılır, kişi başına
günlük sınır `N3_MATCH_DAILY_LLM_CALLS` (60). Yer: 60 bin kayıtta 460 MB ölçüldü, bir arama 11 ms.

Doğruluk ölçümü (2026-12-28, uydurma cümleler, gerçek model ve DeepSeek): 40 işin 39'unda doğru karşılık bulundu, eski yöntem 24;
ayrıca hazırlanan 22 zor durumda (satılık/kiralık, alan/satan, başka il) 52 doğru kaydın 51'i seçildi, 348 yanlış adayın hiçbiri seçilmedi.
Açıklamanın tamamı okununca (127, 2026-12-29, yalnız vektör): bilgi açıklamanın sonundaysa doğru kayıt 40 işin 37'sinde ilk üçte, ilk 200 harfle 1'inde.

## Bilinçli eksikler (sonraki adımlar)

- Telefon doğrulaması var (`N3_SMS_PROVIDER`). Numara başka bir hesaba aitse kullanıcı onayıyla o hesaba geçilir;
  misafir işleri kimlikleri değişmeden taşınır (`008`). Bunun için olay günlüğünde (`events`) yalnız `owner_id`
  değişir: eklenebilir-tablo kuralının tek bilinçli istisnasıdır ve yalnız `n3_admin` sahipli birleştirme
  fonksiyonu yapabilir. Model çağrı kayıtları (`llm_calls`) misafirde kalır. Numaranın şifreli kopyası
  (`identities.value_enc`) tutulmuyor; yalnız HMAC var. Numara değiştirme ve hesap kurtarma (15.4) yok. OTP hız sınırının
  IP ve numara kısmı süreç içi (tek işçi); hesap başına günlük sınır veritabanında.
- Çok turlu sohbet var (en çok 4 tur); reçeteler sonra.
- Rızayla görünürlük var (`002_listings.sql`): onaylanmış bir iş, rol şartları bir kez onaylanınca aynı konudaki kullanıcılara önerilir; ilgilenen kendi numarasını yalnız kayıt sahibine bırakır. Konu eşleşmesi pg_trgm ile, anlam görevi kuruluysa anlamla (124). Herkese açık ilan akışı yok.
- Yerel işletmeler yalnız Overture verisi kadar: küçük ilçelerde az kayıt olabilir (o zaman il geneline genişler). İşletmeler platform üyesi değildir; ilk mesajı kullanıcı gönderir.
- `publish_listing` yok. Hizmet kredisi defteri (055), PayTR ve iyzico adaptörleri ve ödeme işçisi (058) var; fatura kesme BirFatura ile (059); karta iadenin faturadaki karşılığı (mali müşavir kararı) henüz yok. `N3_PSP=fake` yalnız geliştirme içindir. Randevu (`create_hold` L2) canlıda telefon doğrulaması
  ister. Randevu bildirimi
  (SMS/WhatsApp) yok: istekler işletmenin iş sayfasına ve Panelim'e düşer.
- Yayındaki kayıtlar `/is/<id>` adresinde önizlenir ama `noindex` kalır: görünürlük şartları (g2) "platform kullanıcılarına" gösterim için onaylandı; Google'da listelenmek şartların güncellenmesini ister.
- Hız sınırı varsayılan olarak süreç içi (tek işçi için). Çok işçide `N3_RATE_BACKEND=db` (053) yapın.
- İlan ve talep resimleri var (093); teklif bağlantısını (`/q/...`) açan kişi resimleri henüz orada görmez, yalnız yayındaki ilanda görür. Konum: il → ilçe → mahalle listesi ve "Konumumu bul"
  (`app/places/data/tr_areas.json.gz`, Overture divisions / OpenStreetMap ODbL; yenilemek için `python -m app.places.areas_etl`).
- Sonuç kaydı (030) talep sahibinin beyanıdır; karşı tarafın onayı (çift taraflı doğrulama, §7.10), reçeteye dönüşme (16.2) ve süresi dolan işte kendiliğinden "ne oldu?" sorusu henüz yok.
- Sonuç hatırlatması (056) şimdilik yalnız uygulama içinde görünür (Panelim'in en üstünde "Gerçekleşti mi?"); `result_nudge` işlerini SMS, WhatsApp ya da bildirimle ileten bir gönderici yok. Sessizliğin onay sayılması (7.10) hatırlatmanın gerçekten ulaşmasına dayandığı için, tanıtım ücreti (057) canlıya alınmadan önce bir hatırlatma kanalı gerekir.
- `price_signal` şimdilik her zaman "yeterli veri yok" der.
