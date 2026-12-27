-- =============================================================================
-- 117 — Tedarikçi kategorisi doğru türe kendiliğinden düşer (Anayasa 13.19).
--
-- Tür kataloğuna (kaynak: db/seed/product_types.json) günlük ürün türleri eklenir: takı, çanta, telefon aksesuarı, kulaklık, mutfak,
-- ev tekstili, kozmetik ... Hepsi "urun"un altındadır ve düzenini ondan alır. pages='content': giriş sayfası Google'a
-- yalnız o türden içerik gelince girer (111). Yalnız eksik tür eklenir; yöneticinin düzenlediği ya da arşivlediği tür
-- değişmez. Aynı anahtarla modelin kurduğu tür varsa tohumla değişir (107'deki yol).
--
-- Ürünleri okunmuş kurulumların aşaması da ilerler ("supply_ready"): iş ekranında ilk adım bitmiş görünür.
--
-- Çalıştırma (depo kökünden, 116'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/117_supply_types.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set seed `cat db/seed/product_types.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT count(core.catalog_put('type', item ->> 'key', item - 'key',
         EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.name = item ->> 'key'
                    AND n.status = 'active' AND n.attributes #>> '{origin,by}' = 'model'))) AS tur
  FROM jsonb_array_elements(:'seed'::jsonb -> 'type') AS x(item);

RESET ROLE;
SET search_path = core, extensions, pg_catalog;
UPDATE core.intents i SET phase = 'supply_ready'
  FROM core.supply_feeds f
 WHERE f.intent_id = i.id AND f.state = 'setup' AND i.phase = 'setup';
COMMIT;
