-- =============================================================================
-- 126 — Öğrenme beklemesin: sohbet ve iş örnekleri silinmeyi beklemeden, aynı gece veri setine geçer (Anayasa 16.3, v1.47).
--
-- Önceden örnek ancak kayıt silinirken alınıyordu: işe bağlanmamış sohbette 30 gün, kapanmış işte 3 yıl sonra. Kural proje
-- sahibinindir: sohbet dahil bütün veri öğrenmede kullanılır, yalnız kişisel bilgiler kullanılmaz (2026-12-28).
--   * core.learn_due: biten işler (sonucu ne olursa olsun) ve iki saattir yazılmayan işsiz sohbetler. Yalnız kimlik döner; örnek
--     sahibin bağlamında alınır ve kişisel bilgilerinden arındırılır (app/privacy/anonymize.py).
--   * Yalnız yeni aydınlatma metnini görmüş kişi girer (p_notice). Öğrenmeye katılmayan hesap ve özel nitelikli iş girmez.
--   * core.learn_marks: nereye kadar alındığı. Aynı konuşma ikinci kez, silinirken de girmez. Örneğin kendisi burada yazmaz.
--
-- Çalıştırma (125'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/126_learn_now.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.learn_marks (
  owner_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id uuid REFERENCES core.intents(id) ON DELETE CASCADE,      -- boş: işe bağlanmamış sohbet
  until     timestamptz NOT NULL,
  UNIQUE NULLS NOT DISTINCT (owner_id, intent_id)
);
CREATE INDEX IF NOT EXISTS learn_marks_intent_idx ON core.learn_marks (intent_id) WHERE intent_id IS NOT NULL;
ALTER TABLE core.learn_marks ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.learn_marks FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS learn_marks_own ON core.learn_marks;
CREATE POLICY learn_marks_own ON core.learn_marks TO n3_app, n3_worker
  USING (owner_id = core.current_owner()) WITH CHECK (owner_id = core.current_owner());
REVOKE ALL ON core.learn_marks FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON core.learn_marks TO n3_app, n3_worker;

CREATE INDEX IF NOT EXISTS events_notice_idx ON core.events (owner_id) WHERE kind = 'privacy_notice_ack';

CREATE OR REPLACE FUNCTION core.learn_due(p_notice integer, p_limit integer DEFAULT 500) RETURNS TABLE (owner_id uuid, intent_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH due AS (
    SELECT i.owner_id, i.id AS intent_id FROM core.intents i
     WHERE (i.state IN ('closed', 'failed', 'expired', 'cancelled') OR i.ttl_expires_at <= now())
       AND NOT i.constraints ? 'erased' AND NOT i.constraints ? 'talk_erased_at'
       AND NOT EXISTS (SELECT 1 FROM core.learn_marks m WHERE m.intent_id = i.id)
    UNION ALL
    SELECT e.owner_id, NULL::uuid FROM core.events e
     WHERE e.intent_id IS NULL AND e.kind IN ('chat_message', 'chat_reply')
       AND e.created_at > coalesce((SELECT m.until FROM core.learn_marks m WHERE m.owner_id = e.owner_id AND m.intent_id IS NULL), '-infinity')
     GROUP BY e.owner_id HAVING max(e.created_at) < now() - interval '2 hours'
  )
  SELECT d.owner_id, d.intent_id FROM due d JOIN core.nodes p ON p.id = d.owner_id
   WHERE NOT coalesce((p.attributes ->> 'dataset_opt_out')::boolean, false)
     AND EXISTS (SELECT 1 FROM core.events a WHERE a.owner_id = d.owner_id AND a.kind = 'privacy_notice_ack'
                    AND substring(a.payload ->> 'notice_version' FROM '^v([0-9]{1,4})$')::integer >= p_notice)
   ORDER BY d.owner_id, d.intent_id LIMIT least(p_limit, 5000)
$$;
REVOKE ALL ON FUNCTION core.learn_due(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.learn_due(integer, integer) TO n3_app, n3_worker;
COMMIT;
