-- =============================================================================
-- 128 — Ekran görüntülü geri bildirim.
--
-- Kişi gördüğü ekranı bildirir: bir ya da birkaç neden seçer, isterse yazar; ekranın resmi eklenir. Bildirim bir sonuçla kapanır ve sonuç
-- kişiye döner. Nedenler ve sonuçlar kodda ya da burada değil, db/seed/feedback.json'dadır.
--   * Bildirimi yalnız gönderen ve güven yöneticisi görür; resmi yalnız güven yöneticisi açar.
--   * Resim, karardan 30 gün sonra, karar verilmese de 180 gün sonra silinir (gece görevi). Bildirimin kendisi durur.
--   * Misafirken gönderilen bildirim, kişi kaydolunca hesabında görünür.
--
-- Çalıştırma (depo klasöründen, 127'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/128_feedback.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.feedback (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  kinds       text[] NOT NULL CHECK (cardinality(kinds) BETWEEN 1 AND 20 AND array_to_string(kinds, ' ', '?') ~ '^[a-z][a-z0-9_]{1,39}( [a-z][a-z0-9_]{1,39})*$'),
  note        text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 500),
  context     jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(context) = 'object' AND pg_column_size(context) < 2000),
  shot        bytea CHECK (shot IS NULL OR octet_length(shot) BETWEEN 100 AND 409600),
  result      text CHECK (result IS NULL OR result ~ '^[a-z][a-z0-9_]{1,39}$'),
  answer      text CHECK (answer IS NULL OR length(answer) BETWEEN 1 AND 300),
  decided_by  uuid,
  decided_at  timestamptz,
  seen_at     timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.feedback ALTER COLUMN shot SET STORAGE EXTERNAL;   -- JPEG yeniden sıkışmaz
CREATE INDEX IF NOT EXISTS feedback_owner_idx ON core.feedback (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS feedback_open_idx ON core.feedback (created_at) WHERE decided_at IS NULL;
CREATE INDEX IF NOT EXISTS feedback_shot_idx ON core.feedback (created_at) WHERE shot IS NOT NULL;

ALTER TABLE core.feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.feedback FORCE ROW LEVEL SECURITY;          -- ilke yok: tabloya yalnız aşağıdaki fonksiyonlarla ulaşılır

CREATE OR REPLACE FUNCTION core.feedback_add(p_kinds text[], p_note text, p_context jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_id uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (SELECT count(*) FROM core.feedback WHERE owner_id = v_me AND created_at > now() - interval '1 day') >= 20 THEN
    RAISE EXCEPTION 'gunluk bildirim siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.feedback (owner_id, kinds, note, context) VALUES (v_me, p_kinds, nullif(btrim(p_note), ''), coalesce(p_context, '{}'))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Ekranın resmi bildirimden hemen sonra, bir kez eklenir.
CREATE OR REPLACE FUNCTION core.feedback_shot_add(p_id uuid, p_body bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.feedback SET shot = p_body
   WHERE id = p_id AND owner_id = core.current_owner() AND shot IS NULL AND decided_at IS NULL AND created_at > now() - interval '1 hour';
  RETURN FOUND;
END $$;

-- Kişinin son bildirimleri ve sonuçları.
CREATE OR REPLACE FUNCTION core.feedback_mine(p_limit integer DEFAULT 5)
RETURNS TABLE (id uuid, kinds text[], note text, result text, answer text, seen boolean, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT f.id, f.kinds, f.note, f.result, f.answer, f.seen_at IS NOT NULL, f.created_at
    FROM core.feedback f
   WHERE f.owner_id = core.current_owner()
   ORDER BY f.created_at DESC LIMIT least(p_limit, 20)
$$;

CREATE OR REPLACE FUNCTION core.feedback_seen(p_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.feedback SET seen_at = now()
   WHERE id = p_id AND owner_id = core.current_owner() AND decided_at IS NOT NULL AND seen_at IS NULL;
  RETURN FOUND;
END $$;

-- Misafir hesaba birleşince (008: düğüme merged_into yazılır) bildirimleri de geçer.
CREATE OR REPLACE FUNCTION core.feedback_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.feedback SET owner_id = (NEW.attributes ->> 'merged_into')::uuid WHERE owner_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS feedback_follow ON core.nodes;
CREATE TRIGGER feedback_follow AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.attributes ? 'merged_into' AND NOT OLD.attributes ? 'merged_into') EXECUTE FUNCTION core.feedback_follow();

-- ---------------------------------------------------------------------------
-- Yönetim (güven yöneticisi)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_feedback(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, kinds text[], note text, context jsonb, has_shot boolean, verified boolean, created_at timestamptz, waiting bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY SELECT f.id, f.kinds, f.note, f.context, f.shot IS NOT NULL,
                      EXISTS (SELECT 1 FROM core.identities i WHERE i.owner_id = f.owner_id AND i.verified_at IS NOT NULL),
                      f.created_at, count(*) OVER ()
                 FROM core.feedback f WHERE f.decided_at IS NULL
                ORDER BY f.created_at DESC LIMIT greatest(1, least(p_limit, 200));
END $$;

CREATE OR REPLACE FUNCTION core.admin_feedback_shot(p_id uuid) RETURNS bytea
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN (SELECT f.shot FROM core.feedback f WHERE f.id = p_id);
END $$;

CREATE OR REPLACE FUNCTION core.admin_feedback_decide(p_id uuid, p_result text, p_answer text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
BEGIN
  UPDATE core.feedback SET result = p_result, answer = nullif(btrim(p_answer), ''), decided_by = v_me, decided_at = now()
   WHERE id = p_id AND decided_at IS NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bildirim bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'feedback.decide', 'feedback', p_id, nullif(btrim(p_answer), ''), jsonb_build_object('result', p_result));
END $$;

-- Gece görevi (python -m app.privacy.retention): süresi dolan resimler silinir, bildirim durur.
CREATE OR REPLACE FUNCTION core.feedback_shots_purge() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_n integer;
BEGIN
  UPDATE core.feedback SET shot = NULL
   WHERE shot IS NOT NULL AND (decided_at < now() - interval '30 days' OR created_at < now() - interval '180 days');
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.feedback_add(text[], text, jsonb), core.feedback_shot_add(uuid, bytea), core.feedback_mine(integer),
  core.feedback_seen(uuid), core.feedback_follow(), core.admin_feedback(integer), core.admin_feedback_shot(uuid),
  core.admin_feedback_decide(uuid, text, text), core.feedback_shots_purge() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.feedback_add(text[], text, jsonb), core.feedback_shot_add(uuid, bytea), core.feedback_mine(integer),
  core.feedback_seen(uuid), core.admin_feedback(integer), core.admin_feedback_shot(uuid),
  core.admin_feedback_decide(uuid, text, text), core.feedback_shots_purge() TO n3_app;

RESET ROLE;
COMMIT;
