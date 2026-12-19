-- =============================================================================
-- N3 004: Yerel işletme rehberi (açık veri: Overture Maps Places)
--
-- Soğuk başlangıç: platformda henüz kayıt yokken talep sahibine bulunduğu il/ilçedeki
-- gerçek işletmeleri göstermek. Veri `python -m app.places.etl` ile aktarılır.
--
--   1. Veri kaynağı düğümü (Anayasa 13.1): kullanım şartı, saklama süresi, kaynak etiketi.
--   2. İşletmeler: core.nodes, kind='provider', source='overture', visibility='public',
--      owner_id = veri kaynağı düğümü. Konum ve il/ilçe 003'teki sütunlarda.
--   3. core.place_areas: il/ilçe başına işletme sayısı (konum seçici ve metinden konum bulma).
--
-- Kararlar: dış güven puanı yok (yeni sağlayıcı nötr başlar, 13.1); Overture `confidence`
-- yalnız veri kalitesi süzgecidir (`source_confidence`). İlk temas kullanıcı eliyle (wa.me, 13.2).
--
-- Gereksinim: 001, 002, 003 yüklenmiş olmalı (003: PostGIS, city/district/source_ref sütunları).
-- Çalıştırma (süper kullanıcıyla; tekrar çalıştırmak zararsızdır):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/004_places.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;

SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Veri kaynağı (platform düğümü: owner_id NULL, özel).
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'data_source', 'overture_places', 'private', 'active', 'system', jsonb_build_object(
  'label',       'Overture Maps Places',
  'attribution', '© Overture Maps Foundation',
  'license',     'CDLA-Permissive-2.0 (kaynağa göre Apache-2.0 / CC0 kayıtlar da var; satır başına attributes.licenses)',
  'terms_url',   'https://docs.overturemaps.org/attribution/',
  'use',         'Talep sahibine bulunduğu yerdeki işletmeleri göstermek; kullanıcının seçtiği işletmeye kullanıcı eliyle teklif bağlantısı göndermek.',
  'retention',   'Her aktarımda yenilenir; yeni sürümde bulunmayan kayıt arşivlenir (status=archived).',
  'stored',      'ad, kategori, il/ilçe, açık adres, konum, işletme telefonu, web sitesi, kaynak sürümü'))
ON CONFLICT DO NOTHING;

-- 2. Kategori araması (attributes.categories bir metin dizisi).
CREATE INDEX IF NOT EXISTS nodes_place_categories_idx ON core.nodes USING gin ((attributes -> 'categories'))
  WHERE kind = 'provider' AND source = 'overture' AND status = 'active';

-- 3. İl/ilçe özetleri. ETL her çalışmada yeniler.
CREATE MATERIALIZED VIEW IF NOT EXISTS core.place_areas AS
  SELECT city, district, count(*)::integer AS n
    FROM core.nodes
   WHERE kind = 'provider' AND source = 'overture' AND status = 'active'
     AND visibility = 'public' AND city IS NOT NULL
   GROUP BY city, district;
CREATE INDEX IF NOT EXISTS place_areas_city_idx ON core.place_areas (city, district);

GRANT SELECT ON core.place_areas TO n3_app, n3_worker;

COMMIT;
