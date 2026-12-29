-- =============================================================================
-- 129 — Süren işe sonradan gelen karşılık haber olur (Anayasa 1.1, 2.5).
--
-- Kişi bir şey arar, o gün yoktur; iş açık kalır. Eşleştirme görevi (124) yeni gelen kaydın bu işi karşıladığına karar verince
-- kayıt buraya düşer, kişi siteye girince ana ekranında görür. İki taraf için de aynıdır: arayan yeni ürünü, sunan yeni talebi.
--   * core.job_news: iş ve kayıt başına tek satır. Kişi bir kez görür; kaydın metni değişip yeniden okunsa da tekrar haber olmaz.
--   * Yalnız işten sonra yayına giren kayıt haberdir; işe başlarken zaten yayında olan, önerilerde görünür.
--   * core.feedback_waiting: güven yöneticisine, karar bekleyen geri bildirim (128) sayısı.
-- Çalıştırılmazsa ana ekranda haber çıkmaz, eşleştirme ve öneriler bugünkü gibi sürer.
--
-- Çalıştırma (depo klasöründen, 128'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/129_job_news.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.job_news (
  intent_id  uuid NOT NULL REFERENCES core.intents(id) ON DELETE CASCADE,
  listing_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  seen_at    timestamptz,
  PRIMARY KEY (intent_id, listing_id)
);
CREATE INDEX IF NOT EXISTS job_news_new_idx ON core.job_news (owner_id, created_at DESC) WHERE seen_at IS NULL;
CREATE INDEX IF NOT EXISTS job_news_listing_idx ON core.job_news (listing_id);
CREATE INDEX IF NOT EXISTS job_news_owner_idx ON core.job_news (owner_id);
ALTER TABLE core.job_news ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.job_news FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS job_news_own ON core.job_news;
CREATE POLICY job_news_own ON core.job_news TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.job_news FROM PUBLIC;
GRANT SELECT, UPDATE ON core.job_news TO n3_app, n3_worker;      -- satırı yalnız aşağıdaki işlev açar

-- Uyduğuna karar verilen kayıtlardan işten sonra yayına girenler. Yayına giriş anı anlam satırındadır (124: yayından kalkınca
-- silinir, dönünce yeniden açılır). Misafirken açılan iş hesaba geçtiyse haberi de geçer.
CREATE OR REPLACE FUNCTION core.job_news_add(p_intent uuid, p_listings uuid[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_n integer;
BEGIN
  INSERT INTO core.job_news AS w (intent_id, listing_id, owner_id)
  SELECT i.id, v.node_id, i.owner_id
    FROM core.intents i JOIN core.listing_vectors v ON v.node_id = ANY (p_listings) AND v.created_at > i.created_at
   WHERE i.id = p_intent AND i.owner_id = core.current_owner()
  ON CONFLICT (intent_id, listing_id) DO UPDATE SET owner_id = EXCLUDED.owner_id WHERE w.owner_id <> EXCLUDED.owner_id;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

CREATE OR REPLACE FUNCTION core.feedback_waiting() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'trust' = ANY (core.admin_me()) THEN (SELECT count(*) FROM core.feedback WHERE decided_at IS NULL) END
$$;

REVOKE ALL ON FUNCTION core.job_news_add(uuid, uuid[]), core.feedback_waiting() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.job_news_add(uuid, uuid[]), core.feedback_waiting() TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
