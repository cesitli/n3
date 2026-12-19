-- =============================================================================
-- 041 — Sohbet yanıt havuzu: model yokken sabit şablon yerine geçmiş gerçek yanıtlar.
--
-- Model bir sohbet mesajına (selam, hal hatır, duygu, vazgeçme ...) yanıt verdiğinde, mesaj ve yanıt
-- ANONİMLEŞTİRİLEBİLİRSE bu havuza eklenir. Model çağrılamadığında (günlük hak doldu, sağlayıcı hatası)
-- gelen mesaja en benzer geçmiş mesajın yanıtlarından biri kullanılır; tek kalıp tekrarlanmasın diye
-- benzerler arasından rastgele seçilir. Yerel model yol haritasının ilk basamağı.
--
-- Gizlilik (Anayasa 16.3, 034 ile aynı kurallar; app/agent/replypool.py):
--   * Kimlik yok: kullanıcı, iş, olay kimliği tutulmaz; zaman yalnız ay. Kimlik uuid v4 (zaman taşımaz).
--   * Yalnız kısa ve kişisel bilgi taşımayan çiftler girer: anonimleştirme süzgeci metni değiştirdiyse
--     (ad, telefon, adres, plaka, tarih, uzun sayı ...), özel nitelikli kelime geçiyorsa ya da yanıt kullanıcının
--     süren işlerinden söz ediyorsa çift hiç eklenmez.
--   * "Verilerim öğrenmede kullanılmasın" diyen hesaplar (034 dataset_opt_out) eklemez.
--   * Uygulama tabloyu doğrudan okuyamaz; yalnız core.reply_pool_match ile en çok 5 benzer yanıt alır.
--
-- Çalıştırma (034'ten sonra):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/041_reply_pool.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.reply_pool (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),   -- v4: zaman bilgisi taşımaz
  month       date NOT NULL DEFAULT date_trunc('month', now())::date CHECK (extract(day FROM month) = 1),
  kind        text NOT NULL CHECK (kind IN ('smalltalk', 'care', 'vazgec')),
  message     text NOT NULL CHECK (length(message) BETWEEN 1 AND 160),   -- katlanmış (küçük harf) kullanıcı mesajı
  reply       text NOT NULL CHECK (length(reply) BETWEEN 1 AND 400),
  suggestions jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(suggestions) = 'array'),
  version     text                                                      -- yanıtı üreten istem sürümü
);
CREATE UNIQUE INDEX IF NOT EXISTS reply_pool_pair_uq ON core.reply_pool (md5(message || chr(1) || reply));
CREATE INDEX IF NOT EXISTS reply_pool_message_trgm ON core.reply_pool USING gin (message extensions.gin_trgm_ops);
ALTER TABLE core.reply_pool ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.reply_pool FORCE ROW LEVEL SECURITY;
-- Politika ve doğrudan yetki yok: uygulama yalnız aşağıdaki iki işlevle ekler ve benzerini alır.

-- Ekleme: aynı çift ikinci kez eklenmez (çakışma sessizce atlanır).
CREATE OR REPLACE FUNCTION core.reply_pool_add(p_kind text, p_message text, p_reply text, p_suggestions jsonb,
                                               p_version text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  INSERT INTO core.reply_pool (kind, message, reply, suggestions, version)
  VALUES (p_kind, left(p_message, 160), left(p_reply, 400), coalesce(p_suggestions, '[]'::jsonb), left(p_version, 40))
  ON CONFLICT DO NOTHING;
  RETURN FOUND;
END $$;

-- En benzer geçmiş mesajların yanıtları (trigram benzerliği, eşik üstünde, en çok 5).
CREATE OR REPLACE FUNCTION core.reply_pool_match(p_message text, p_min real DEFAULT 0.45)
RETURNS TABLE (kind text, reply text, suggestions jsonb, score real)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT r.kind, r.reply, r.suggestions, extensions.similarity(r.message, p_message) AS score
    FROM core.reply_pool r
   WHERE extensions.similarity(r.message, p_message) >= p_min
   ORDER BY score DESC, r.month DESC
   LIMIT 5
$$;

REVOKE ALL ON FUNCTION core.reply_pool_add(text, text, text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.reply_pool_match(text, real) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.reply_pool_add(text, text, text, jsonb, text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.reply_pool_match(text, real) TO n3_app, n3_worker;

COMMIT;
