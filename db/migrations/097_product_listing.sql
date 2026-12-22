-- =============================================================================
-- 097 — Ürün ilanı: satılan şey bir ürünse ilan ürün gibi görünür (Anayasa 13.16).
--
-- Türün kaydına isteğe bağlı bir parça gelir; üst türden miras geçer (app/catalog.py listing_for):
--   type.listing = {"face": "product",            ilanın düzeni (ad, fiyat, seçenekler)
--                   "name": ["marka","model"],    adın başına gelen alanlar
--                   "nouns": ["Tişört", ...],     nesne genel bir adsa sorulan ürün adları
--                   "options": ["beden","renk"],  alıcının seçeceği alanlar
--                   "fields": [...],              yalnız ilanda sorulan ek alanlar (durum, teslimat)
--                   "condition": {"field","schema"}}   durum alanının schema.org karşılığı
-- Yeni tohum türü "urun" (Ürün); elektronik, aksesuar ve giyim onun altına girer. Altındaki türler, modelin sonradan
-- açtıkları dahil, bu düzeni kendiliğinden alır. Yöneticinin verdiği değer ezilmez.
--
-- Çalıştırma (depo kökünden, 096'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/097_product_listing.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT count(core.catalog_put('type', item ->> 'key', item - 'key', false)) AS eklenen_tur
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE item ->> 'key' = 'urun';

-- Üst tür: "urun" tohumdaki türlerin üstlerine eklenir, var olan üstler kalır
UPDATE core.nodes t
   SET attributes = jsonb_set(t.attributes, '{parents}', coalesce(t.attributes -> 'parents', '[]') || '["urun"]')
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = item ->> 'key'
   AND item -> 'parents' ? 'urun' AND NOT coalesce(t.attributes -> 'parents', '[]') ? 'urun';

UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{listing}', item -> 'listing')
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = item ->> 'key'
   AND jsonb_typeof(item -> 'listing') = 'object' AND NOT t.attributes ? 'listing';

COMMIT;
