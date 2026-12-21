-- =============================================================================
-- 071 — Sayfa kurma işleminin adı (031'in devamı).
--
-- "İşletme sayfası kurmak" kişisel sayfada ve rol sayfasında da görünüyordu. Sayfa yalnız işletmenin değildir:
-- ad artık aktörden bağımsız ("Sayfa kurmak"). Kaynak db/seed/actions.json; yöneticinin değiştirdiği ada dokunulmaz.
-- Çalıştırma (depo klasöründen; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/071_page_words.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set actions `cat db/seed/actions.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.nodes n SET attributes = jsonb_set(n.attributes, '{label}', a.value -> 'label')
  FROM jsonb_array_elements(:'actions'::jsonb -> 'actions') a
 WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = a.value ->> 'key' AND a.value ->> 'key' = 'offer_booking'
   AND n.attributes ->> 'label' = 'İşletme sayfası kurmak';

RESET ROLE;
COMMIT;
