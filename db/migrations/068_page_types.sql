-- =============================================================================
-- 068 — "Sayfa kurulumu" bir işletme türü değildir (009'un devamı).
--
-- "İşletmem için sayfa kurmak istiyorum" cümlesinden model daha önce "İşletme sayfası kurulumu", "İşveren sayfası
-- hizmeti" gibi türler kurmuştu; bunlar sayfa kurulumundaki tür listesine düşüyordu. Uygulama artık böyle adları
-- tür saymaz (app/agent/typebuild.py, is_generic). Bu dosya kayıtlı olanları arşivler: yalnız modelin kurduğu
-- türler; tohum türlerine ve "Web sayfası tasarımı" gibi gerçek işlere dokunmaz. Bu türle yayında olan sayfa
-- çalışmayı sürdürür; formda türü yeniden seçilir.
--
-- Çalıştırma (depo klasöründen, 009'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/068_page_types.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.nodes n
   SET status = 'archived'
 WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.status = 'active' AND n.source = 'model'
   AND n.name ~ '(^|_)sayfa'
   AND n.name !~ '(^|_)(web|internet|site|sosyal|instagram|e_ticaret)'
RETURNING n.name AS arsivlenen_tur;

RESET ROLE;
COMMIT;
