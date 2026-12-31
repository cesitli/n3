# N3 Sözleşmeler (Taslak v1, Dilim 1)

Bu belge kodun bugünkü halini anlatır, kural koymaz. Tek kural `docs/N3-Anayasa.md` dosyasındadır. Yeni bir istek buradaki bir satıra uymuyorsa satır değişir, istek durmaz. İçindeki sayılar (en çok 4 tur, 5 soru, 15 bileşen gibi) bugünkü ayardır. Kapsam: kart şeması, bileşen kataloğu ve araç kaydı.

## 1. Tasarım ilkesi: seçim öncelikli, yazım istisna

Kullanıcı "BMW'mi satmak istiyorum" gibi **tek cümle** söyler (yazarak veya sesle). Bundan sonrası dokunuşla ilerler. Klasik form yoktur.

1. **Ön doldurma.** Kullanıcının cümlesinden ve hafızadan çıkarılan her bilgi karta hazır gelir; yalnızca eksik olan sorulur ("BMW" söylendiyse marka sorulmaz).
2. **Dokunuşla cevap.** Her soru seçenek, aralık, kaydırıcı, takvim, harita veya fotoğraf bileşeni ile cevaplanır. Sayısal değerler (kilometre, fiyat, yıl) tam sayı yazdırmak yerine aralık/kaydırıcı ile alınır; kesin değer gerekirse sonraki adımda ve isteğe bağlı sorulur.
3. **Yazım bütçesi.** Bir kartta en çok **1** serbest metin alanı olabilir ve her zaman isteğe bağlıdır. Bir niyet boyunca zorunlu serbest metin istenmez. İstisna: iş sohbetinde (§3l) taraflar arası mesaj serbest yazıdır; yine de yazı kutusunun üstünde hazır cevaplar durur.
4. **Kaçış seçenekleri.** Her seçim bileşeninde `Diğer`, `Bilmiyorum` ve `Geç` bulunur (bilinmeyen/atlanan cevaplar kabul edilir; sonraki adımda ya da sağlayıcı tarafında netleşir). İki istisna: (a) Seçeneklerde zaten `Diğer` / `Başka bir şey` varsa kartın kendi `Diğer` kaçışı eklenmez (`allow_other` kendiliğinden kapanır). (b) İşin yolunu belirleyen niyet ayrımı sorusu (`single_select`, `decides: true`; ör. satmak mı, almak mı, tamir mi?) zorunludur ve `Bilmiyorum` / `Geç` içermez; bu alanı çekirdek işaretler (kayıtlardan kurulan yol kartı ve tür belli değilken modelin ilk tek seçimi).
5. **Küçük turlar.** Bir kartta en çok 5 soru, bir niyette en çok 4 tur. Daha fazlası gerekiyorsa model önceliklendirir, kalanını işlem sürerken sorar.
6. **Her tur sonunda özet.** Son adım, toplanan bilgiyi gösteren `confirm` kartıdır; onay (L3) bu kartla verilir.
7. **Aynı niyet, aynı kart.** Başarıyla tamamlanan kart yapısı reçete olur; benzer niyette tutarlı soru sırası korunur.
8. **Sohbet modelindir.** Kullanıcıya dönük sohbet cümlelerini (selam, hal hatır, vazgeçme, süren işe dönme, iş açmayı teklif etme) model kurar; model süren işlerin başlıklarını (`acik_isler`) görür, `devam` ile birine döner, `vazgec` ile akışı bırakır. Kartlar ve adımlar sohbetin yan ürünüdür. Model kişinin aynı roldeki önceki sohbetlerini (son 30 gün) ve son sonuçlanan işlerini de görür (`gecmis`); hassas konular ve silinen sohbet buna girmez. Başkasına verilmiş yanıt kişiye hazır verilmez: cevap kişinin kendi bağlamından kurulur. İyi giden yanıtlar (kişi sohbeti sürdürdüyse) yalnız modele örnektir (`iyi_giden_yanitlar`, 125; `app/agent/replylearn.py`): benzer mesajlarda 5 farklı iyi sonuç birikmeden verilmez, kişiye özel sözcük taşıyan yanıt hiç yazılmaz; kodda sabit cümle yalnız şu üç durumda kullanılır: model yanıt veremediğinde yedek olarak, kendine zarar belirtisinde (112 yönlendirmesi; modele gitmez) ve özel nitelikli veride rıza sorusunda (rızasız modele gitmez). Aynı mesajın çift gönderimi ve benzer yarım iş denetimi modelden sonra, yalnız model yeni iş açmak istediğinde çekirdek koruması olarak çalışır. Aynı sohbet kutusu Panelim'de de bulunur.
9. **Sohbet aynı zamanda gezinmedir.** "İşlerim", "hesabım", "rollerim", "ilanlarım" gibi isteklerde ilgili bloklar sohbetin içine konur; menüde aramak gerekmez. Hedefler gezinme sözlüğündedir (`db/seed/destinations.json`: ad, sözcükler, kaynak `jobs` | `goods` | `panel` | `page` | `credit`, boş durum metni, gerekirse açık modül); yeni hedef yalnız oraya eklenir. Kısa ve açık istek kural katmanında eşleşir, model çağrılmaz; belirsiz istekte model `gidilecekler` listesinden `git` seçer, ekranı çekirdek kurar (`app/agent/navigate.py`). Gösterilecek bir şey yoksa (modül kapalı, kayıt yok) neden boş olduğu kişinin kayıtlarından söylenir; "açıyorum" deyip boş bırakılmaz. Sitenin herkese açık sayfaları ("hakkımızda", "iletişim", "fiyatlar") sayfa listesinden (`legal.PAGES`) kendiliğinden hedef olur: yalnız adı yazılınca sayfanın içeriğiyle cevaplanır, düğmesi altında durur. Kişi işlerini de sohbetten bulur: "yayındaki işlerim", "beni bekleyen işler", "teklif gelen işlerim" ya da "boya işimi bul" denince uyan işleri sohbette sıralanır; bir işin içinden de sorulur, o iş ve kartı yerinde kalır. Ayrı arama kutusu ve süzgeç yoktur. "Ürünlerim" ya da "termos ürünlerim" kişinin satıştaki kendi ürünlerini (fotoğraf, fiyat, stok) ve tedarikçi kataloglarını getirir; hangi üründen söz ettiği kendi ürünlerinin adından ve türünden okunur, serbest cümlede model `urunlerim` kaynağını okur (`app/agent/goods.py`). Durum sözcükleri aynı sözlüğün `find` bölümündedir; adıyla sorulan iş bulunamazsa karar modeldedir. Gezinme iş açmaz. **Araçlar ayrı sayfa değildir:** Kredim, Stok, Defter, Takvim ve ötekiler sohbetin içinde vekilin cevabı olarak açılır (`chat.js` `seatPanel`); adresleri yalnız dışarıdan gelişler (ödeme dönüşü, paylaşılan bağlantı) için durur ve aynı sohbeti açar. Yazarken bakılan ekran modele adıyla bildirilir (`bulundugu_ekran`), "bunu ekle" o ekrana göre anlaşılır; onaylanan değişiklik ekranda hemen görünür. Kredi isteğinde açılacak bölüm (yükleme, harcama, fatura, iade) cümledeki sözcükten, tutar yalnız kişinin yazdığından gelir.
10. **Arama da bir cümledir.** "Sadece mavi renkli BMW, 500000'e kadar" yazınca uyan yayındaki kayıtlar sohbette sıralı liste olarak gelir (`app/agent/find.py`, blok `results`); arama formu, filtre paneli ve kategori yoktur, iş açılmaz, model çağrılmaz.
    - **Ölçütler her türde aynı yoldan çıkar.** Sınır ve sıralama sözcükleri `db/seed/search_words.json`'dadır; hangi sözcüğün hangi özellik olduğu türün kendi alanlarından (katalog) ve kayıtlarda yazandan anlaşılır. Kodda tür, marka ya da işlem adı yazmaz; yeni tür tanımlanınca arama kendiliğinden çalışır. İlan, talep ("... arayanlar") ve işletme sayfasındaki ürün ya da hizmet aynı listededir. Kişinin yapacağı işi söyleyen fiil ("tıraş **olacağım**", "arabamı **yıkatmam** lazım") ölçüt değildir: öyle bir cümle arama sayılmaz, niyeti model okur ve iş hizmet ya da randevu olarak açılır. Fiil ekleri aynı sözlük dosyasındadır. Yalnız bir şeyin adını yazan ("Atlet") kişiye önce ne yapacağı sorulmaz: varsa ürünler, yoksa olmadığı söylenir. Ne yapacağı yine de sorulduysa ve kişi almayı seçtiyse, işin sorularından önce satıştaki ürünler gösterilir; iş açık kalır.
    - **Uyan ve yakın ayrı durur.** Uyan kayıtta cümledeki her ölçüt yazıyordur. Bir ölçütü tutmayan ya da yazmayan kayıt "yakın" başlığı altında nedeniyle gösterilir ("Renk yazmıyor"). Başka marka, başka tür gösterilmez; aranan şeyi yalnız niteleyici olarak anan kayıt da ("telefon" arayana "Telefon kılıfı") başka türdür.
    - **Sıra.** Tutar sınırı verildiyse ucuzdan pahalıya, yoksa yeniden eskiye; kişi "en düşük kilometre", "en ucuz" derse ona göre. Ödeme sırayı değiştirmez, listede sponsorlu yer yoktur. Kişinin kendi kaydı en sonda ve işaretlidir.
    - **Daraltma sohbetle.** Anlaşılan her ölçüt listenin üstünde yazar, dokununca çıkar (`POST /v1/search`). "Siyah olsun", "600 bine kadar" gibi kısa bir ek ekrandaki listeyi değiştirir (`/v1/chat` alanları `after`, `drop`).
    - **İşe çevirme kişinindir.** "Bu aramayla iş başlat" cümleyi iş yapar (`start: true`); "Bu işi başlat" ve giriş sayfası düğmeleri de aramaya takılmadan iş açar. Uyan ya da yakın hiçbir kayıt yoksa cümle eskisi gibi iş olur ve yayında uyan ilan olmadığı söylenir. **Satın almak isteyen önce satıştakini görür:** ölçüt yazmasa da ("telefon kılıfı almak istiyorum", "iç giyim arıyorum" ya da yalnız "iç giyim") uyan, stokla satışa konmuş ürün varsa liste gelir, iş listenin altındaki düğmeyle başlar. Kartla ödemenin o an açık olması ve ürünün başkasının olması aranmaz: ürün görünür, "Satın al" düğmesi yalnız alınabiliyorsa çıkar. İki sözcüklü tür adı ("iç giyim") bütün olarak aranır; türü daha genel yazılmış kayıt "yakın" sayılır. Cümle arama mı iş mi belli değilse (satışta ürün yokken "BMW almak istiyorum", "satılık mavi BMW 485000 TL") karar eskisi gibi modelindir.
    - **Kural emin değilse niyeti model söyler.** Kural katmanı listeyi yalnız cümlenin bütün sözcüklerini anladıysa kendisi gösterir. Anlamadığı bir sözcük varsa ya da kişi kendi eşyasından söz ediyorsa ("kayıp kolyemi arıyorum", "kolyemi arıyorum") bulduğu liste tutulur; model niyeti okur ve liste ancak niyet de almaksa çıkar. Model yanıt veremezse tutulan liste gösterilir. Kime alındığı ("annem için", `whom`) aranan şeyin özelliği sayılmaz.
    - **Niyeti almak olana ürünü raf bulur (`app/agent/shelf.py`).** Kuralın tanımadığı sözle ("iç çamaşırı", "telefonuma kap lazım", "sevgilime hediye") alışverişte model niyeti ve `satistaki_turler` listesinden uyan türleri söyler (`raflar`: tür, ürün adında geçebilecek adlar, özellik). Liste o an stoklu ürünü olan türlerden kurulur, kodda tür adı yazmaz. Ürünü çekirdek seçer: tür listede olmalı, ad ürünün adında geçmeli, tutar sınırı kişinin cümlesinden okunur, stok bitmemiş olmalı. Uyan yoksa hiçbir şey zorla gösterilmez, cümle iş olur. Satan, tamir ettiren, kiralayan, kaybeden ve soru soran kişiye ürün çıkmaz. Türün altında sayılan ad türün kendisi değildir: "tişört" arayana Giyim'deki başka ürün "uyan" diye gelmez, ürünün kendi adında ya da bilgisinde yazmalıdır. Böyle bir adı kural tek başına karara bağlamaz, öbür yazılışlarıyla ("t-shirt") birlikte modele sorar. Aranan ad hiçbir üründe geçmiyorsa raftaki ürün adları modele bir kez okutulur (`shelf` çağrısı): yalnız istenen şeyin kendisi olanlar, nedeniyle "yakın" diye görünür; model hiçbirini seçmezse ya da cevap vermezse ürün gösterilmez. Kuralın bulduğu listede cümlenin bir sözcüğü hiçbir kayıtta yoksa o liste de aynı sorudan geçer ("bıçak seti" yazana "yapboz seti" çıkmaz). Satışta yoksa yerine başka ürün konmaz; model `satista_yok` ile bunu bilir ve arama iş olur. Model satıştaki türü anıp rafı boş bırakırsa bir kez daha sorulur, karar yine modelindir.
    - **Ad, seçilen rafta yoksa bütün raflarda aranır.** Tedarikçinin kategorisi ürünü beklenmeyen bir türe düşürmüş olabilir. Adında aranan söz geçen stoklu ürünler toplanır, hangisinin gerçekten aranan şey olduğunu model söyler ("pantolon askısı" pantolon değildir); "satışta yok" ancak bundan sonra denir.
    - **Aranan yoksa muadili.** İstenen ürün satışta yoksa ona en yakın iki yol ayrı başlıklarla gösterilir: aynı işi gören başka ürün (`raflar[].muadil: true`; blokta `alts`, her kayıtta neden muadil olduğu `why`) ve ürünü almadan aynı ihtiyacı gideren hizmet (`hizmet`; blokta `services: [{label, say}]`, dokununca o istek başlar). Muadil hiçbir zaman "aradığın" diye gösterilmez; aranan üründen bir tane bile varsa muadil çıkmaz. Hizmetin türünü ve cümlesini çekirdek katalogdan kurar, katalogda olmayan hizmet gösterilmez. İlaç, takviye ve tıbbi ürüne muadil önerilmez.
    - **Dokunarak alışveriş.** `GET /v1/equation` satışta ürünü olan türleri de verir: `goods` (hemen alınabilen türler, çok ürünlüden aza), `on_sale` (bunlar ve üst türleri), `shelf` (o türlerde ürünleri getiren işlemler); bu türler kendi üst türlerinin altında da görünür. Tür ve işlem dokunarak seçildiyse `POST /v1/chat` isteğinde `chosen: {type, journey}` gider; işlem almaksa ve satışta ürünü varsa model çağrılmadan ürünler gelir, iş açılmaz. Ürün yoksa ya da işlem başkaysa iş bugünkü gibi başlar. İşi açmak isteyene listenin altındaki "Bu aramayla iş başlat" durur. İşin önerilerindeki kayıt kartla satın alınabiliyorsa `buy`, `seller` (doğrulanmış satıcının adı) ve `price` taşır; düğmesi her yerde "Satın al"dır.
    - **Canlı satırlar.** `GET /v1/equation/live?rol=|ad=&sor=` seçili rolde öne çıkan `pairs: [{type, journey, by: own|people|model}]` verir; satırların sırası ve ilk görünen seçenekler bundan çıkar, hiçbiri seçim yerine geçmez. `rol` kişinin rolü, `ad` sözlükten seçilen rol, ikisi de yoksa bütün roller. `more` modele henüz sorulmadığını söyler; `sor=true` ile sorulur (rol, meslek ve ay başına günde bir). Modele yalnız rolün adı, mesleği ve sözlük gider; seçtiği çift çekirdekte sözlükten doğrulanır. Hassas rol sorulmaz. `GET /v1/equation` içindeki `free`, tür seçmeden de başlatılabilen işlemlerdir.
    - **Satış bilgisi kayıttan söylenir.** "Ne satıyorsunuz", "nasıl öderim", "kargo kaç günde", "iade" soruları `satis` kaynağından cevaplanır: satıştaki türler, satıcı, ödemenin açık olup olmadığı, kargoya verilme süresi ve ücreti, iade.
    - Süren alım işinin önerileri de ilk cümledeki ölçütlere uyana göre sıralanır; hiçbir öneri elenmez.
