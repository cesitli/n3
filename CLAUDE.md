# N3 — çalışma notları (Claude Code için)

Proje: cesitliilanlar.com. Sohbet-öncelikli, dinamik, LLM destekli platform (1M+ kullanıcı, yalnız Türkçe). Geliştirici tek kişi, Türkçe konuşur; yanıtlar Türkçe olsun.

Önce oku: docs/N3-Anayasa-v1.md (kurallar) ve docs/N3-Sozlesmeler-v1.md (kart ve araç sözleşmeleri). Bunlarla çelişen kod yazma.

Temel ilkeler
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

Sıradaki iş (Dilim 1)
misafir oturumu → sohbet mesajı → niyet çıkarımı → dinamik kart → rehberden esnaf seç → magic link → teklif → karşılaştırma kartı.
İskelet: app/db, app/cards, app/llm, app/tools, app/agent, app/api (ilk PR). Eksikler README "Bilinçli eksikler" bölümünde.

Bekleyen: Anayasa §17 sonundaki üç açık madde §12'ye taşınacak.
