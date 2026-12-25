-- =============================================================================
-- 110 — Site haritası sunucu yeniden başlayınca da hemen açılır.
--
-- Site haritasına, rehberde o türden işletmesi olan ilçe sayfaları da girer (13.13). Bu liste her sunucu açılışında
-- bütün rehberi tür tür tarayarak kuruluyordu; harita dakikalarca yanıt vermiyor, Google boş dönüyordu.
--   1. core.place_pages: rehberde hangi il ve ilçede hangi kategoriden işletme var. Özet hazır durur, harita onu okur.
--   2. Rehber yüklenince (101, core.places_apply) diğer özetlerle birlikte yenilenir.
--
-- Çalıştırma (depo klasöründen, 109'dan sonra; tekrar çalıştırılabilir). Rehber doluysa bir iki dakika sürebilir;
-- site bu sırada çalışmaya devam eder:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/110_place_pages.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 101_place_loader.sql

BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE MATERIALIZED VIEW IF NOT EXISTS core.place_pages AS
  SELECT DISTINCT p.city, p.district, c.key
    FROM core.nodes p, LATERAL jsonb_array_elements_text(p.attributes -> 'categories') AS c(key)
   WHERE p.kind = 'provider' AND p.source = 'overture' AND p.status = 'active' AND p.visibility = 'public'
     AND p.city IS NOT NULL AND p.district IS NOT NULL;
GRANT SELECT ON core.place_pages TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