11. **Cevap da bir sonuçtur.** Kullanıcı her şeyi yazabilir ve her mesajın bir karşılığı vardır. Bilgi, neden / nasıl, karşılaştırma, hesap, fikir, çeviri, kısa metin, site ve kayıt soruları `answer` türündedir: iş, kart ve form açılmaz, cevap sohbette kalır (`app/agent/answers.py`).
    - **Kaynaktan cevap.** Modelin bilemeyeceği şey (sitenin sayfaları, işlemler ve ücretleri, yayındaki kayıtlar ve rehber, kişinin kendi kayıtları) `oku` ile istenir; çekirdek yalnız L0 araçlarla okur ve model cevabı okunandan yazar. Bir mesajda en çok iki model çağrısı olur. Kaynaklar `answers.SOURCES`'tadır; yeni kaynak oraya eklenir, istemdeki tanımı kendiliğinden gelir. Konu, tür ya da cümle adı kodda yazmaz.
    - **Fiyat tahmini yok.** Okunanda ya da kişinin yazdığında geçmeyen tutarı söyleyen cümle gösterilmez. Kişi kendi sayısıyla hesap isterse sonuç yazılır.
    - **İşin içinde de sorulur.** Süren işte yazılan soru cevaplanır; işin yolu, türü ve bekleyen kartı değişmez.
    - **Yerdeki işletmeler.** "... var mı", "... kimler" sorusunda rehberdeki işletmeler `guide` bloğuyla sıralanır (organik sıra, sponsorlu yer yok, telefon modele gitmez); dokununca işletmenin penceresi açılır.
    - **Model yanıt vermezse** okunan kaynağın kendi özeti ve düğmesi gösterilir.
    - **Tek başına yazılan genel başlık** ("Hizmetler", "Ürünler") göz atmaktır: o başlıkta neler olduğu söylenir, iş açılmaz. Yalnız bir eşya ya da konu ("Casio saat", "yemek") yazılırsa yayında ne olduğu söylenir, onunla yapılabilecekler öneri olarak durur.
    - **Önce karşılık, sonra seçenek.** Kısa ya da belirsiz yazılana en olası karşılık verilir, öteki olasılıklar öneri olur; karşılık vermeden geri sorulmaz. Kişi kendini ya da durumunu sorarsa ("hakkımda") vekil bildiğini anlatır: rolleri, sayfaları, süren işleri, sırada ne olduğu.
    - **Modele gitmeyen kayıt.** Rızası ya da aktarım dayanağı olmayan iş, rol ve randevunun adı modele verilmez; yalnız sayısı söylenir (KVKK md.6 ve 9).
    - **Hassas konuda genel soru.** Kimseyi anlatmayan sağlık, siyaset, dernek sorusu cevaplanır; kişisel ya da şüpheli cümle rızaya gider (`app/agent/general.py`, sözcükler `db/seed/general_question.json`).
    - **Ekran sorudan başlar.** Uzun cevap başından görünür, sayfa sonuna kaymaz.
12. **Kişi bütün işini sohbetten yönetir.** Kendi işini sorunca ("XML yüklemem ne durumda") ya da onda bir şey isteyince ("satışı durdur", "ilanımı yayından kaldır", "kârı yüzde 50 yap") işin gerçek durumu ve o an yapılabilecekler sohbetin içine gelir; kişi başka bir ekrana gönderilmez (`app/agent/control.py`, blok `job`).
    - **Ne yapılabileceği sözlükten gelir.** `db/seed/job_controls.json`: her satır bir işlemdir (`if` / `not`: hangi durumda geçerli, `run`: çekirdekteki karşılığı ya da `open`: kişinin dolduracağı form, `ask`: onay cümlesi, `done`: yapılınca söylenen, `final`: geri alınmaz). Yeni işlem oraya eklenir; sektör ya da iş türü adı kodda yazmaz.
    - **Model seçer, çekirdek yapar.** Model kişinin işlerini durumlarıyla ve geçerli işlem anahtarlarıyla görür (`acik_isler`, `is_eylemleri`; en çok 20 iş: bakılan, adı geçen, katalog, yayında olan, sonra en yeniler) ve yalnız `devam` + `yap` yazar. İşin kişinin olduğunu ve işlemin o an geçerli olduğunu çekirdek denetler; yapılan ve yapılamayan şeyi çekirdek söyler. Hangi iş olduğu anlaşılmazsa sorulur.
    - **Onay.** `ask` olan işlem önce sorulur; düğmeyle ya da 15 dakika içinde yazılan "evet" ile yapılır (`onay`; sorunun gerçekten sorulduğu kayıttan doğrulanır). `final` işlemde yalnız düğme geçerlidir.
    - **Arkada çalışan iş görünür.** Toplu ürün yüklemesinin durumu (okunuyor, okunamadı ve nedeni, kaç ürün geldi, kaçı satışta, neden satışta olmayan var) iş listesinde, sohbette ve cevaplarda aynı cümledir (`app/supply/state.py`); kart iş bitene kadar kendini yeniler. İlk okuma, ilk yayın ve kişiyi bekleyen adım sorulmadan ana ekranda durur.
    - **İş, kişinin seçtiği roldedir.** Bağlantı yapıştırılarak açılan iş de seçili rolde açılır; rol seçilmediyse hangi rolde durduğu söylenir. Her iş (işletme sayfası dışında) sohbetten ya da kartından kişinin başka bir rolüne taşınır (`role: true`, `POST /v1/jobs/{id}/role`). Rolün onun olduğunu çekirdek denetler; hassas role ve hassas işe uygulanmaz. İşin yayındaki ilanları da o rolün olur.
    - **Onay bekleyen özgün metinler de sohbetten onaylanır.** Önce örnekleri ve sayısı görünür (`show: texts`), sonra "evet" ya da düğme. Model hiçbir işlem seçmeden "başlatıyorum" demez; isteğin karşılığı yoksa işin gerçek durumu gösterilir.
    - Arkada çalışan işçi işi güncellerken katalog işinin içinden yazılan söz geri çevrilmez.
    - `GET /v1/jobs/{id}/control[?op=]` kartı, `POST /v1/jobs/{id}/control/{op}` işlemi yapar; işlem o an geçerli değilse 409.
   - **Tek tek ürünler** (`app/supply/goods.py`, blok `goods`): katalogdaki ürün adıyla ya da çeşidiyle bulunur; satışta mı, fiyatı, stoğu, değilse nedeni yazar. Sözlükte `goods: look | off | on`; model yalnız ürünün adını `urun` alanına yazar, ürünü çekirdek kişinin kendi kataloğunda bulur. Tam uymayan ürün için toplu işlem sorulmaz, yakınları seçilmek üzere dizilir; tek onayla en çok 200 ürün değişir. Çekilen ürün (`config.off` ve ilanda `supply.off`) katalog yenilense ya da başka tedarikçide bulunsa da kendiliğinden geri gelmez. `GET /v1/goods?job=`, `POST /v1/goods` `{items: [{job, sku}], on}`. Alış fiyatı ne ekrana ne modele gider.
   - **İşletme araçları** da sayfasına gitmeden görünür: `destinations.json` içinde `act` yazan yer (stok, kampanya, müşteri, izin, defter, iş emri, paket) o aracın okuma eylemini çalıştırır. Kampanya sohbetten başlatılır, duraklatılır ve bitirilir (`promo.list`, `promo.add`, `promo.set`); indirimi kişi söyler, model önermez, başlamadan onay sorulur.

## 2. Kart zarfı (CardEnvelope)

Model yalnızca bu şemaya uyan JSON üretir. Çekirdek doğrular; geçersiz kart gösterilmez (bkz. Bölüm 5).

```json
{
  "schema_version": "1",
  "card_id": "uuid",
  "intent_id": "uuid",
  "audience": "requester | provider",
  "role_scope": "string (kullanıcının etkin rolü)",
  "title": "string (<= 80)",
  "subtitle": "string (<= 140, opsiyonel)",
  "prefill": { "<component_id>": "<değer>" },
  "components": [ { "...": "Bölüm 3" } ],
  "actions": [ { "id": "submit", "kind": "submit | back | skip | confirm", "label": "string (<= 30)" } ],
  "expires_at": "ISO-8601",
  "provenance": { "source": "model | recipe", "recipe_id": "uuid | null", "model": "string", "prompt_version": "string" }
}
```

Kullanıcı cevabı:

```json
{
  "card_id": "uuid",
  "answers": { "<component_id>": { "value": "...", "state": "answered | other | unknown | skipped", "other_text": "string | null" } },
  "action": "submit"
}
```

Kural: `actions` yalnızca `kind` belirtir. Düğmenin hangi araca bağlandığını ve eylem seviyesini (L0-L4) çekirdek, niyetin durumundan türetir. Model bunu belirleyemez.

## 3. Bileşen kataloğu (15)

Ortak alanlar: `id` (kartta benzersiz), `type`, `label` (<= 80), `required` (bool), `help` (<= 140, opsiyonel).

