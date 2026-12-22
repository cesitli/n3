-- =============================================================================
-- 098 — İlanı zenginleştiren sorular: türün `listing.fields` listesi (mevsim, nerede giyilir, desen).
--
-- 097 türün ilan tanımını getirdi. Bu dosya, tohumda sonradan eklenen "yalnız ilanda sorulan alanları" var olan
-- tür kaydına işler; kayıtta `listing.fields` varsa (yönetici ya da önceki çalıştırma) dokunmaz.
--
-- Çalıştırma (depo kökünden, 097'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/098_listing_questions.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{listing,fields}', item #> '{listing,fields}')
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = item ->> 'key'
   AND jsonb_typeof(item #> '{listing,fields}') = 'array' AND jsonb_typeof(t.attributes -> 'listing') = 'object'
   AND NOT (t.attributes -> 'listing') ? 'fields';

COMMIT;
