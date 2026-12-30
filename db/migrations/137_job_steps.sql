-- =============================================================================
-- 137 — Adımlı iş: hiçbir kalıba uymayan iş de baştan sona yürür.
--
-- Bugüne kadar her iş teklif, ilan, katılım ya da belge kalıplarından birine sokuluyordu; uymayan iş açılamıyordu. Yeni `steps` akışında
-- sistem ihtiyacı anlar, işi adımlara böler, kendi yapabildiği adımı yapar, kişinin ve başkalarının adımlarını takip eder, bir yol
-- tıkanınca adımları yeniler ve sonunda "ihtiyacın karşılandı mı?" diye sorar. İlan, teklif, randevu ve belge bu akışta birer adımdır:
-- adım başka bir işi başlatır (child_id), o iş bitince adım da biter.
--   * 030 ve 031 yeniden çalıştırılır: "İhtiyaç karşılandı" sonucu, `steps` akışı ve onu kullanan `solve` işlemi.
--   * core.job_steps: her adımın kimin olduğu, durumu, sonucu, son tarihi ve kimin ne zaman bitirdiği. Yalnız işin sahibi görür.
--   * İşin kaydı silinince adımları da silinir.
--
-- Çalıştırma (depo klasöründen, 136'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/137_job_steps.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 030_outcomes.sql
\ir 031_actions.sql
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.job_steps (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id  uuid NOT NULL REFERENCES core.intents(id) ON DELETE CASCADE,
  pos        smallint NOT NULL CHECK (pos BETWEEN 1 AND 60),            -- ekrandaki sıra
  what       text NOT NULL CHECK (length(what) BETWEEN 2 AND 160),
  how        text CHECK (length(how) <= 600),
  who        text NOT NULL CHECK (who IN ('system', 'me', 'other')),    -- adımı kim atar
  by_name    text CHECK (length(by_name) <= 80),                        -- başkasıysa kim ("Tapu müdürlüğü")
  route      text CHECK (route ~ '^[a-z][a-z0-9_]{1,39}$'),             -- adım başka bir iş açacaksa işlemi
  say        text CHECK (length(say) <= 200),                           -- o işi başlatan cümle
  reads      jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(reads) = 'array'),   -- sistemin okuyacağı kaynaklar
  needs      uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(needs) <= 20),       -- önce bitmesi gereken adımlar
  due        date,
  state      text NOT NULL DEFAULT 'todo' CHECK (state IN ('todo', 'done', 'failed', 'dropped')),
  result     text CHECK (length(result) <= 8000),
  links      jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(links) = 'array'),
  child_id   uuid REFERENCES core.intents(id) ON DELETE SET NULL,
  done_by    text CHECK (done_by IN ('system', 'me', 'other')),
  done_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((state = 'done') = (done_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS job_steps_intent_idx ON core.job_steps (intent_id, pos);
CREATE INDEX IF NOT EXISTS job_steps_owner_idx ON core.job_steps (owner_id);
CREATE INDEX IF NOT EXISTS job_steps_child_idx ON core.job_steps (child_id) WHERE child_id IS NOT NULL;
DROP TRIGGER IF EXISTS job_steps_touch ON core.job_steps;
CREATE TRIGGER job_steps_touch BEFORE UPDATE ON core.job_steps FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.job_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.job_steps FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS job_steps_own ON core.job_steps;
CREATE POLICY job_steps_own ON core.job_steps TO n3_app
  USING (owner_id = (SELECT core.current_owner()))
  WITH CHECK (owner_id = (SELECT core.current_owner())
              AND EXISTS (SELECT 1 FROM core.intents i WHERE i.id = intent_id AND i.owner_id = (SELECT core.current_owner())));
REVOKE ALL ON core.job_steps FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON core.job_steps TO n3_app;

CREATE OR REPLACE FUNCTION core.job_steps_erase() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.job_steps WHERE intent_id = NEW.id AND owner_id = NEW.owner_id;
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION core.job_steps_erase() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.job_steps_erase() TO n3_app, n3_worker;
DROP TRIGGER IF EXISTS intents_job_steps_erase ON core.intents;
CREATE TRIGGER intents_job_steps_erase AFTER UPDATE OF constraints ON core.intents
  FOR EACH ROW WHEN (NEW.constraints ? 'erased' AND NOT OLD.constraints ? 'erased') EXECUTE FUNCTION core.job_steps_erase();

RESET ROLE;
COMMIT;