| Tip | Amaç | Özel alanlar | Cevap tipi |
|---|---|---|---|
| `single_select` | Tek seçim (çip) | `options[{id,label}]` (<= 16), `allow_other` | option id |
| `multi_select` | Çoklu seçim | `options` (<= 10), `max_select` | option id listesi |
| `range` | Aralık seçimi (kaydırıcı veya basamaklı aralıklar) | `min`, `max`, `step`, `unit`, `buckets` (opsiyonel) | `{from,to}` |
| `number` | Kesin sayı (yalnızca gerekince; satan tarafta tek tutar) | `min`, `max`, `unit`, `later_label` (opsiyonel tek kaçış, ör. "Fiyatı sonra konuşalım") | sayı |
| `date` | Tek gün | `min`, `max` | tarih |
| `date_range` | Gün aralığı | `min`, `max` | `{from,to}` |
| `slot_picker` | Saat/zaman dilimi seçimi | `slots` (çekirdekten gelir), `multi` | slot id listesi |
| `capacity_picker` | Kişi/adet kapasitesi (rezervasyon) | `min`, `max` | sayı |
| `location` | Konum/semt (harita veya liste) | `radius_options` (boş liste: yarıçap sorulmaz; satan / sunan taraf) | `{area_id, radius}` |
| `photo_upload` | Kamera veya galeri | `max_files` (<= 8), `hint` | dosya referansları |
| `text` | Serbest metin (kartta en çok 1, opsiyonel) | `max_len` (<= 280) | metin |
| `contact_pick` | Rehberden tek tek kişi seçimi | `max_contacts` (<= 5), `purpose` | kişi referansları |
| `comparison` | Vekilin tek önerisi; tüm teklifler "Hepsini göster" altında | `quotes` (çekirdekten, öneri ilk), `highlight` (önerilen teklif id), `reason` (≤200, çekirdeğin gerekçesi) | seçilen teklif id (öneri seçili gelir) |
| `confirm` | Son özet ve onay | `summary_fields` (çekirdekten), `consequence` | `confirmed: bool` |
| `market_signal` | Değer/fiyat bilgisini gösterme (yalnızca gösterim) | `signal` (çekirdekten: aralık, örnek sayısı, tarih, kaynak türü, güven) | cevap almaz; "Teklif topla" eylemi sunabilir |

`photo_upload` dosyayı karta koymaz: resim işe eklenir (093), kart yalnız duran kimlikleri bildirir. Uçlar: `GET /v1/jobs/{id}/photos` → `{photos, max, blocked}`; `POST` (gövde JPEG, en çok 400 KB, uzun kenar 1600) sona ekler; `PUT {ids}` sırayı yazar, listede olmayanı siler. Yayındaki kaydın `photos` alanı her değişiklikte güncellenir. Resim her tür ve işlemde yayın adımında da eklenir; cevap özetinde ve teklif bağlantısında yer almaz.

Adımlı iş (137): `GET /v1/jobs/{id}/steps` → `{goal, status, planned, items[{id, what, how, who: system|me|other, by, state: todo|done|failed, ready, due, waits[], result, links[], child, ops[]}], run, done}`; `run` sırası gelen sistem adımıdır, ekran onu kendiliğinden çalıştırır. `POST` `{op, step, note}`; op: `plan`, `run`, `redo`, `done`, `failed`, `undo`, `start` (başkasının adımı için kendi işini açar), `met` / `unmet`. Sırası gelmeyen ya da bitmiş adımda 409. Adımları model önerir, sırayı ve bitişi çekirdek tutar; bitmiş adım değişmez.

Adımlı işin sohbeti: kişi işi bırakırsa (`vazgec`) işi çekirdek kapatır, model "kapattım" diyemez. Hiçbir adımı bitmemiş iş hemen kapanır (`closed`), ilerlemesi olan bir kez sorulur (`ask_close`), yine "kapat" denirse kapanır. Aynı kural bütün işlerdedir (sayfa kurma, ilan, belge, plan, teklif; `app/agent/jobs.py` `give_up`): yalnız bırakma sözü yazıldıysa ("iptal", "bu işi kapat"; `db/seed/destinations.json` `quit`) model beklenmez; yayındaki kayıt, gelen teklif, biten adım ya da yazılmış belge varsa bir kez sorulur, "evet" ya da yeniden "kapat" kapatır. Sözü model yorumladıysa (sayfa kurma ve sonrası) her zaman sorulur: "şimdilik kalsın" kapatmak değildir. Tek başına "kapat" yayındaki işte (sayfa, ilan, katalog) yalnız pencereyi kapatır (`leave: true`, `intent_id` dolu; ne olduğu ana ekranda yazar), yayın sürer; işin kendisi "iptal" ya da "işi kapat" ile, sorulup kapanır. Bu sözler ürün araması sayılmaz. İş başka bir şeye dönüşürse (`baslik`) adı, hedefi ve adımları birlikte değişir. Kişinin kendi adımı yalnız sayfa kurmayı başlatabilir (`yol: offer_booking`); sayfa yayına çıkınca adım biter.

İlan metni: `POST /v1/jobs/{id}/text` `{op, text, field, value}`; op: `suggest` (öneri; aynı bilgilerle model ikinci kez çağrılmaz), `again` (onaylı metni yeniden yaz; yenisi onaylanana kadar eskisi yayında kalır), `use` (ekranda görülen metin aynen geri gönderilir, uyuşmazsa 409), `write`, `off`, `on`, `answer` (eksik bilgi; `value` yoksa geçildi ve bir daha sorulmaz), `place` (`city`, `district`; listede olmayan il 422). Yanıt ve `GET /v1/jobs/{id}/match` › `visibility.text`: `{state: none|draft|on|off, text, lines, by, want, gaps, note, redo, search: {title, description, place}}`; `search` arama sonucundaki görünümdür; `want` doğruysa tarayıcı `suggest` ister, `gaps` kart bileşenidir (`single_select`, `multi_select`, `number`). Sayfa tanıtımı: `POST /v1/jobs/{id}/booking/intro` `{setup}` → `{text, lines}`, hiçbir şey yazmaz.

Ürün ilanı: türün `listing` kaydı `{face, name[], nouns[], options[], fields[], condition{field, schema}}` (097, üstten miras). `preview.product` ve yayındaki kaydın `product` alanı: `{tag, act, price{value, amount?}, options[{id, label, values[]}], facts[], condition?}`; `visibility.product` yalnız sahibine: `{nouns[], price{label, amount}}`. `POST /v1/jobs/{id}/product` `{noun | own, price}` adı ya da fiyatı değiştirir, yayındaki ilan da güncellenir; yanıt `{preview, product, text}`. Ekran bloğu `product` `{text, tag, price, amount, options[], pick, button, meta}`, bu düzende `header` yerine gelir.

Salt gösterim için `info` (kısa metin, düğmesiz) kullanılabilir; cevap almaz.

Kural: Katalog dışı bileşen, HTML, betik, bağlantı veya görsel URL'si içeren kart reddedilir.

## 3b. Ekran zarfı (ScreenEnvelope) ve blok kataloğu

Soru kartı dışındaki ekranları da sunucu kurar, tarayıcı yalnız çizer (`app/screens`). Bir ekran, izinli blok kataloğundan blokların sıralı listesidir:

```json
{ "schema_version": "1", "screen": "listing.business", "place": "page | chat | panel | jobcard",
  "head":   [ { "type": "header", "id": "head", "text": "Selin Kuaför", "subtitle": "Kuaför · İlkadım" } ],
  "blocks": [ { "type": "booking", "id": "booking", "title": "Randevu al", "emphasis": "primary", "data": { } } ] }
```

Blok tipleri: `header` (istenirse `logo` ve `cover`: yüklenen görselin kimliği, yanında `logo_src`/`cover_src` okunur adresi `/gorsel/<ne olduğu>-<kimlik>.jpg` ve `logo_alt`/`cover_alt` açıklaması; `sign`: ad tabelada durur, `scene`: tabelanın üstündeki tür × işlem sahnesi, `/sahne/<kimlik>.svg`), `photos` (tekil ilanın resimleri: `items` görsel kimlikleri, en çok 8, ilki kapak; `alt` ilanın adı; varsa sahnenin yerini alır), `product` (ürün ilanının başı: `text`, `tag`, `price`, `options`, `button`; `crumbs`: türünün giriş sayfaları, `seller`: satıcının rolü ve yeri, sipariş açıksa doğrulanmış unvanı; `opens`: düğmenin açtığı blok, ör. `order`), `details` (ürün bilgileri kartı: `text` ve `rows`), `rating`, `text`, `facts`, `contact` (işletmenin açtığı telefon ve adres), `calls` (sayfanın başındaki düğmeler: açık modüllerin `call` sözü ve varsa arama), `offerings` (kalemin `call` alanı: onu isteyebileceği ilk modülün düğmesi; `photo`: kalemin görseli, `photo_src` ve `photo_alt` onun adresi ve açıklaması), `notice`, `links`, `guide` (rehberdeki işletmeler; dokununca penceresi açılır), `action`, `booking`, `rental`, `order`, `message`, `reviews`. Ortak alanlar: `id`, `title`, `emphasis` (primary | normal | quiet).

Kurallar:
1. Katalog dışı tip, fazla alan veya site dışı bağlantı içeren blok ekrana girmez (yalnız o blok düşer).
2. Hangi bloğun görüneceğine ve sırasına ekranı kuran katman (`compose.py`) karar verir: olmayan bölüm görünmez, sahibinin yetenek sırası korunur, ilk yapılabilecek öne çıkar, mesaj sona yakın gelir. İleride model yalnız bu listeden sıra/vurgu önerebilir.
3. Yetenekler modüldür (`modules.py`): yeni bir yetenek kendi bloklarını üretir; tarayıcıya yeni blok tipi gerekmedikçe kod eklenmez.
4. Blok verisi yalnız herkese açık alanları taşır (kimlik ve iletişim yok).
5. Panelim de bir ekrandır (`place: "panel"`, `GET /v1/me` → `screen`): seni bekleyenler (`alert`) en üstte, yalnız içeriği olan bölümler; etkin rol işletmeyse işletme bölümleri, değilse kendi işlerin önce. Ana ekrandaki dokunulacak cümleler (`starters`) açık modüllerin eylemlerinden gelir (`Act.say`); `role_starters` aynı cümleleri sayfanın rolüne göre verir. Ana ekran seçili rolün cümlelerini ve önerilerini gösterir (`GET /v1/home/suggestions?rol=`); rol verilmezse ("Tümü") hepsi gelir. Rol seçilince aynı bilginin yalnız o role ait olanı sağda açılır (`GET /v1/roles/{key}`): orta kısım o rolün sohbeti ve önerileridir, sağ taraf ayrıntısı. Henüz kaydı olmayan araç gizlenmez, ne işe yaradığıyla listelenir (`more`); sayfanın yeteneğine uymayan ya da meslek kısıtıyla kapalı olan çıkmaz.
6. Panel blokları (`roles`, `jobs_summary`, `my_bookings`, `my_orders`, `memories`, `usage`, `guest_save`) yalnız sahibine döner; herkese açık sayfada kullanılmaz.

## 3c. Modül kaydı

Her iş alanı tek bir kayıtla tanımlanır (`app/modules/registry.py`): anahtar, ad, tür (`page` sayfa yeteneği · `business` işletme aracı · `personal` · `admin`), tek satır tanım, formdaki seçeneğin sözleri (işletme ve rol sayfası için ayrı), asistana örnek cümleler, sahibi olduğu araçlar (§8), gerektirdiği migration'lar ve sayfada ürettiği bloklar (§3b).

Bu kayıttan üretilir, başka yerde sabit liste tutulmaz: sayfa yetenekleri (`Setup.capabilities`), kurulum formundaki "ne yapabilsin?" seçenekleri, model istemindeki yetenek tanımları ve modelin önerisinin süzgeci, kayıt sayfasındaki bloklar. `GET /v1/modules` kayıtlı modülleri (veri içermeden) listeler. Bir modülün bildirdiği her araç kayıtlı olmalıdır (test denetler).

## 3d. Asistanla yönetim (modül eylemleri)

İşletmesi olan kullanıcı sayfasını sohbetle yönetir ("bekleyen randevularım", "süzme bal stoğum bitti", "sayfamı kapat"). Modüller sohbetten çağrılabilen eylemleri kayıtta bildirir (`Module.actions`: ad, tanım, `write`, argümanlar); çekirdek karşılıkları `app/assistant/actions.py`.

1. Model yalnız bu kullanıcının açık modüllerinin eylemlerini görür (`eylemler`) ve en çok 3 adımlık plan önerir (`kind: "manage"`, `steps`). Listede olmayan eylem düşer.
2. Okuma eylemleri hemen çalışır, sonucu sohbete blok olarak konur (§3b, `place: "chat"`).
3. Yazma eylemleri çalışmaz: çekirdek argümanları denetler (kalem adı sayfanın listesinde mi, adet geçerli mi), planı saklar ve sohbete `plan` bloğu koyar. Plan yalnız kullanıcının "Onayla" dokunuşuyla, bir kez ve 2 saat içinde çalışır (`POST /v1/assistant/plans/{id}`); çalışırken durum yeniden denetlenir. Model izin veremez.
4. Şartlar değişmişse asistan onları kullanıcı adına onaylayamaz; kullanıcı sayfasında onaylar.

