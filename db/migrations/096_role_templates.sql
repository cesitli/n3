-- =============================================================================
-- 096 — Rol satırının sözlüğü: meslek olmayan yaygın roller ve kullanımdan doğan ortak roller.
--
-- Ana ekranın Rol satırı (app/equation.py) üç kaynaktan seçenek gösterir; hiçbiri koda yazılmaz:
--   1) kind='role_template'  başlangıç sözlüğü (db/seed/role_templates.json): Ev sahibi, Kiracı, Öğrenci ...
--                            attributes = {label, group, group_label, order}. Yönetici arşivleyebilir.
--   2) core.shared_roles()   kullanıcıların açtığı rollerden en az p_min (5) farklı kişide kabul edilmiş olanlar
--                            (türlerdeki "shared" kademesi gibi). Yalnız ad ve kişi sayısı döner; kim olduğu dönmez.
--                            Özel nitelikli işaretli rol (sensitive) hiç sayılmaz; uygulama ayrıca adı
--                            split.sensitive_category ile eler (sağlık, inanç, siyaset, dernek kendiliğinden girmez).
--   3) kind='sector'/'occupation' resmî meslek kolları (027).
--
-- Çalıştırma (depo kökünden, 095'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/096_role_templates.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set seed `cat db/seed/role_templates.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

WITH g AS (
  SELECT grp ->> 'key' AS gk, grp ->> 'label' AS gl, (grp ->> 'order')::int AS go, grp -> 'roles' AS roles
    FROM jsonb_array_elements(:'seed'::jsonb -> 'groups') grp
), r AS (
  SELECT g.gk, g.gl, g.go * 100 + x.n::int AS ord, x.label #>> '{}' AS label
    FROM g, jsonb_array_elements(g.roles) WITH ORDINALITY AS x(label, n)
)
INSERT INTO core.nodes (owner_id, kind, name, status, visibility, attributes, source)
SELECT NULL, 'role_template', r.gk || ':' || core.tr_fold(r.label), 'active', 'public',
       jsonb_build_object('label', r.label, 'group', r.gk, 'group_label', r.gl, 'order', r.ord), 'seed'
  FROM r
 WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'role_template'
                      AND n.name = r.gk || ':' || core.tr_fold(r.label));

-- Kullanımdan doğan ortak roller: RLS'i bilerek ve dar kapsamla aşar (yalnız ad + sayı, eşik altı dönmez).
CREATE OR REPLACE FUNCTION core.shared_roles(p_min integer DEFAULT 5, p_limit integer DEFAULT 40)
RETURNS TABLE (label text, people bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT min(r.attributes ->> 'label') AS label, count(DISTINCT r.owner_id) AS people
    FROM core.nodes r
    JOIN core.edges e ON e.target_id = r.id AND e.owner_id = r.owner_id AND e.role = 'holds_role'
                     AND e.status = 'active'
   WHERE r.kind = 'role' AND r.owner_id IS NOT NULL AND r.name <> 'personal'
     AND NOT coalesce((r.attributes ->> 'sensitive')::boolean, false)
   GROUP BY r.name
  HAVING count(DISTINCT r.owner_id) >= greatest(p_min, 5)
   ORDER BY count(DISTINCT r.owner_id) DESC, min(r.attributes ->> 'label')
   LIMIT least(greatest(p_limit, 1), 100)
$$;
REVOKE ALL ON FUNCTION core.shared_roles(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.shared_roles(integer, integer) TO n3_app, n3_worker;

COMMIT;
