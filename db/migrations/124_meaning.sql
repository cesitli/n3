-- =============================================================================
-- 124 — Anlamla eşleştirme (Anayasa 1.1, 2.3, 2.5, 16.1): vektör aday bulur, denklem süzer, yapay zekâ adayı bir kez okur.
--
-- Bugüne kadar süren bir işin karşılığı harf benzerliğiyle aranıyordu: "kapıda kaldım" yazana "Çilingir" çıkmıyordu.
--   * core.listing_vectors: yayındaki her kaydın anlamı (tetikleyici satırı açar, vektörü arka plan görevi yazar). Kaydın
--     yanı (arz / talep) ve ili de buradadır, arama yalnız karşı tarafta yapılır. core.nodes'a yazılmaz: fiyatı değişen
--     ürün anlam dizinine dokunmaz, vektör yazılınca da kaydın güncellenme zamanı değişmez.
--   * core.job_meaning: süren işin anlamı ve en son ne zaman arandığı. Yalnız sahibi görür; işler arasında arama yapılmaz (2.5).
--   * core.job_matches: yapay zekânın bir iş ile bir kayıt için verdiği karar. Kaydın ya da işin metni değişmedikçe bir daha sorulmaz.
-- Görev: python -m app.meaning.worker (README). Görev çalışmıyorsa öneriler bugünkü gibi harf benzerliğinden gelir.
--
-- Çalıştırma (depo klasöründen, 123'ten sonra; tekrar çalıştırılabilir; pgvector 0.8 ya da yenisi). "lock timeout" yazarsa katalog
-- görevi çalışıyordur, hiçbir şey değişmemiştir; birkaç dakika sonra yeniden çalıştırın:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/124_meaning.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';   -- uzun süren bir işlem varsa siteyi bekletmeden vazgeçer
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.listing_vectors (
  node_id     uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  side        text NOT NULL CHECK (side IN ('demand', 'supply')),
  city        text,
  text_hash   text NOT NULL,
  model       text,                                     -- hangi modelin vektörü; başka modelinki aramaya girmez
  embedding   halfvec(1024),                            -- yarım duyarlık: yarı yer, sıralama aynı
  embedded_at timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS listing_vectors_due_idx ON core.listing_vectors (created_at DESC) WHERE embedding IS NULL;
CREATE INDEX IF NOT EXISTS listing_vectors_supply_idx ON core.listing_vectors USING hnsw (embedding halfvec_cosine_ops) WHERE side = 'supply' AND embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS listing_vectors_demand_idx ON core.listing_vectors USING hnsw (embedding halfvec_cosine_ops) WHERE side = 'demand' AND embedding IS NOT NULL;
ALTER TABLE core.listing_vectors ENABLE ROW LEVEL SECURITY;      -- ilke yok: yalnız aşağıdaki işlevlerle
ALTER TABLE core.listing_vectors FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.listing_vectors FROM PUBLIC;

CREATE TABLE IF NOT EXISTS core.job_meaning (
  intent_id  uuid PRIMARY KEY REFERENCES core.intents(id) ON DELETE CASCADE,
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  text_hash  text,
  model      text,
  embedding  halfvec(1024),                             -- henüz aranmayan ya da karşılığı aranmayan işte boş
  checked_at timestamptz,
  due_at     timestamptz NOT NULL DEFAULT now()          -- karşılığının bir daha aranacağı an
);
CREATE INDEX IF NOT EXISTS job_meaning_owner_idx ON core.job_meaning (owner_id);
CREATE INDEX IF NOT EXISTS job_meaning_due_idx ON core.job_meaning (due_at);
CREATE TABLE IF NOT EXISTS core.job_matches (
  intent_id  uuid NOT NULL REFERENCES core.intents(id) ON DELETE CASCADE,
  listing_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  fits       boolean NOT NULL,
  text_hash  text NOT NULL,                             -- işin ve kaydın o günkü metni
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (intent_id, listing_id)
);
CREATE INDEX IF NOT EXISTS job_matches_listing_idx ON core.job_matches (listing_id);
CREATE INDEX IF NOT EXISTS job_matches_owner_idx ON core.job_matches (owner_id);
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['job_meaning', 'job_matches'] LOOP
    EXECUTE format('ALTER TABLE core.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE core.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS %I ON core.%I', t || '_own', t);
    EXECUTE format('CREATE POLICY %I ON core.%I TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()))', t || '_own', t);
    EXECUTE format('REVOKE ALL ON core.%I FROM PUBLIC', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON core.%I TO n3_app, n3_worker', t);
  END LOOP;
END $$;

-- Açılan ve değişen iş hemen sıraya girer. Kapanan, kaydı silinen, özel nitelikli olduğu anlaşılan ya da kuruma taşınan (040)
-- işin anlamı ve kararları o anda silinir.
CREATE OR REPLACE FUNCTION core.job_meaning_keep() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_open boolean := NEW.owner_id IS NOT NULL AND NEW.state NOT IN ('closed', 'failed', 'expired', 'cancelled') AND NOT NEW.constraints ? 'erased'
                    AND coalesce(NEW.constraints ->> 'sensitive_flag', 'false') <> 'true';
BEGIN
  IF TG_OP = 'UPDATE' AND (NOT v_open OR NEW.owner_id IS DISTINCT FROM OLD.owner_id) THEN
    DELETE FROM core.job_meaning WHERE intent_id = NEW.id;
    DELETE FROM core.job_matches WHERE intent_id = NEW.id;
  END IF;
  IF v_open THEN
    INSERT INTO core.job_meaning (intent_id, owner_id) VALUES (NEW.id, NEW.owner_id) ON CONFLICT (intent_id) DO UPDATE SET due_at = now();
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS job_meaning_new ON core.intents;
CREATE TRIGGER job_meaning_new AFTER INSERT ON core.intents FOR EACH ROW EXECUTE FUNCTION core.job_meaning_keep();
DROP TRIGGER IF EXISTS job_meaning_edit ON core.intents;
CREATE TRIGGER job_meaning_edit AFTER UPDATE ON core.intents FOR EACH ROW
  WHEN ((OLD.owner_id, OLD.state, OLD.kind, OLD.goal_summary, OLD.constraints, OLD.role_edge_id)
        IS DISTINCT FROM (NEW.owner_id, NEW.state, NEW.kind, NEW.goal_summary, NEW.constraints, NEW.role_edge_id))
  EXECUTE FUNCTION core.job_meaning_keep();
INSERT INTO core.job_meaning (intent_id, owner_id)
SELECT i.id, i.owner_id FROM core.intents i
 WHERE i.owner_id IS NOT NULL AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') AND i.ttl_expires_at > now() AND NOT i.constraints ? 'erased'
   AND coalesce(i.constraints ->> 'sensitive_flag', 'false') <> 'true'
ON CONFLICT DO NOTHING;

-- Kaydın anlamını taşıyan, zaten herkese açık metni: ne olduğu, başlığı, sahibinin yazdığı tanıtımın başı.
CREATE OR REPLACE FUNCTION core.listing_meaning(p_name text, p_attrs jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT coalesce(nullif(p_attrs ->> 'object', ''), nullif(p_attrs ->> 'topic', '') , p_name)
         || coalesce(' ' || nullif(p_attrs ->> 'action', ''), '') || ': ' || p_name
         || CASE WHEN jsonb_typeof(p_attrs -> 'text') = 'string' THEN '. ' || left(p_attrs ->> 'text', 200) ELSE '' END
$$;

CREATE OR REPLACE FUNCTION core.listing_vector_keep() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_side text := CASE WHEN NEW.attributes ->> 'side' = 'demand' THEN 'demand' ELSE 'supply' END;
  v_city text := coalesce(NEW.attributes #>> '{area,city}', NEW.attributes #>> '{place,city}');
  v_hash text;
BEGIN
  IF NEW.visibility <> 'public' OR NEW.status <> 'active' OR NEW.attributes ? 'unlisted' THEN
    DELETE FROM core.listing_vectors WHERE node_id = NEW.id;
    RETURN NULL;
  END IF;
  v_hash := left(md5(core.listing_meaning(NEW.name, NEW.attributes)), 16);
  IF TG_OP = 'UPDATE' THEN      -- metni değişen kayıt için eski kararlar geçersiz
    DELETE FROM core.job_matches m USING core.listing_vectors v WHERE v.node_id = NEW.id AND v.text_hash <> v_hash AND m.listing_id = NEW.id;
  END IF;
  INSERT INTO core.listing_vectors AS v (node_id, side, city, text_hash) VALUES (NEW.id, v_side, v_city, v_hash)
  ON CONFLICT (node_id) DO UPDATE SET side = v_side, city = v_city, text_hash = v_hash,
         embedding = CASE WHEN v.text_hash = v_hash THEN v.embedding END, embedded_at = CASE WHEN v.text_hash = v_hash THEN v.embedded_at END
   WHERE (v.side, v.city, v.text_hash) IS DISTINCT FROM (v_side, v_city, v_hash);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS listing_vector_new ON core.nodes;
CREATE TRIGGER listing_vector_new AFTER INSERT ON core.nodes FOR EACH ROW
  WHEN (NEW.kind = 'listing' AND NEW.visibility = 'public' AND NEW.status = 'active') EXECUTE FUNCTION core.listing_vector_keep();
DROP TRIGGER IF EXISTS listing_vector_edit ON core.nodes;
CREATE TRIGGER listing_vector_edit AFTER UPDATE OF name, attributes, status, visibility ON core.nodes FOR EACH ROW
  WHEN (NEW.kind = 'listing') EXECUTE FUNCTION core.listing_vector_keep();

INSERT INTO core.listing_vectors (node_id, side, city, text_hash)
SELECT n.id, CASE WHEN n.attributes ->> 'side' = 'demand' THEN 'demand' ELSE 'supply' END,
       coalesce(n.attributes #>> '{area,city}', n.attributes #>> '{place,city}'), left(md5(core.listing_meaning(n.name, n.attributes)), 16)
  FROM core.nodes n
 WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND NOT n.attributes ? 'unlisted'
ON CONFLICT DO NOTHING;

-- Görev: anlamı yazılmamış kayıtlar (yenisi önce). Metinleri zaten herkese açıktır.
CREATE OR REPLACE FUNCTION core.listing_vectors_due(p_limit integer) RETURNS TABLE (id uuid, text_hash text, body text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT v.node_id, v.text_hash, core.listing_meaning(n.name, n.attributes)
    FROM (SELECT * FROM core.listing_vectors WHERE embedding IS NULL ORDER BY created_at DESC LIMIT least(p_limit, 500)) v
    JOIN core.nodes n ON n.id = v.node_id
$$;
-- Bu arada metni değişen kayda yazılmaz; sırada kalır.
CREATE OR REPLACE FUNCTION core.listing_vector_set(p_id uuid, p_hash text, p_model text, p_vec halfvec) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.listing_vectors SET embedding = p_vec, model = p_model, embedded_at = clock_timestamp()
   WHERE node_id = p_id AND text_hash = p_hash RETURNING true
$$;
-- Model değişince eski vektörler yeniden sıraya girer.
CREATE OR REPLACE FUNCTION core.listing_vectors_reset(p_model text) RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH x AS (UPDATE core.listing_vectors SET embedding = NULL, embedded_at = NULL WHERE embedding IS NOT NULL AND model IS DISTINCT FROM p_model RETURNING 1)
  SELECT count(*) FROM x
$$;

-- Görev: sırası gelen işler, yarısı en yeniler (az önce açılan iş beklemesin), yarısı en çok bekleyenler. Özel nitelikli rolün
-- işi girmez (8.2). Yalnız kimlik döner, iş kendi sahibinin kapsamında okunur.
CREATE OR REPLACE FUNCTION core.match_jobs_due(p_limit integer) RETURNS TABLE (id uuid, owner_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH due AS (
    (SELECT m.intent_id FROM core.job_meaning m WHERE m.due_at <= now() ORDER BY m.due_at DESC LIMIT (least(p_limit, 500) + 1) / 2)
    UNION
    (SELECT m.intent_id FROM core.job_meaning m WHERE m.due_at <= now() ORDER BY m.due_at LIMIT (least(p_limit, 500) + 1) / 2))
  SELECT i.id, i.owner_id FROM due JOIN core.intents i ON i.id = due.intent_id
$$;

-- Karşı taraftaki, anlamca en yakın yayındaki kayıtlar: p_city içindekiler, sonra bütün yerler. Bakanın kendi kayıtları girmez.
CREATE OR REPLACE FUNCTION core.listing_near(p_vec halfvec, p_model text, p_side text, p_city text, p_limit integer)
RETURNS TABLE (id uuid, dist real, here boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_sql text := $q$
    SELECT v.node_id, (v.embedding <=> $1)::real, %s
      FROM core.listing_vectors v JOIN core.nodes n ON n.id = v.node_id
     WHERE v.side = %L AND v.embedding IS NOT NULL AND v.model = $2 %s
       AND n.owner_id <> $3 AND n.status = 'active' AND n.visibility = 'public' AND (n.attributes ->> 'expires_at')::timestamptz > now()
     ORDER BY v.embedding <=> $1 LIMIT $4 $q$;
BEGIN
  IF v_me IS NULL OR p_side NOT IN ('demand', 'supply') THEN
    RETURN;
  END IF;
  PERFORM set_config('hnsw.iterative_scan', 'strict_order', true), set_config('hnsw.ef_search', '80', true);
  IF p_city IS NOT NULL THEN
    RETURN QUERY EXECUTE format(v_sql, 'true', p_side, 'AND v.city = $5') USING p_vec, p_model, v_me, least(p_limit, 50), p_city;
  END IF;
  RETURN QUERY EXECUTE format(v_sql, 'false', p_side, CASE WHEN p_city IS NOT NULL THEN 'AND v.city IS DISTINCT FROM $5' ELSE '' END) USING p_vec, p_model, v_me, least(p_limit, 50), p_city;
END $$;

REVOKE ALL ON FUNCTION core.listing_vector_keep(), core.job_meaning_keep(), core.listing_meaning(text, jsonb), core.listing_vectors_due(integer), core.listing_vector_set(uuid, text, text, halfvec),
  core.listing_vectors_reset(text), core.match_jobs_due(integer), core.listing_near(halfvec, text, text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_meaning(text, jsonb), core.listing_vectors_due(integer), core.listing_vector_set(uuid, text, text, halfvec),
  core.listing_vectors_reset(text), core.match_jobs_due(integer), core.listing_near(halfvec, text, text, text, integer) TO n3_app, n3_worker;
COMMIT;