## 3e. Kurulum: kısa kart adımları ve modül önerisi

İşletme ya da rol sayfasının kurulumu tek büyük form değildir; kısa kart adımlarıdır (`app/screens/setup.py`).

1. Adımlar modül kaydından gelir: ortak adımlar (`page`, `caps`, `offer`, `place`, `publish`) her sayfada; modül adımı yalnız o yetenek açıkken (`Module.setup`: randevu → `hours`, `booking`, `team`; sipariş → `delivery`). Yeni bir modül kendi adımını kayıtta bildirir.
2. `GET /v1/jobs/{id}/booking` her adımı başlığı (sayfa türünün diliyle), koşulu (`needs`), tek satır özeti ve tamam olup olmadığıyla verir (`steps`).
3. Yeni sayfa adım adım ilerler; "İleri" yalnız o adımı denetler, "Yayınla" adımı seçimlerin özetini ve şartları gösterir. Yayındaki sayfada kullanıcı adım özetlerini görür ve yalnız değiştireceği adımı açar.
4. Öneri: tür ve cümle için önerilen yetenekler (`suggested`; katalogdaki türün yetenekleri + modülün uyum kökleri `Module.fits`). Model çağrılmaz, yalnız öneridir; kullanıcı kartta seçer. Modelin sohbetten anladığı yetenekler (§3c) öneriden önce gelir.

## 3f. İşletme alanı: üyelik ve izinler

İşletme alanı, işletmenin yayındaki sayfasıdır. Sahip kişi davet eder; davet edilen kendi hesabıyla (doğrulanmış numara) katılır (`db/migrations/016_members.sql`, `app/workspace`).

1. İzinler açık listedir ve modül kaydından gelir (`Module.perms`: `booking.read`, `booking.write`, `order.read` ...). Rol (yönetici, çalışan, muhasebeci) yalnız hazır izin setinin adıdır; karar izinle verilir. Yazma izni okumayı da getirir. Muhasebeci yalnız görür, erişimi süreli (30/90/365 gün).
2. Davet tek kullanımlık bağlantıdır (`/davet/<token>`, 7 gün; ham token saklanmaz). Sahip bağlantıyı kendisi paylaşır; platform mesaj göndermez.
3. Üye işletme verisini tablodan okuyamaz (RLS varsayılan-red); yalnız `core.member_*` fonksiyonlarıyla, izin ve süre içinde. Çalışan ekipteki bir kişiye (011 `resources.key`) bağlıysa yalnız onun randevularını görür ve yanıtlar.
4. Randevu kararı tek kuraldır (`core.decide_booking_as`): sahip ve izinli üye aynı denetimden geçer; olay kaydında kararı veren kişi (`actor_node_id`) durur.
5. Müşterinin bıraktığı ad ve numara yalnız yanıtlayabilen üyeye görünür. Model üye davet edemez, izin veremez, kimseyi çıkaramaz; asistan yalnız ekibi gösterir (`team.members`).

## 3g. Platform yönetimi

Yönetici ayrı bir roldür; kullanıcı verisini varsayılan olarak görmez (`db/migrations/017_admin.sql`, `app/admin`, `/yonetim`).

1. Yetki alanları: `trust` (şikayet, kaldırma, itiraz, dört göz), `catalog` (yeni türler), `finance` (model maliyeti, fiyat ve kredi politikası), `owner` (yöneticiler, denetim izi). Ekran yalnız yöneticinin alanlarındaki bölümleri gösterir; denetimi veritabanı yapar (`core.admin_need`). İlk yönetici yalnız veritabanından eklenir; sonrakileri `owner` ekrandan ekler (madde 7).
2. Şikayet: numarası doğrulanmış kullanıcı herkese açık sayfayı ya da yorumu nedeniyle şikayet eder (günde en çok 10; kendi içeriğini değil). Şikayet edenin kimliği içerik sahibine gösterilmez.
3. Karar: kaldır / yerinde değil / (itirazda) geri aç. Gerekçe zorunlu, içerik sahibine bildirilir. Kaldırılan sayfa yeniden yayınlanamaz; sahibi itiraz eder. İtirazı, kaldıran yönetici inceleyemez. Kendi içeriğinde ya da kendi şikayetinde karar verilemez.
4. Dört göz: toplu ve geri dönüşü zor işler (bir kişinin tüm sayfalarını kaldırma) biri isteyip başka bir yönetici onaylayınca çalışır.
5. Denetim izi (`core.admin_log`) yalnız eklenir; süper kullanıcı dışında kimse (n3_admin ve SECURITY DEFINER fonksiyonlar dahil) değiştiremez.
6. Model yönetici kararı vermez; bu modülde model çağrılmaz.
7. Kullanıcılar ve ayarlar (069, `/yonetim/ayarlar`): `owner` yönetici ekler, yetkisini değiştirir, çıkarır; kendi yetkisine dokunamaz, gerekçe zorunludur, yeni yetki yalnız telefonu doğrulanmış kişiye verilir. Kişi yalnız tam numara ya da hesap kimliğiyle bulunur; ada göre arama ve kullanıcı listesi yoktur, her arama kayda geçer. Fiyat ve kredi politikasını bir `finance` önerir, başka bir `finance` onaylar ya da gerekçeyle reddeder; onay yalnız ekranda görülen öneriye geçerlidir (öneri değiştiyse 409). Fiyat kalemleri sözlükten gelir. Türe göre fiyatta üst türün tutarı alt türlere geçer, en yakın tür kazanır; hiçbirine uymayan ve "listede olmayanlar" tutarı da yazılmamış tür için kalem satışa kapalıdır (070). Kalemin neye göre fiyatlanabileceği de sözlüktedir (`basis`).
8. Ödeme kuruluşu ayarı (073, `/yonetim/ayarlar`): asıl ve yedek kuruluş, açık/kapalı, test modu ve ödeme şekilleri veridir; iki finans yöneticisiyle açılır, tek finans yöneticisiyle kapatılır. Kuruluş ve şekil adları `db/seed/payments.json` sözlüğünden gelir. Okuma tek yerdendir: `core.payment_settings()` (gizli bilgi içermez; onaylı ayar yoksa `NULL`, o zaman `.env`). Anahtarlar yalnız `.env`'dedir; ekran değerini değil, tanımlı olup olmadığını gösterir. Test modundaki kuruluş yalnız yöneticiye açılır. Doğrudan havale (074): aynı ayarın isteğe bağlı `transfer` bölümü `{enabled, iban, holder, bank, wait_days, qr}` şirketin banka hesabıdır; `core.payment_settings()` karekodu vermez, hesabı siparişi açan ekran `core.transfer_account()` ile okur. Ödeme adımındaki şekilde `direct: true` "kuruluş formu yok" demektir; sipariş yanıtı `{merchant_oid, checkout: {kind: "transfer"}, transfer: {holder, iban, bank, amount, code, until, sent, qr, closed}}` olur ve kredi yalnız `core.admin_transfer_decide` ile yazılır.
9. Kredi paketleri (075, `/yonetim/ayarlar`): kredi politikasının `packages` dizisi `[{amount_kurus, open, notes}]`; en çok 8 paket, pakette en çok 6 düz metin madde (2-80 harf), tutarlar farklı, en az biri açık. Sıra dizinin sırasıdır. `packages_kurus` bundan üretilir ve satıştaki paketlerin tek okuma yeridir; paketin kimliği tutarıdır. Paketler ve koşullar ayrı parçalar olarak önerilir, onay `credit-policy/decide` ile aynıdır. İade ve geçerlilik süresi madde olarak yazılmaz, politikadan okunur. Hediye kredi (077): pakette isteğe bağlı `bonus_kurus` (0 ile tutar arası). Siparişte `core.payments.bonus_kurus` olarak saptanır, ödeme geçerli olunca defterde ayrı `bonus` partisi olur; istemci hediye tutarı göndermez.
10. Ücretli adımı doğrudan ödeme (076 "yükle ve hemen harca"): kredi yetmezse kullanıcı paket seçmez, `POST /v1/jobs/{id}/pay` ile yalnız adımın tutarını öder. İstek yükleme isteğiyle aynıdır, ek olarak `accept_visibility` taşır; tutar güncel değilse, kredi yetiyorsa ya da iş zaten yayındaysa 409 döner. Yöntem verilmezse yalnız özet döner, hiçbir şey yazılmaz. Ödeme geçerli olunca ücret ve yayın aynı işlemde yapılır; yapılamazsa tutar kredi olarak kalır. `GET /v1/credit/payments/{sipariş}` bu ödemelerde `intent_id` ve `published` verir. Aynı ücret krediden ve ödemeden iki kez alınmaz (tek defter anahtarı).
11. İlk X yayın ücretsiz (090): her fiyat kuralında isteğe bağlı `free_first` (1-1000 tam sayı). Yalnız bir işlemin ücretli adımında kullanılan kalemde önerilebilir (ekranda `free_quota: true`), yoksa 422. Yayın adımının ücret görünümünde hak varsa `state: "free"`, `free_first`, `free_left` ve `note` gelir, tutar gelmez. Yayınla aynı işlemde `core.fee_waive` hakkı yazar (`core.fee_waivers`: hesap, kalem, iş, alınmayan tutar, sürüm); hak o arada bittiyse 409. Hakla yayınlanan iş süresi içinde `state: "paid", waived: true` görünür ve yeniden yayında hak harcamaz.
12. Paketin içeriği ve satış koşulları (091): `packages` öğesinde isteğe bağlı `name` (2-40), `intro` (2-120), `badge` (2-24), `highlight`, `hidden`, `first` (yalnız `true` yazılır; öne çıkan paket tektir), `from`, `until` (YYYY-AA-GG, iki gün de dahil), `for` (`["person"]` ya da `["org"]`), `limit` (1-100, hesap başına), `stock` (1-100000, toplam), `rights` (`[{price_key, count}]`, count 1-1000) ve `rights_days` (1-3650). Hakkı verilebilen kalemler `core.fee_right_units()`'tan gelir, başkası 422. Koşula uymayan sipariş 409 (N3K08). `GET /v1/credit?paket=<kuruş>` yalnız bağlantıyla satılan paketi de getirir; pakette `rights`, `terms`, `block` (alınamıyorsa nedeni), kökte `rights` (kalan haklarım) bulunur. Hak yayın adımında `free_left` olarak görünür; `POST /v1/sponsored` hakla gelecek günü `expected_free` olarak geri gönderir, o arada değiştiyse 409. Yüklemede `refund` iade edilecek tutar, `rights_used` düşülen bedeldir.
13. Hakkın fiyat sınırı (092): `rights` öğesinde isteğe bağlı `max_kurus`; aynı kalem farklı sınırlarla yazılabilir (en çok 12 satır). Fiyatı türe göre değişen kalemde sınırsız ya da hiçbir türü kapsamayan öneri 422. Yayın adımında kullanılabilir hak `free_left` sayılır; hak var ama ücret sınırı aşıyorsa `state: "due"` ile `limit_note` gelir. `GET /v1/sponsored` sayfa başına `free_days` verir (kökteki `free_days` kalktı). Yönetim görünümünde hak seçenekleri `varies` ve `types` (tür, kuruş) taşır; sınırsız kalmış açık uçlu pakette `warn` gelir.

14. Mesleki belge (138, `app/licenses.py`): kişi ya da kurum belgesinin adını, numarasını ve veren kurumu sohbetteki `license` bloğunda yazar (`GET/POST /v1/me/licenses`, `GET /v1/me/licenses/hint`, `DELETE /v1/me/licenses/{id}`); `trust` yöneticisi veren kurumun kaydına bakıp gerekçeyle karar verir (`POST /v1/admin/licenses/{id}`). Onay ücretsizdir. T.C. kimlik numarası alınmaz, numara modele gitmez ve başkasına dönmez. Onaylı ve süresi geçmemiş belge sayfada, listede (`documents`) ve ilgi bildiriminde yazar; sıralamaya girmez. Meslekte hangi belge olduğu tür kaydındaki `license` alanındadır (`label, hint, doc, by, url, check`); yazmayan türde bir kez modele sorulur ve `core.license_hints` tablosunda durur, hiçbir yayını engellemez. `check: true` olan türde sayfa belge onaylanana kadar taslakta bekler (yanıtta `published: false`, `waiting`); yayındaki sayfa kapanmaz. Adımlı işte `route: "license"` olan adım bu kartı açar, belge onaylanınca biter.
15. Onaylı hesaba özel paket (138): kredi paketinde `for: ["licensed"]`. Yalnız geçerli onaylı belgesi olan hesap alır; süreli haklarıyla (`rights`, `rights_days`) yıllık üyelik olur. Tutar ve haklar paket formundan önerilir.
16. Müşteri kaydı ve hediye izni (139, `app/credit/gifts.py`): `billing` içinde `district` ve `phone` (E.164) da olur; telefon ödeme gövdesindeki `phone`dan yazılır, fatura kesilince ya da ödeme düşünce kayıttan silinir. `gift_ok: true` ödeme başlatılırken (`method` ile) ad, telefon ve adresi şifreli kaydeder; `GET /v1/credit/gift` `{open, given}`, `DELETE /v1/credit/gift` izni geri alır, `GET /v1/admin/gifts` (finance) izin verenleri döner ve denetim izine yazar.

