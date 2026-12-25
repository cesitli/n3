-- =============================================================================
-- 111 — Resmî meslek kolları ve ürün sınıfları iş türü olur (proje sahibi onayladı, Anayasa 13.13 v1.39).
--
-- Kaynak: db/seed/dictionary_types.json (app/seeds/dictypes.py üretir; kural db/seed/rules/dictionary_types.json).
-- Katalogda karşılığı olmayan her meslek kolu (027) ve ürün sınıfı (049, TÜİK CPA 4. düzey, mallar) bir türdür:
--   kind='type', tier='seed', attributes.origin = {by: 'dictionary', scheme, code}, attributes.pages = 'content'.
-- pages='content': giriş sayfası açılır ama Google'a ve site haritasına yalnız o türden içerik (işletme, ilan, talep,
-- rehber) gelince girer; ana ekranın tür listelerinde görünmez, yazınca bulunur (app/directory.py).
-- Hiçbir tür koda yazılmaz. Tekrar çalıştırılabilir: dosyadaki türler eklenir ya da güncellenir, dosyadan düşen
-- sözlük türü arşivlenir. Aynı adla başka kaynaktan (tohum, model) açılmış türe dokunulmaz.
--
-- Çalıştırma (depo kökünden, 110'dan sonra):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/111_dictionary_types.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set seed `cat db/seed/dictionary_types.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TEMP TABLE _dt ON COMMIT DROP AS
SELECT x ->> 'key' AS k, x -> 'attributes' AS a
  FROM jsonb_array_elements(:'seed'::jsonb -> 'types') x;

UPDATE core.nodes n SET attributes = d.a, status = 'active', visibility = 'public'
  FROM _dt d
 WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.name = d.k
   AND n.attributes #>> '{origin,by}' = 'dictionary'
   AND (n.attributes IS DISTINCT FROM d.a OR n.status <> 'active');

INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
SELECT NULL, 'type', d.k, 'public', 'active', 'catalog', d.a
  FROM _dt d
 WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.name = d.k);

UPDATE core.nodes n SET status = 'archived'
 WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.status = 'active'
   AND n.attributes #>> '{origin,by}' = 'dictionary'
   AND NOT EXISTS (SELECT 1 FROM _dt d WHERE d.k = n.name);

RESET ROLE;
COMMIT;
