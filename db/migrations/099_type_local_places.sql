-- =============================================================================
-- 099 — Alt türün kendi yerel işletme tanımı: talep kökleri (words), Overture kategorileri (overture) ve listede
-- görünen adı (search_label).
--
-- Kategorisi olmayan alt tür işletmeleri üst türünden arıyordu: tırnak işine berber de öneriliyordu ve giriş
-- sayfasında (/samsun/ilkadim/tirnak) rehberdeki işletmeler hiç görünmüyordu. Tohumda bu alanlar sonradan
-- eklendi; bu dosya onları var olan tür kaydına işler. Kayıtta alan varsa (yönetici ya da önceki çalıştırma) dokunmaz.
--
-- Çalıştırma (depo kökünden, 098'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/099_type_local_places.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.nodes t
   SET attributes = (SELECT jsonb_object_agg(k, item -> k) FROM unnest(ARRAY['words', 'overture', 'search_label']) AS k
                      WHERE item ? k) || t.attributes
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = item ->> 'key'
   AND EXISTS (SELECT 1 FROM unnest(ARRAY['words', 'overture', 'search_label']) AS k WHERE item ? k AND NOT t.attributes ? k);

COMMIT;
