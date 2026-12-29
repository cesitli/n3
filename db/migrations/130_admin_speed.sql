-- =============================================================================
-- 130 — Yönetim sayfası beklemeden açılsın.
--
-- 049'daki admin_seed_sources, sözlükteki bütün kayıtları (canlıda 120 binden çok) her kaynak için baştan okuyordu:
-- 56 kaynakta 7 milyon okuma. Sayfanın tamamı bu yanıtı beklediği için ekran uzun süre boş kalıyordu. Artık kayıtlar bir kez
-- okunur, kaynağa göre orada sayılır; örnekler yalnız bekleyeni olan kaynak için aranır. Dönen satırlar 049 ile aynıdır.
--
-- Çalıştırma (129'dan sonra, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/130_admin_speed.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;

CREATE OR REPLACE FUNCTION core.admin_seed_sources()
RETURNS TABLE (key text, label text, publisher text, version text, license text, official boolean, url text,
               status text, active integer, proposed integer, archived integer, loaded_at timestamptz,
               sample jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET jit = off AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  WITH c AS MATERIALIZED (
    SELECT n.source AS src, count(*) FILTER (WHERE n.status = 'active')::integer AS a,
           count(*) FILTER (WHERE n.status = 'proposed')::integer AS p, count(*) FILTER (WHERE n.status = 'archived')::integer AS x
      FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = ANY (core.seed_kinds()) GROUP BY n.source),
  w AS MATERIALIZED (
    SELECT r.id, r.source AS src, r.k FROM (
      SELECT n.id, n.source, md5(n.name) AS k, row_number() OVER (PARTITION BY n.source ORDER BY md5(n.name)) AS rn
        FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = ANY (core.seed_kinds()) AND n.status = 'proposed') r
     WHERE r.rn <= 8)
  SELECT d.name, d.attributes ->> 'label', d.attributes ->> 'publisher', d.attributes ->> 'version',
         d.attributes ->> 'license', coalesce((d.attributes ->> 'official')::boolean, false), d.attributes ->> 'url',
         d.status, coalesce(c.a, 0), coalesce(c.p, 0), coalesce(c.x, 0), (d.attributes ->> 'loaded_at')::timestamptz,
         (SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                    'label', coalesce(s.attributes ->> 'label', s.name), 'en', s.attributes ->> 'label_en')) ORDER BY w.k), '[]')
            FROM w JOIN core.nodes s ON s.id = w.id WHERE w.src = d.name)
    FROM core.nodes d LEFT JOIN c ON c.src = d.name
   WHERE d.owner_id IS NULL AND d.kind = 'data_source' AND d.source = 'seed_pkg'
   ORDER BY coalesce(c.p, 0) > 0 DESC, d.name;
END $$;

RESET ROLE;
COMMIT;