## 3h. Müşteri defteri (CRM)

1. Defter ayrı bir kişi kaydı tutmaz: randevu, kiralama ve siparişlerde müşterinin işletmeye bıraktığı ad ve numaradan müşteri başına kendiliğinden oluşur (RLS: yalnız işletme). İşletme yalnız not, etiket ve takip tarihi ekler (`018_crm.sql`, `app/crm`).
2. Tutar yalnız işletmenin yazdığı fiyatlardan toplanır; fiyatı eksik kalemli iş toplama girmez. Model tahmin etmez.
3. Hesaplanan işaretler (Yeni, Düzenli) işletmenin etiketlerinden ayrıdır.
4. Defterden çıkarma (KVKK): not, etiket ve takip silinir; müşterinin yeni bir işi gelene kadar defterde görünmez. Randevu/sipariş kaydı işin kendisi için kalır.
5. Toplu mesaj yoktur (ticari ileti izni İYS gerektirir). Arama ve WhatsApp tek tek, işletmenin kendi cihazından.
6. Asistan: `crm.customers`, `crm.follow_ups` (okuma), `crm.note` (yazma, onay kartıyla; müşteri adı defterde tek kişiye uymalı, uymazsa sorar).

## 3i. İzin ve çalışma planı (İK)

1. Çalışma planı ayrı bir kayıt değildir: ekipteki her kişinin günleri ve saatleri sayfanın randevu ayarındadır (`resources[].days/open/close`). Yalnız istisna tutulur: bir kişinin izni ya da bütün işletmenin kapalı günü (`019_hrm.sql`, `app/hrm`).
2. Sahip izni ve kapalı günü doğrudan ekler (onaylı). Ekipte bir kişiye bağlı çalışan izin ister; sahip ya da `hrm.write` izinli üye onaylar. Kimse kendi isteğini onaylayamaz. Model izin onaylayamaz; asistanın `hrm.leave_add` eylemi onay kartıyla çalışır.
3. Onaylı izin günleri sayfanın randevu ayarına işlenir (`off`); `core.booking_slot_ok` o günleri kapatır, müşteri o gün o kişiyi (kapalı günde işletmeyi) seçemez. Sayfa yeniden kaydedilince `core.leave_apply` günleri yeniden işler.
4. Var olan randevular kendiliğinden iptal edilmez; onayda o günlerdeki randevu sayısı söylenir, müşteriyle işletme konuşur.
5. Sebep metni tutulmaz, yalnız tür (yıllık, mazeret, diğer, kapalı). Sağlık bilgisi (rapor) istenmez (KVKK özel nitelikli veri).
6. Asistan: `hrm.week`, `hrm.leaves` (okuma), `hrm.leave_add` (yazma, onay kartıyla; kişi adı ekipte tek kişiye uymalı). Modele bugünün tarihi ve ekipteki adlar verilir; tarih ve kişi çekirdekte yeniden denetlenir.

## 3j. Stok ve tedarik (ERP-lite)

1. Stoğun kendisi sayfanın sipariş ayarındadır (`attributes.order.items[].stock`); müşteri o adede göre sipariş bırakır (012). Her değişiklik `core.stock_moves` defterine bir hareket olarak yazılır ve güncellenmez (`020_stock.sql`, `app/stock`).
2. Hareket türleri: sipariş onayı (−) ve onaylı sipariş iptali (+) tetikleyiciyle; mal geldi (+), fire (−), sayım (stok = adet) işletmenin dokunuşuyla; sayfa formundan elle değişiklik fark olarak. Stok eksiye düşmez. Sınırsız kalem yalnız sayımla takibe girer.
3. Kalem başına "az kaldı" sınırı ve tedarikçi işletmenindir. Uyarı, bekleyen siparişler düşülmüş alınabilir adede bakar.
4. Tedarikçi defteri yalnız işletmenindir. Platform tedarikçiye mesaj göndermez: işletme hazır metni kendi cihazından (WhatsApp) yollar. Metin adet önermez; adedi işletme yazar.
5. Birim maliyet yalnız işletmenin yazdığıdır; model maliyet ya da fiyat tahmin etmez.
6. Asistan: `stock.levels` (okuma), `stock.move` (yazma, onay kartıyla; kalem adı sayfada tek kaleme uymalı). `order.set_stock` sayıda sayım hareketi yazar.

## 3k. Ajanlara açık yüz (A2A)

1. Her modül başka ajanlara açtığı yüzleri kaydında bildirir (`Module.faces`; `app/modules`). Bir işletme sayfasının ajan kartı (`/a2a/is/<id>/.well-known/agent-card.json`, A2A protokol 0.3) sayfada açık modüllerin yüzlerinden üretilir; sabit liste yoktur. Platform kartı: `/.well-known/agent-card.json`.
2. Yüz türleri: `read` (sayfada zaten herkese açık bilgi: işletme bilgisi, müsaitlik, ürünler ve stok, boş günler, yorumlar) hemen yanıtlanır; `request` (randevu, sipariş, kiralama, mesaj) bağlayıcı işi yapmaz: çekirdek girdiyi denetler (hizmet var mı, saat boş mu, adet yeter mi) ve insanın açıp kendisinin göndereceği sayfa bağlantısını döner (`needs_human`). Otomatik kabul yoktur.
3. Uç: `POST /a2a/is/<id>`, JSON-RPC 2.0 `message/send`. Yalnız veri parçası işlenir (`{"kind": "data", "data": {"skill", "input"}}`); girdi sıkı şemayla doğrulanır, fazla alan reddedilir. Metin parçası işlenmez: dış ajanın metni modele gitmez, bu yolda model hiç çağrılmaz (dış içerik veridir).
4. Boş olmayan saat/gün/adet hata değil sonuçtur (`unavailable`). Kimlik ve iletişim bilgisi hiçbir yüzde dönmez; fiyat yalnız işletmenin yazdığıdır.
5. Yalnız bağlantıyla açılan (özel nitelikli rol) sayfaların kartı yoktur. Hız sınırı IP başına.
6. Bağlantı açılınca sayfa sabit bir uyarı gösterir ("istek henüz gönderilmedi"); adresten gelen metin gösterilmez.

## 3l. İş sohbeti (oda)

Talep eden ile karşı taraf işin içinde yazışır (`db/migrations/038_rooms.sql`, `app/rooms`, `app/web/static/room.js`).

1. Oda = (iş, karşı tarafın düğümü). Ayrıca açılmaz: karşı tarafa bağlantı (teklif, adım ya da oda bağlantısı) gittiği anda vardır. Talep eden işin odalarını `GET /v1/jobs/{id}/rooms` ile görür (son mesaj, okunmamış, teklif verdi mi, bağlantıyı açtı mı); karşı taraf aynı `/q/{token}` adresinden girer.
2. Akış işin olaylarından kurulur: `room_msg`, bu kişinin teklifi (`quote_submitted`), eşleşme adımları (035), numara paylaşımı (`room_contact`, yalnız kendi paylaşımı görünür), kapatma (`room_blocked`) ve işin kapanışı. Sıradaki adımın onay düğmesi o anki eşleşme durumundan çizilir; karşı taraf adımı teklif bağlantısından da onaylar.
3. Mesaj en çok 1000 karakter; bir taraf karşı taraf cevap vermeden art arda en çok 5 mesaj yazar; oda başına 300 mesaj.
4. Kural katmanı (`app/rooms.scan`): telefon, e-posta, IBAN, bağlantı, kapora/ön ödeme. İletişim bilgisi içeren mesajda gönderene `409` + uyarı döner; `confirm_contact: true` ile gider. Alana ödeme ve bağlantı uyarısı şerit olarak gösterilir. Bağlantılar tıklanmaz.
5. Numara paylaşımı karşılıklıdır: iki taraf da paylaşınca iki numara da görünür.
6. Hazır cevaplar (`chips`) kuraldır: teklifte eksik olan (başlama zamanı, malzeme dahil mi) vekil önerisi olarak işaretlenir. Özet (`POST .../summary`) önce kayıttan kurulur; model yalnız işin metni modele gidebiliyorsa (8.2), konuşma yeterince uzunsa ve çıktısındaki her sayı konuşmada geçiyorsa kullanılır.
7. "Haber ver" (`POST .../nudge`): karşı tarafa yeni oda bağlantısı; saatte en çok 3, bir öncekini geçersiz kılar; teklif ve adım bağlantıları yerinde kalır. Gönderen kullanıcıdır (numarasız `wa.me`).
8. Şikâyet karşı tarafın son (ya da seçilen) mesajlarının kopyasıyla 017 kuyruğuna `message` türünde düşer; yöneticinin "kaldır" kararı odayı kapatır ve süren eşleşmeyi bırakır. Engelleme de aynısını yapar; talep eden engellediyse kullanılmamış teklif bağlantısı düşer.

| Uç (talep eden) | Uç (karşı taraf) | Ne yapar |
|---|---|---|
| `GET /v1/jobs/{id}/rooms/{oda}` | `GET /q/{token}` | Akış, durum, hazır cevaplar (`room`; teklif verilebiliyorsa `card`) |
| `POST .../messages` | `POST /q/{token}/messages` | Mesaj |
| `POST .../contact` | `POST /q/{token}/contact` | Numaramı paylaş |
| `POST .../report` | `POST /q/{token}/report` | Şikâyet |
| `POST .../block` | `POST /q/{token}/block` | Odayı kapat |
| `POST .../nudge`, `POST .../summary` | `POST /q/{token}/step` | Haber ver, özet · adım onayı |

**İşlemin içinden yazışma (115; `db/migrations/115_work_rooms.sql`, `app/rooms/work.py`).** İki tarafın da hesabı olan kayıtta oda = (kaydın türü, kaydın kimliği). Tür bugün `order` ya da `booking` (kiralama dahil); yeni kayıt türünün tarafları yalnız `core.work_room` işlevine eklenir. Uçlar iki tarafa aynıdır, kim olduğu oturumdan okunur; taraf olmayana 404 döner.

| Uç | Ne yapar |
|---|---|
| `GET /v1/talks/{tür}/{kimlik}` | `room` (`side`, `counterpart`, `about`, `open`, `items`) ve `chips`; okundu işaretler. `items` içinde mesaj `msg`, kaydın adımı `record` |
| `POST .../messages` | Mesaj (1000 karakter, konuşma başına 300) |
| `POST .../report` | Şikâyet (017 kuyruğu, karşı tarafın son 10 mesajı) |

Sipariş ve randevu satırlarındaki `unread` konuşması olan kayıtta sayıdır (0 da olur), konuşması olmayanda yoktur. Okunmamış mesaj Panelim'de uyarı olarak çıkar ve `/panelim?konusma={tür}-{kimlik}` ile konuşmayı doğrudan açar.

**Tedarikçi kataloğu (116; `app/supply`).** İşlemin akışı `catalog`'dur; kartı yoktur, iş ekranı kendi görünümünü çizer (işte `catalog: true`). XML bağlantısı taşıyan ya da katalog isteyen mesaj (`feed_fields.json` `say`) kaydedilmeden ve modele gitmeden işi açar; cevaptaki `said` mesajın anahtarsız halidir.

