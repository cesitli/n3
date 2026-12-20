-- =============================================================================
-- 054 — Benzerlik aramalarına trigram indeksi (kapasite raporu, 2026-12).
--
-- 1) Rızayla görünürlük önerileri (app/agent/match.py suggestions): her etkin kayıt için word_similarity
--    hesaplanıyordu; 200 bin kayıtta tek çağrı 2 sn sürdü ve kayıt sayısıyla doğrusal büyüyordu. Aday satırlar artık
--    bu kısmi GIN indeksinden gelir (konu %> terim), skor ve eşik aynı kalır. 400 bin kayıtta 974 ms → 15 ms.
-- 2) Yanıt havuzu (041 core.reply_pool_match): similarity(...) >= eşik süzgeci indeksi kullanamıyordu ve tam da
--    model çağrılamadığında (sağlayıcı hatası, günlük hak) herkesin düştüğü yoldur. Aday satırlar artık var olan
--    reply_pool_message_trgm indeksinden `%` işleciyle gelir (ön süzgeç eşiği 0.3; p_min bunun altına inmez).
--
-- Not: kayıt tablosu canlıda çok büyüdüyse indeksi işlem dışında, yazmayı kilitlemeden kurmak için önce
--   CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_listing_topic_trgm ON core.nodes USING gin (...) WHERE ...;
-- ile kurun (aynı tanım), sonra bu dosyayı çalıştırın.
--
-- Çalıştırma (053'ten sonra, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/054_similarity_indexes.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS nodes_listing_topic_trgm ON core.nodes
  USING gin ((coalesce(attributes ->> 'topic', name)) extensions.gin_trgm_ops)
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active';

-- En benzer geçmiş mesajların yanıtları (trigram benzerliği, eşik üstünde, en çok 5). İmza ve sonuç 041 ile aynı.
CREATE OR REPLACE FUNCTION core.reply_pool_match(p_message text, p_min real DEFAULT 0.45)
RETURNS TABLE (kind text, reply text, suggestions jsonb, score real)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = core, extensions, pg_catalog
SET pg_trgm.similarity_threshold = 0.3
AS $$
  SELECT r.kind, r.reply, r.suggestions, extensions.similarity(r.message, p_message) AS score
    FROM core.reply_pool r
   WHERE r.message OPERATOR(extensions.%) p_message
     AND extensions.similarity(r.message, p_message) >= p_min
   ORDER BY score DESC, r.month DESC
   LIMIT 5
$$;

REVOKE ALL ON FUNCTION core.reply_pool_match(text, real) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.reply_pool_match(text, real) TO n3_app, n3_worker;

COMMIT;
