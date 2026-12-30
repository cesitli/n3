-- =============================================================================
-- 135 — Ana ekrandaki denklem gerçek kullanımdan sıralanır (proje ilkesi: Aktör × Rol × Tür × İşlem = Sonuç).
--
-- Ne ve İşlem satırları herkese aynı sabit sırayla geliyordu. Sıra artık kişinin kendi işlerinden, aynı roldeki
-- başkalarının yaptıklarından (bu işlev) ve modelin o rol için önerisinden çıkar (app/equation.py live).
--   * core.equation_use: son işlerden (rol, tür, işlem) başına kaç farklı kişi. Yalnız ad ve sayı döner; en az 5 farklı
--     kişinin yaptığı üçlü görünür. Hassas işaretli rol ve iş, silinen iş sayılmaz.
--   * Bütün işler değil en yeni p_read iş okunur: iş sayısı büyüdükçe yavaşlamaz.
-- Çalıştırılmazsa satırlar kişinin kendi işleri ve modelin önerisiyle sıralanır.
--
-- Çalıştırma (depo klasöründen, 134'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/135_equation_use.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.equation_use(p_read integer DEFAULT 50000)
RETURNS TABLE (role text, type text, action text, people bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(r.name, 'personal'), t.name, i.j, count(DISTINCT i.owner_id)
    FROM (SELECT x.owner_id, x.role_edge_id, coalesce(x.constraints ->> 'route', x.kind) AS j,
                 coalesce(x.constraints ->> 'type', x.constraints #>> '{booking,business_type}', x.constraints #>> '{booking_draft,business_type}') AS t
            FROM core.intents x
           WHERE NOT coalesce((x.constraints ->> 'sensitive_flag')::boolean, false)
             AND NOT coalesce((x.constraints ->> 'erased')::boolean, false)
           ORDER BY x.id DESC LIMIT least(greatest(p_read, 1), 200000)) i
    JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'type' AND t.name = i.t AND t.status = 'active'
    LEFT JOIN core.edges e ON e.id = i.role_edge_id
    LEFT JOIN core.nodes r ON r.id = e.target_id
   WHERE NOT coalesce((r.attributes ->> 'sensitive')::boolean, false)
   GROUP BY 1, 2, 3
  HAVING count(DISTINCT i.owner_id) >= 5
   ORDER BY 4 DESC, 1, 2, 3 LIMIT 2000
$$;
REVOKE ALL ON FUNCTION core.equation_use(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.equation_use(integer) TO n3_app;

RESET ROLE;
COMMIT;
