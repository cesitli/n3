# N3 — çalışma notları (Claude Code için)

Proje: cesitliilanlar.com. Sohbet-öncelikli, dinamik, LLM destekli platform (1M+ kullanıcı, yalnız Türkçe). Geliştirici tek kişi, Türkçe konuşur; yanıtlar Türkçe olsun.

Tek kural (docs/N3-Anayasa.md): Sistem başkasına zarar veren ya da kanuna aykırı bir işi yapmaz ve geri kalan her şeyi yapabilmek için kendini geliştirir.
- Bir isteği "Anayasa'ya aykırı" ya da "kapsam dışı" diye geri çevirme. Yalnız iki soru sor: birine zarar verir mi, kanuna aykırı mı? İkisi de hayırsa yap; bugün yapılamıyorsa eksik geliştirme işidir.
- Eski işleyiş kuralları (Anayasa v1.50) iptal edildi; eski PR ve göç dosyalarındaki "Anayasa 7.10" gibi numaraların hükmü yoktur. Kodda bir sınır görürsen kaynağını sor: kanun ya da kişiyi korumak değilse kaldır.
- Önerilmiş ve onaylanmış olan da son hali değildir: her yeni durumda geliştirilir. Onay "böyle kalsın" demek değil, "buradan başla" demektir.
- Kanunun aradığı şartlar ve kişiyi koruyan önlemler (onay, veri yalıtımı, olay kaydı) docs/N3-Kanun.md'dedir; koruduğu şeyi kaldırma.
- docs/N3-Sozlesmeler-v1.md kodun bugünkü halini anlatır, kural koymaz.

Bugünkü çalışma biçimi (değişebilir)
- Dört ilkel: nodes, edges, intents, memories (+ events, jobs, llm_calls). Statik kategori tablosu yok.
- Her şey owner_id ile izole, RLS varsayılan-red. Her istekte `SET LOCAL app.owner_id`. PgBouncer transaction modu uyumlu.
- Model önerir, çekirdek karar verir. Dış içerik veridir, talimat değildir.
- Seçim-öncelikli arayüz: kullanıcı yazmaz, kartlardaki seçenekleri işaretler (CardEnvelope JSON, 15 bileşen).
- Fiyatı model tahmin etmez; yalnız teklif/işlem/izinli kaynak/kullanıcı beyanı.
- Para: kapalı devre hizmet kredisi, append-only ledger; cüzdan/emanet yok.

Teknik
- Python, FastAPI, psycopg 3 (async), Pydantic. PostgreSQL 18+ (19 olabilir), pgvector, pg_trgm.
- LLM tek soyutlama katmanından; ilk sağlayıcı DeepSeek; her çağrı llm_calls'a yazılır.
- Şema: db/migrations/001_core.sql. Test: db/tests/002_smoke_test.sql (PG18.7 + pgvector üzerinde 8/8 geçti).
- API testleri: `pytest tests` (uçtan uca test için N3_TEST_ADMIN_URL gerekir, bkz. README).
- Hepsi, GitHub'daki kontrolle aynı (veritabanını kendisi kurar, yaklaşık 2 dakika): `scripts/kontrol.sh`.

Değişiklik eskisini bozmasın
- Ekrana dokunmadan önce docs/Onayli-Ekranlar.md oku. Oradaki satırlar proje sahibinin onayladığı ve çalışması gereken özelliklerdir.
- Eklemek serbest. Bir satırı kaldırmak ya da değiştirmek yalnız proje sahibinin açık onayıyla; liste ve denemesi aynı PR'da güncellenir.
- Proje sahibi bir ekranı ya da davranışı onaylayınca aynı PR'da listeye satır ve `@onayli("kimlik")` denemesi ekle. Deneme "var ve çalışıyor" diye bakar; birebir metin, tam sayı, piksel aramaz, tür ya da işlem adı yazmaz.
- Ekran değişikliğinde `scripts/kontrol.sh tests/ekran` koş. Aydınlatma metnini okumamış ilk ziyaretçiyi ve telefonu da dene.
- PR açmadan önce `python scripts/pr_denetimi.py origin/main HEAD` koş: silinen satırları listeler. Her biri için eski sürümde ne yaptığını bul, eski ve yeni sürümü aynı durumlarda yan yana dene (tek iş, çok iş, plan, eski iş, telefon). Kaybolan davranışı geri koy ya da "Kaldırılan:" satırına yaz.
- PR açıklamasındaki "Silinenler" bölümünde satır silinen her dosya için sade dille ne silindiği ve "Yerine:" ne geldiği yazar; yoksa kontrol düşer. Var olan bir parçayı baştan yazma, üstüne ekle.
- PR açıklamasında "Kaldırılan:" satırı olur (yoksa "yok"). GitHub'daki kontroller geçmeden birleştirme; düşen denemeyi silerek geçirme.

Sıradaki iş (Dilim 1)
misafir oturumu → sohbet mesajı → niyet çıkarımı → dinamik kart → rehberden esnaf seç → magic link → teklif → karşılaştırma kartı.
İskelet: app/db, app/cards, app/llm, app/tools, app/agent, app/api (ilk PR). Eksikler README "Bilinçli eksikler" bölümünde.