| Uç | Ne yapar |
|---|---|
| `GET /v1/jobs/{iş}/supply` | `state` (`empty`, `reading`, `setup`, `live`, `paused`), `busy`, `error`; kurulumda kategori, alan, örnek; yayında `live`, `held`, `jump`, `drop`, `orders`, `twins` (aynı olabilecekler), `joined` (tek ilanda birleşenler), `thin` (giderler düşünce zarar edenler), `texts` (özgün metin sayıları; `ask`: onaya hazır) |
| `POST .../supply/links` | Bağlantıları şifreleyip saklar, okumayı başlatır. Bağlantı kişinin başka bir kataloğundaysa `moved` o işin kimliğidir, boş kalan iş kapanır |
| `POST .../supply` | Kategori, fiyat kuralı, `percents` (kendi kâr oranı olan kategoriler), `costs` (`ship` TL, `fee` %; gönderilmezse eskisi durur), teslim; `publish: true` satıcının onayıdır (`consent` ister) |
| `POST .../supply/same` | `yes`, `no` (stok kodları): önerilen ürün başka tedarikçidekiyle aynı mı; `no` birleşmiş ürünü ayırır |
| `POST .../supply/check` | Aynı gövde, kaydetmez: `thin` (zarar eden ürün sayısı), `worst` (en çok zarar eden üç ürün) |
| `POST .../supply/{prices, drop, loss, pause, resume, read}` | Bekleyen fiyatları, azalan dosyayı ya da zararına satışı onayla, durdur, sürdür, şimdi oku |
| `GET .../supply/texts?seed=` | Onay bekleyen özgün metinlerden türlere yayılmış 8 örnek: `name`, `type`, `text`, `open` (Google'a açılır mı). Bilgisi az ürününki fotoğrafında görünenden yazılmış olabilir |
| `POST .../supply/texts` | `ok: true` hazır metinlerin hepsini onaylar (`off`: kullanılmayacaklar, `later`: sonradan gelenler de); `ok: false` onayı geri alır |
| `GET, POST /v1/orders/{sipariş}/supplier` | Satıcı: tedarikçiye girilecek hazır bilgi (adresin açılışı kayda geçer) · "ilettim" |
| `POST .../supply/send` | Tedarikçi ve kargo hesabını bağlar (121): `service`, `key`, `cargo`, `cargo_key`, `desi`, `sender`. Anahtarlar karşı tarafta denenir, şifrelenir, hiçbir cevapta dönmez; boş gönderilen anahtarın kayıtlısı durur. Hizmetler veridir (`db/seed/supply_services.json`) |
| `POST .../supply/send/off` | Hesabı siler; geçilmemiş siparişler elle iletmeye döner |
| `POST /v1/orders/{sipariş}/supplier/send` | Satıcının onayı: `total` ekranda gördüğü giderdir, değiştiyse 409 |
| `POST /v1/orders/{sipariş}/supplier/retry` | Engel kalktı ya da `desi` (bir adedin desisi) düzeltildi: fiyat, stok ve kargo baştan sorulur, yeniden onaya gelir. Yazılan desi ürünün sonraki siparişlerinde de geçerlidir |

Siparişin iletim durumu satıcının sipariş satırında `supply.send` içindedir: `state` (`check` soruluyor, `ask` onay bekliyor, `label` kargo kodu, `order` sipariş geçiliyor, `sent`, `shipped`, `done`, `held` engel var, `stop`), `buy`, `pack`, `cargo`, `unit` (bir adedin desisi), `fee`, `total`, `left`, `company`, `barcode`, `no`, `error`. Alıcı bunların hiçbirini görmez.

Ürün kaydı: `source = 'supply'`, `source_ref = {katalog}:{stok kodunun özeti}`, `attributes.supply = {feed, job, sku, imgs, sig, face}` (o an satan tedarikçi; `face`: adını ve resmini veren), varsa `gtin`. Bütün tedarikçileri `core.supply_sources`'tadır (118); ilanın sahibine `suppliers` olarak döner. `supply` ve alış fiyatı yalnız satıcıya döner.

## 3m. İşlem penceresi

Bir işin sohbetinden başlayan başka işlem, sohbetten çıkmadan açılır pencerede ilerler (`app/web/static/flow.js`).

1. Ana ekrandaki (ve Panelim'deki) sohbetten başlayan her iş de pencerede açılır: sohbet arkada yerinde kalır, işin kartı durumu ile sohbette görünür. Bir işin kendi sohbetinde başlatma üç yolla olur: sohbete yazılan başka bir istek (model `also` doldurur, çekirdek işi açar, yanıtta `spawned`), yazma kutusundaki "+" ve Bağlam'daki "Başka bir işlem başlat" (`POST /v1/chat` + `parent`). Benzeri zaten açıksa kopyası açılmaz, o iş pencerede açılır. Süren işten vazgeçip başka bir şey isteyen ("iptal ve tişört arıyorum") için "iptal" süren iştir, neyin iptal edileceği sorulmaz: yeni istek ayrı ilerler, süren işi kapatmayı kişi `ask_close` ile kendisi onaylar. İstenen ürün satıştaysa iş açılmaz, ürünler o sohbete gelir (`screen`).
2. Pencerenin içi ayrı bir ekran değildir: aynı iş sayfasıdır (`/is/{id}?pencere=1`, yeni işlemde `/?pencere=1&ust={iş}`). Kartlar, onaylar, L2/L3 kapıları aynı kodla çalışır; yeni işlem türü pencere için ek iş istemez.
3. Pencerenin başlığı çekirdeğin plan adımlarını gösterir ("Aşama 2/6 · Eksik bilgileri tamamlayalım"); adım ilerleyince kendiliğinden yenilenir, dokununca adımların tamamı açılır. İş kapanınca sonucu yazar.
4. Açık pencere adreste durur (`?islem={id}`): yenilemede geri gelir, tarayıcının geri tuşu pencereyi kapatır. İçeride başlayan üçüncü işlem aynı pencerede öne gelir, geri düğmesi öncekine döner. Arka plana dokunmak kapatmaz.
5. İki sayfa `postMessage` ile konuşur; yalnız aynı kaynaktan ve yalnız açık pencereden gelen ileti işlenir. Ana ekran ve `/is/...` `frame-ancestors 'self'` ile döner, diğer sayfalar `'none'`; ödeme ve panel pencerede açılmaz, tam sayfaya geçilir.
6. İş sayfasında "Buradan başlayan işlemler" (`children`) kendi durumlarıyla listelenir; kapanan işlemin sonucu orada kalır.
7. "Pencereyi kapat" gibi bir söz iş açmaz ve kayda yazılmaz: `POST /v1/chat` `leave: true` döner, ekran pencereyi kapatır (tam sayfada ana ekrana döner). Sözler `db/seed/destinations.json` `leave` listesindedir. "Son pencereyi aç" (`reopen` sözleri) son bakılan kaydı açar: ekran son kaydın kimliğini `last` ile gönderir (tarayıcıda yalnız son iki kimlik durur), çekirdek kişinin kendi işi ya da yayındaki bir kayıt olduğunu doğrular, yoksa en son ilerleyen işi seçer ve `resume` ile döner. Başka türlü söylenirse model `son_bakilan` işaretini görür.
8. Yayındaki kaydın sayfasında (ürün, ilan, işletme; tam sayfada ve pencerede) da yazma kutusu vardır. Ekran `record` ile kaydın kimliğini gönderir; model yalnız sayfada herkese görünen bilgileri (`app/agent/onrecord.py`) ve o an açık bölümleri görür. Bölümü model seçer, çekirdek sayfada var mı diye bakar, `to` ile döner, ekran o bölümü açar. Kişi kendi kaydındaysa kaydın işi "bu sayfa"dır; katalog ürününde yalnız o ürün yönetilir.

## 4. İki yüzlü kart

Her niyetin bir **talep eden** ve bir **sağlayıcı** yüzü olabilir.

- `audience = requester`: kullanıcı kartı, bilgi toplar.
- `audience = provider`: magic link ile açılan kısa kart, tek amaç teklif/müsaitlik toplamaktır (en çok 3 bileşen, en çok 30 saniye).
- **Veri minimizasyonu:** Sağlayıcı kartına hangi alanın gideceğini model değil, niyet şemasındaki `share_fields` izin listesi belirler. Kullanıcının özel nitelikli bilgisi (örn. çocuğun sağlık bilgisi) sağlayıcıya, o iş için kesinlikle gerekmedikçe ve kullanıcı onaylamadıkça gitmez.
- Sağlayıcı cevabı `doğrulanmamış` etiketiyle düşer.

## 5. Doğrulama ve yedek

1. Çekirdek zarfı şemaya karşı doğrular: sürüm, tip, uzunluk, benzersiz `id`, katalog içi tip, seçenek sayısı, serbest metin bütçesi, URL/HTML yasağı.
2. Geçersizse **bir kez** model hata mesajıyla yeniden dener.
3. Yine geçersizse kart **kayıtlardan** kurulur (`app/agent/stored.py`); kodda seçenek, soru ya da tür listesi yoktur. Kullanıcı hiçbir zaman boş ekranla karşılaşmaz:
   - Yol belli değilse tek `single_select` (`category`, `decides`): seçenekler etkin işlemlerdir (`kind='action'`; görünen metin `choice`, yoksa `label`). Ön seçim işlemin kendi köklerinden (`words`, `weak_words`), yoksa cümledeki türden bulunur.
   - Yol belliyse işin şablonundaki sorular (§6.1), türünün kayıtlı seçim alanları ve aynı türde başka kullanıcıların en çok verdiği cevaplar sorulur (en çok 2). Kayıt yoksa soru uydurulmaz: tek, isteğe bağlı bir ayrıntı kutusu gösterilir.
4. Cevaplar sunucuda, gönderilen kartın şemasına göre yeniden doğrulanır (istemciye güvenilmez).
5. Bir niyette tur sayısı ve model maliyeti ayardaki bütçeyle sınırlıdır.

6. **Dayanak.** Modelin "bunu biliyorum" dediği değer (`facts`, `prefill`) yalnız kullanıcının yazdığı metinde, verdiği cevapta ya da onayladığı hafızada geçiyorsa bilgi sayılır (`app/agent/settle.py`). Geçmiyorsa soru yine sorulur; değer en çok ön dolgu olur ve modele "bilinen" diye geri gitmez. Tutar yalnız para birimiyle yazıldıysa cümleden alınır.
7. **Tekrar soru yok.** Cevaplanan, gösterilip geçilen ya da kullanıcının cümlede açıkça söylediği soru ikinci kez gösterilmez; aynı seçeneklerle başka sözcüklerle sorulan soru da aynı sorudur. Cümleden alınan cevap (`stated`) özette görünür ve "Düzelt" ile değişir. Kartta yeni soru kalmadıysa model bir kez uyarılır, yine yoksa özete geçilir. Konum yalnız il ve ilçe birlikte yazıldıysa cümleden alınır; yalnız ilçe yazıldıysa ön dolu sorulur.
8. **Yol değişimi.** Yolu belli olmayan işte kullanıcı kendi işini sunduğunu söylerse (kartta seçerek ya da yazarak) aynı iş sayfa kurulumuna geçer; yol sorusu başa dönmez. Yolu belli işte kart cevabı yolu değiştirmez, yalnız kullanıcının yeni mesajı değiştirebilir.

## 6. Seçenekler nereden gelir

Seçenekleri modelin hafızasından üretmek hatalı seçenek riski taşır (örn. var olmayan marka-model-yıl kombinasyonu).

1. **Doğrulanabilir alanlar** (araç marka/model/kasa, telefon marka/model, şehir/semt) için seçenekler `reference_lookup` aracından gelir. Referans veri yoksa model **önerir**, `Diğer` her zaman bulunur ve kullanıcının seçimi ileride referans verisine `proposed` olarak eklenir.
2. **Fiyat ve piyasa değeri** modelin tahmini olarak gösterilmez. Değer yalnızca `price_signal` aracından gelir ve `market_signal` bileşeniyle, aralık, örnek sayısı, tarih, kaynak türü ve güvenle gösterilir. Yeterli veri yoksa kart "yeterli veri yok" der ve **teklif toplamayı** önerir (fiyat keşfi gerçek tekliflerle yapılır). Kullanıcıya yalnızca kendi beklenti aralığı sorulur.
2a. **Deneyimsiz kullanıcı.** Kullanıcı işlemi uzun süredir yapmadığını veya ilk kez yaptığını belirtirse (veya hafıza `proposed` sinyal verirse) kart akışına kısa `info` kontrol listeleri ve güvenlik uyarıları eklenir. Bu kartlar hukuki/vergisel kesin ifade içermez ve resmî kaynağa yönlendirir.
3. Serbest metin yalnızca seçeneklerin ifade edemediği ayrıntı (örn. "hasar kaydı açıklaması") için ve isteğe bağlıdır.

### 6.1 Şablonlar (tür × işlem)

Bir işin soruları kodda ya da tohumda yazmaz; kullanımla oluşur (`core.template_fields`, `core.template_use`, 079; `app/agent/templates.py`).

1. **Oluşma.** Model bir soru önerir, kullanıcı kartı yanıtlayınca soru o türün ve işlemin şablonuna yazılır. Cevabın kendisi yazılmaz. Tür bağlanmayan işlemde (plan, belge) şablon işlemindir. Üst türün şablonu alt türde de geçerlidir. Aynı soru başka kimlikle gelirse şablondaki kimliği alır.
2. **Kullanım.** Model bu tür ve işlemin sorularını `sablon` anahtarında görür ve önce onlardan sorar; model yokken kart doğrudan şablondan kurulur.
3. **Görünürlük.** Yeni soru (`proposed`) yalnız onu kendi kartında görmüş kullanıcıya şablon olarak döner. 5 farklı kullanıcı yanıtlayınca herkese açılır (`active`).
4. **Öğrenme.** İşi sonuca ulaştıran ve en çok yanıtlanan soru öne geçer. En az 5 kişinin gördüğü ve %20'den azının yanıtladığı soru düşer; katalog alanıysa özetten önceki ayrıntı kartında da sorulmaz.
5. **Uydurma denetimi.** Soru biçimi izin listesindendir (seçim, sayı, aralık, tarih, kişi sayısı, metin). Kişisel bilgi ve özel nitelikli konu soran soru karttan çıkarılır, kayda girmez. Tutar ve hukuk soruları ile riski `normal` olmayan işlemlerin soruları kanıtla açılmaz, yönetici onayı bekler. Sözcükler `db/seed/question_guard.json` dosyasındadır.

6. **Yönetim** (080, `/yonetim/sablonlar`, katalog yetkisi). Yönetici soruları ve kaç kişinin yanıtladığını görür; kimin yanıtladığını ve cevapları görmez. Modelin önerisi onaylanana kadar "Model önerdi, doğrulanmadı" yazar. *Onay* soruyu herkese açar, öğrenme sürer. *Düzenleme* ve *ekleme* soruyu yöneticinin yapar: kayıttaki hâliyle sorulur, öne geçer, kullanımla değişmez. *Kapatma* soruyu şablondan, katalogdan ve modelin kartından çıkarır; aynı soru yeniden açılmaz. Yöneticinin sorusu da 5. maddedeki kişisel bilgi denetiminden geçer. İşlemin kendi sorusu buradan değişmez. Her karar denetim izine yazılır; migration ve tohumların yeniden çalışması kararı değiştirmez.

### 6.1.1 Sözden öğrenme

İnsanların bir işi nasıl anlattığı kodda yazmaz; sonuçlanan işlerden öğrenilir (`core.word_learned`, 125; `app/agent/wordlearn.py`).

1. **Oluşma.** İş gerçekleşen bir sonuçla kapanınca anlatımındaki sözcüklerin başı, işin son hâlindeki işlem ve türe sayılır; kişi başına bir kez. Vazgeçilen ya da yarım kalan iş öğretmez.
2. **Görünürlük.** Aynı bağ 5 farklı kişide görülünce ve sözcük o işe özgüyse ipucu olur. Her işte geçen sözcük ("istiyorum") ipucu vermez.
3. **Kullanım.** Model ipucunu `ogrenilen` anahtarında görür. Kişinin kendi yazdığı, onayladığı hafıza ve geçmişi önce gelir. Model yokken işlem sözlüğünün bulamadığı yol ve tür, yalnız ipucu belirginse bununla bulunur.
4. **Sınır.** Ad, yer, sayı ve cümle ortak kayda girmez; özel nitelikli iş ve öğrenmeye katılmayan hesap hiç yazılmaz. Sohbet silinince kişinin sözcükleri silinir, kimseye bağlı olmayan sayı kalır.

### 6.2 Sayfa kurulumu ve işlem seçenekleri

Kurulumun adımları ve seçenekleri kodda yazmaz; sayfa kurma işleminin kaydındadır (`db/seed/actions.json`, 081; `actions.page_setup`).

1. **Kayıt.** `setup`: adım sırası, fiyat birimleri, boş formun gün ve saatleri, hangi sözcükte hangi modülün önerileceği. `examples`: işlemin ana ekrandaki örnek cümleleri. Adımın `options` alanı: karşı tarafa sorulan zamanın seçenekleri. Biçimi veritabanı denetler.
2. **Öğrenme.** Yayınlanan sayfanın türü, açık yetenekleri, saatleri, birimleri ve sunduklarının adları işletme başına bir kayıt olur (`core.setup_use`). Bir değer aynı türde 5 farklı işletmede görülünce o türde yeni sayfa kuranlara önerilir. Yetenek için ayrıca işletmelerin yarısından çoğunun açmış olması gerekir. Yeterli kayıt yoksa katalog ve işlem kaydı kullanılır.
3. **Sınır.** Fiyat, işletme adı, konum ve kişi bilgisi öğrenmeye yazılmaz. Özel nitelikli rolün sayfası kaydedilmez. Öğrenilen değer yalnız öneridir; işletme formda değiştirir.
4. **Yönetim** (`/yonetim`, İşlemler, katalog yetkisi). Yönetici görünen adı, tanıma sözcüklerini, örnek cümleleri ve kurulumu düzenler. Akış, risk, adım ve sonuçlar buradan değişmez. Düzenlenen alan tohum yeniden çalışınca korunur ve denetim izine yazılır. Değişiklik en geç 5 dakikada devreye girer.
5. **Birim** (083). Birim serbest kısa metindir: "kg", "tabak", "yarım gün", "100 gr" (en çok 12 karakter; para birimi olamaz). Listedeki birimler öneridir, işletme kendi birimini yazar. Kaleme önerilen birim sırasıyla: aynı türde 5 işletmenin o kalemde kullandığı, türün kaydı (`offerings[].unit`, `unit`; yeni türde model yazar), kurulum kaydındaki sözcükler (`unit_words`). Hiçbiri yoksa fiyat toplamdır.
6. **Hizmet ya da ürün** (084). Hepsi hizmet olan sayfaya stok, sipariş ve kiralama adımları sorulmaz. Sıra: işletmenin kendi işareti, hizmet sözcükleri, türün kaydı (`offerings[].goods`; yeni türde model yazar), kalemin kendi türü, ürün satmayan bir türün hazır sunulanı. Hiçbiri söylemiyorsa işletme işaretler. Modelin tanımladığı türde kök, türün adıyla ortak sözcük taşımıyorsa kalemi o türe bağlamaz.
7. **Özellikler.** Seçenekli alanda birden çok değer birlikte seçilebilir (uzun ve kısa, mavi ve kırmızı); listede olmayanı işletme yazar. Yalnız sayı alanı tek değerdir.
8. **İletişim**. `setup.contact`: `phone`, `address`, `show_phone`, `show_address`. İşletme sayfasında (`contact_open: true`) telefon zorunlu ve görünürdür: telefonsuz ya da `show_phone: false` yayın 422 döner; `show_address: false` "evden çalışıyorum" demektir, adres il/ilçe düzeyinde kalır (v1.40). Rol sayfasında kişi yazar ve neyin görüneceğini seçer. Yalnız açılan bilgi sayfanın kaydına (`attributes.contact`) girer; gizlenen formda kalır. Özel nitelikli rolün sayfasında sorulmaz. Ajan yüzlerine ve modele gitmez.

### 6.3 Sayfanın ücretleri

1. **İki kalem** (082): sayfa yayını (`page_publish`) ve randevu formu (`booking_form`). Tutar fiyat sözlüğündedir; fiyat açılana kadar ikisi de ücretsizdir. Ücret 90 günü kapsar.
2. **Sayfa yayını** yayından önce ödenir. Yayındaki sayfayı düzenlemek yeni ücret istemez.
3. **Randevu formu** ödenmeden de sayfa yayına girer; müşteri sayfayı görür, gün ve saat seçemez. Hangi yeteneklerin formu olduğu işlem kaydındaki adımın `opens` alanındadır (randevu, kiralama). Süresi biten form kapanır, sayfa kalır.
4. **Ödeme.** Kredi yetiyorsa kullanıcının gördüğü tutar krediden düşer. Yetmiyorsa paket almadan yalnız o ücret ödenir ve form ya da sayfa ödeme gelince kendiliğinden açılır. Tutar değiştiyse ya da başka bir ücretin parası geldiyse açılmaz; para kredi olarak kalır.
5. **Açık olan kapanmaz.** Fiyat açılmadan yayına girmiş sayfanın formu, o yayının süresi bitene kadar açık kalır.
6. **Süre bitince** (084). İletişim bilgisi ve istek formları kapanır; sayfa 30 gün daha bağlantısıyla açılır, dizinde ve eşleşmede çıkmaz. Sahibine son 14 günde ve bittikten sonra yenileme önerilir. Yenileme aynı kaydı uzatır (adres ve yorumlar kalır); yayın ücreti açıksa o ücret alınır, değilse ücretsizdir. Bekleyen taslak yenilemeyle yayına girmez.
7. **Aynı cümle.** Kullanıcı yayındaki sayfasını kurarken yazdığı cümleyi yeniden yazarsa sayfaya sorulmadan götürülmez; sayfasına gitmeyi ya da yeni işe başlamayı seçer.

## 7. Örnek akış: "BMW'mi satmak istiyorum"

Kullanıcı cümlesi: *"BMW'mi satmak istiyorum."* Model: niyet türü `sell_asset`, nesne `vehicle`, marka `BMW` (ön dolduruldu).

**Tur 1, yöntem ve temel bilgi**

```json
{
  "audience": "requester",
  "title": "BMW'nizi nasıl satmak istersiniz?",
  "prefill": { "brand": "BMW" },
  "components": [
    { "type": "single_select", "id": "route", "label": "Nasıl ilerleyelim?", "required": true,
      "options": [
        { "id": "quotes", "label": "Galerilerden hızlı teklif al" },
        { "id": "listing", "label": "İlan yayınla" },
        { "id": "price_first", "label": "Önce değerini öğrenmek istiyorum" } ] },
    { "type": "single_select", "id": "model_series", "label": "Seri", "required": true, "allow_other": true,
      "options": [ {"id":"1","label":"1 Serisi"}, {"id":"3","label":"3 Serisi"}, {"id":"5","label":"5 Serisi"}, {"id":"x","label":"X serisi"} ] },
    { "type": "range", "id": "year", "label": "Model yılı", "min": 2000, "max": 2026, "step": 1, "unit": "yıl" },
    { "type": "range", "id": "km", "label": "Kilometre", "min": 0, "max": 400000, "step": 10000, "unit": "km" }
  ],
  "actions": [ { "id": "next", "kind": "submit", "label": "Devam" } ]
}
```

**Tur 2, durum ve beklenti** (çoğu seçim)

- `single_select` yakıt (Benzin, Dizel, Hibrit, Elektrikli)
- `single_select` vites (Manuel, Otomatik)
- `single_select` hasar durumu (Hasarsız, Boya/değişen var, Ağır hasar kayıtlı, Bilmiyorum)
- `single_select` aciliyet (Bu hafta, Bu ay, Acelem yok)
- `range` beklenen fiyat (kaydırıcı, isteğe bağlı)

**Tur 3, fotoğraf ve yer**

- `photo_upload` (dış, iç, gösterge paneli; isteğe bağlı)
- `location` (semt ve yarıçap)

**Tur 4, özet ve onay**

- `confirm`: "BMW 3 Serisi, 2018, ~100-150 bin km, dizel, otomatik, hasarsız. Samsun, galerilerden teklif. Teklif isteğini 5 galeriye iletelim mi?" Onaydan sonra kullanıcı `contact_pick` ile tanıdığı galericiyi seçer ve/veya sistem yerel galeri adaylarını (Places, yalnızca gösterim) önerir; teklif isteği bağlantısı kullanıcının `wa.me` düğmesiyle gönderilir (L3).

Aynı yapı, farklı seçeneklerle "ilan yayınla" yolunda ilan taslağı üretir; yayın L3'tür.

Toplam yazım: ilk cümle dışında **sıfır**.

## 8. Araç kaydı (Dilim 1)

Her araç: kimlik, eylem seviyesi, girdi şeması, çıktı, limit. Model yalnızca bu listedeki araçları çağırır.

| Araç | Seviye | Girdi (özet) | Çıktı | Not |
|---|---|---|---|---|
| `memory_query` | L0 | rol kapsamı, sorgu | ilgili hafıza kayıtları | `owner_id` ve rol kilitli |
| `reference_lookup` | L0 | alan (marka/model/kasa/şehir...), filtre | seçenek listesi + kaynak | doğrulanabilir seçenekler |
| `place_lookup` | L0 | iş türü, il, ilçe | işletme listesi (yalnızca gösterim; listede işletme telefonu yoktur, tek işletmenin ayrıntısı istenince kendi yayımladığı telefon, adres ve site gelir: `GET /v1/jobs/{id}/places/{node}`) | saklama kaynağın şartına bağlı: açık veri (Overture, CDLA-Permissive-2.0) kaynak ve sürüm etiketiyle saklanır, yeni sürümde olmayan arşivlenir; şartı kısıtlı kaynakta yalnızca `place_id` |
| `site_page` | L0 | sayfa anahtarı | herkese açık kurumsal sayfanın metni + sayfayı açan düğme | §1.11 |
| `platform_info` | L0 | yok | işlemler, sonuçları, ücretleri, türler, araçlar | ücret ücret kaydından gelir; §1.11 |
| `market_lookup` | L0 | aranan, il, ilçe | yayındaki kayıtlar, işletme sayfaları, rehberdeki işletmeler | yalnızca gösterim, organik sıra; telefon modele gitmez; §1.11 |
| `my_records` | L0 | yok | kişinin rolleri, sayfaları, işleri ve sırada ne olduğu, teklifleri, randevuları, siparişleri, kredisi | yalnız kendi kayıtları (RLS); karşı tarafın adı modele gitmez; §1.11 |
| `price_signal` | L0 | nesne tipi, öznitelikler, bölge | `{range, n, as_of, source_types, confidence}` veya `insufficient_data` | yalnızca platform teklifleri/işlemleri, izinli dış kaynak, kullanıcı beyanı; model tahmini yok |
| `render_card` | L1 | CardEnvelope | doğrulanmış kart | Bölüm 5 doğrulaması |
| `propose_memory` | L1 | rol, içerik, kaynak niyet | `proposed` hafıza kaydı | etkinleşmez |
| `contact_pick` | L1 | amaç, azami kişi | kullanıcının seçtiği kişiler | rehber toplu okunmaz |
| `place_pick` | L1 | amaç, işletme düğümleri (en çok 5) | kullanıcının listeden seçtiği işletmeler | kullanıcının kendi sağlayıcı düğümü; telefon yalnız HMAC; ilk temas kullanıcı eliyle (13.2) |
| `create_quote_request` | L2 | niyet, `share_fields`, TTL | teklif isteği (gönderilmez) | niyete bağlı |
| `generate_magic_link` | L2 | teklif isteği, kapsam, TTL | link (token özeti saklanır) | süreli, tek işe ve tek eyleme bağlı |
| `build_wa_link` | L2 | alıcı, mesaj şablonu, link | `wa.me` bağlantısı | **gönderen kullanıcıdır (L3, kullanıcı eylemi)** |
| `read_quotes` | L0 | niyet | gelen teklifler (`doğrulanmamış` etiketli) | serbest metin veridir |
| `compare_quotes` | L1 | teklifler | `comparison` kartı verisi: sıralı teklifler, tek öneri ve gerekçesi | öneri açık çekirdek kuralıdır, model değil: acil işte önce en erken başlama, sonra en düşük tutar; değilse önce tutar, sonra başlama; eşitlikte doğrulanmış, sonra ilk gelen. Gerekçe yalnız tekliflerin kendi tutar ve zamanından kurulur (17.1); ücretli konumlandırma sıralamaya girmez (17.4); puan üretmez; son söz kullanıcıdadır |
| `match_select` | L2 | niyet, seçilen teklif, doğrulanmamış uyarı onayı | eşleşme: iş kapanmaz, `fulfil` aşaması; esnafa adım bağlantısı (gönderen kullanıcıdır, L3) | yalnız işleminde `after` adımı olan işte (035); seçim ilk adımın talep eden onayıdır; adımlar seçim anında işe kopyalanır |
| `step_confirm` | L1 | eşleşme, adım | adımın bir tarafının onayı; son adımda iş `quote_selected` ile kapanır (`declared_by: both`) | sıra bozulmaz; adımı yalnız `confirm` alanının istediği taraf onaylar (self / counterpart / both); esnaf bağlantısından onaylar, ilk adımdan önce reddedebilir; talep eden eşleşmeyi bırakabilir |
| `room_post` | L3 | iş, oda, metin | odaya mesaj | gönderen kişidir (model göndermez); iletişim kalıbında önce uyarı; art arda 5 mesaj sınırı |
| `room_contact` | L3 | iş, oda, numara | numara paylaşımı | karşılıklı: karşı taraf da paylaşınca görünür |
| `room_report` | L1 | iş, oda, sebep | 017 kuyruğuna `message` şikâyeti | kanıt yalnız karşı tarafın mesajlarının kopyası |
| `room_block` | L1 | iş, oda | oda kapanır | açık teklif bağlantısı düşer, süren eşleşme bırakılır |
| `room_relink` | L2 | iş, oda | yeni oda bağlantısı | gönderen kullanıcıdır (wa.me, L3 kullanıcı eylemi); saatte en çok 3 |
| `create_hold` | L2 | slot veya adet, TTL | kısa süreli tutma | çifte rezervasyonu çekirdek engeller; `opts` (105): kişi sayısı (yalnız grup hizmetinde), en çok 5 ek hizmet, düzenli randevunun ortak kimliği (sayısını sayfa sınırlar). Fiyat ve süre sayfadan okunur, istemciden alınmaz |
| `confirm_booking` | L3 | tutma, kullanıcı onayı | kesinleşmiş kayıt | OTP doğrulanmış kullanıcı; işletme "kendiliğinden onay" ayarını açtıysa çekirdek onaylar (v1.33) |
| `decline_booking` | L1 | tutma | işletmenin reddi; saat boşa çıkar | yalnız sayfa sahibi |
| `cancel_booking` | L1 | randevu | gelecekteki randevunun iptali | iki taraf da; karşı tarafa olay düşer |
| `add_booking` | L1 | sayfa, iş + süre, saat, kime, kimin takvimi | işletmenin elle yazdığı randevu; saati tutar | yalnız sayfa sahibi; müşteri hesabı yoktur, kampanya ve sonuç kaydı doğurmaz |
| `move_booking` | L3 | randevu, yeni saat, kimde | onaylı randevunun yeni saati | yalnız sayfa sahibi; müşteri eski ve yeni saati görür, süreye bakılmadan iptal edebilir. Müşterinin saat isteği `create_hold`'dur (`moves`): onaylanınca eski saat boşa çıkar |
| `join_waitlist` | L2 | sayfa, hizmet, dolu gün, ad ve numara | bekleme kaydı | sayfa sahibi açtıysa; saat tutmaz, söz vermez; sayfada en çok 3 gün; ad ve numara yalnız işletmeye; randevu alınınca kendiliğinden kapanır |
| `leave_waitlist` | L1 | bekleme kaydı | kayıt kapanır | müşteri vazgeçer ya da işletme listeden çıkarır |
| `mark_deposit` | L1 | randevu, geldi / gelmedi | kaporanın işareti | yalnız sayfa sahibi; para platformdan geçmez, işaret doğrulama değildir |
| `create_order` | L2 | sayfa, kalem + adet, teslim şekli, iletişim | sipariş isteği; adet en çok 24 saat tutulur | stok ve fiyatı çekirdek sayfanın listesinden denetler; ödeme platform dışı. Teslim şekli adres istiyorsa (`delivery_kind` düğümü, `address`) istekle `address: {line, city, district}` gelir: araç kaydına ve olaya yazılmaz, şifreli saklanır (113). Kartla satılan ürün ilanında bu araç 409 döner; yolu `start_purchase`'tır |
| `create_rental` | L2 | sayfa, kiralık kalem, ilk ve son gün, iletişim | kiralama isteği; günler en çok 24 saat tutulur | adet, gün sınırı ve günlük fiyatı çekirdek sayfanın listesinden denetler; ödeme platform dışı |
| `accept_order` | L3 | sipariş isteği | onaylı sipariş; adet stoktan düşer | yalnız sayfa sahibi, açık onay |
| `decline_order` | L1 | sipariş isteği | ret; adet boşa çıkar | yalnız sayfa sahibi |
| `fulfill_order` | L1 | onaylı sipariş | teslim edildi | yalnız sayfa sahibi |
| `cancel_order` | L1 | sipariş | iptal; onaylıysa adet stoğa döner | iki taraf da; karşı tarafa olay düşer |
| `start_purchase` | L1 | ilan, adet, seçenekler (`choice`), teslim şekli, adres, alıcının gördüğü toplam (`total_try`) | `ref` ve ödeme kuruluşunun ödeme sayfası; ödenince sipariş kesinleşir, satıcıya haber gider | yalnız kişinin kendi eliyle (ajan kartı hazırlar, ödeyemez); tutarı çekirdek hesaplar, toplam uymazsa 409. Ödenmeyen sipariş satıcıya görünmez, adedi 35 dakikada boşa çıkar (114, tüketici mevzuatı) |
| `order_shipped` · `order_return_done` · `order_return_reject` | L1 | ödenmiş sipariş; kargoda firma ve takip no, retteki gerekçe | alıcıya haber gider; `order_return_done` parayı karta döndürür, sipariş `returned` olur | yalnız satıcı, kendi eliyle (ajan çağıramaz) |
| `order_return` · `order_return_drop` | L1 | onaylı ya da teslim edilmiş sipariş, `withdraw` / `fault`, not | iade bildirimi; satıcıya haber gider | yalnız alıcı; cayma teslimden sonra 14 gün, kusurlu ya da yanlış ürün süresiz bildirilir. Kargodaki sipariş iptal edilmez, iade edilir |

Satın alma uçları: `GET /v1/listings/{id}/buy` (kartın verisi: ürün, seçenekler, teslim şekilleri, satıcı, koşullar), `POST /v1/listings/{id}/buy` (`start_purchase`), `GET /v1/deals/{ref}` (ödemenin durumu), `GET /v1/me/buyer` (bilinen ad, telefon, e-posta). Eşleşme bloğunda (`found`) satılan ilan `buy: true`, cümleden okunan seçenekler `picks` ile gelir; tek eşleşmede kart kendiliğinden açılır. Ödeme kaydı `core.deal_payments`'tır ve neyin bedeli olduğunu `ref_kind` söyler: kapora, kiralama ve hizmet aynı adımı kullanır.

| `leave_review` | L1 | randevu/sipariş/iş (`match`), puan 1-5, kısa not | doğrulanmış yorum | yalnız onaylı ve bitmiş randevu ya da teslim edilmiş siparişin müşterisi ya da rehberdeki işletmeyle iki tarafça onaylanıp kapanan işin sahibi (103; telefonu doğrulanmış, işletme başına tek puan, kendi işletmesine değil), iş başına bir kez, 30 gün içinde; yazanın kimliği sayfada görünmez; model yorum üretmez |
| `reply_review` | L1 | yorum, kısa yanıt | işletme yanıtı | yalnız sayfa sahibi ya da rehberdeki işletmeyi üstlenen, bir kez; işletme yorumu silemez |
| `POST /v1/guide/{id}/claim` | L2 | rehberdeki işletme, yol (`sms`, `code`, `review` ya da boş) | `active` + sayfa işi, `choose`, `code` ya da `asked` + başvuru kodu | 13.18; araç değildir, model çağıramaz; doğrulanmış telefon ister; kanıtı çekirdek denetler (`core.guide_claim`); pencere verisi `GET /v1/guide/{id}` oturumsuz, gizleme `POST /v1/guide/{id}/hidden`, istenen işletme `POST /v1/jobs/{id}/wanted` (isteğe bağlı `ask`: seçilen ürün, hizmet, gün) |
| `POST /v1/jobs/{id}/places/{node}/ask` | L1 | işin rehberdeki işletmesi, gösterilen seçeneklerden en çok 8 ürün ya da hizmet, gün (`slot`: günün bölümü, `day_range`: kaç gün) | güncel hazır mesaj | 13.18 g; araç değildir, model çağıramaz; serbest metin alınmaz, platform göndermez; yalnız o işletmenin teklif bağlantısında görünür |
| `POST /v1/jobs/{id}/wanted` | L1 | rehberdeki işletme (`place`), giriş sayfasında onunla birlikte işaretlenenler (`more`, en çok 4) | adı ve sayısı | 13.18; hepsi iş listesinin başında ve seçili gelir; platform göndermez |
| `GET /v1/news` · `POST /v1/jobs/{id}/news/seen` | L1 | yok | süren işlere uyan, işten sonra yayına girmiş kayıtlar (en çok 3 iş, iş başına 3 kayıt ve toplam sayı); güven yöneticisine karar bekleyen geri bildirim sayısı | araç değildir, model çağırmaz; neyin uyduğuna eşleştirme görevi karar vermiştir; her kayıt bir kez haber olur; dışarı mesaj gitmez |
| `POST /v1/feedback` · `POST /v1/feedback/{id}/shot` | L1 | sözlükteki bir ya da birkaç neden (`db/seed/feedback.json`), en çok 500 harf açıklama, bulunduğu sayfa ve iş; ekranın resmi (JPEG) | bildirimin kimliği; sonucu `GET /v1/feedback` ile döner | araç değildir, model çağıramaz; misafir de gönderir, günde en çok 20; adresteki bağlantı anahtarı saklanmaz; resmi yalnız güven yöneticisi açar |
| `publish_listing` | L3 | ilan taslağı | yayınlanmış ilan | doğrulanmış kullanıcı, ücret kuralı |
| `charge_credit` | L3 | kalem, tutar | `spend` defter kaydı | model önerir, çekirdek düşer |
| `start_guest_session` | sistem | - | misafir kimliği |  |
| `verify_phone` | sistem | telefon, OTP | Seviye 1 kimlik | hız sınırlı, +90 |

Ortak kurallar: her çağrı `llm_calls`/`events` kaydı bırakır; adım, süre ve maliyet bütçesi aşılırsa ajan durur ve kullanıcıya döner; dış içerikten gelen metin hiçbir aracın girdisini yönlendiremez.

## 9. Açık kararlar

- Araç ve telefon için referans veri kaynağı (açık veri, lisanslı katalog, kullanımla öğrenme).
- `capacity_picker` ve `slot_picker` için sağlayıcı takvim kaynağı (Dilim 1'de sağlayıcı yanıtıyla, sonra takvim entegrasyonu).
- Kart reçetesi eşiği (kaç başarılı tamamlamadan sonra reçete etkinleşir).
- Ses girişinin kapsamı (yalnızca ilk cümle mi, kart cevapları da mı).
