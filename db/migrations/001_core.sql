-- =============================================================================
-- N3 v2 | 001 | Çekirdek şema (Dilim 1)
-- Gereksinim: PostgreSQL 18 (yerleşik uuidv7), pgvector, pg_trgm
-- Çalıştırma: boş bir veritabanında SUPERUSER ile:  psql -d n3_v2 -f n3_v2_001_core.sql
-- Anayasa: N3-Anayasa-v1.md | Sözleşmeler: N3-Sozlesmeler-v1.md
-- =============================================================================
\set ON_ERROR_STOP on

-- -----------------------------------------------------------------------------
-- 0. Roller
--   n3_admin : tabloların sahibi, RLS'i atlar (yalnızca migration ve SECURITY DEFINER fonksiyonlar)
--   n3_app   : API uygulaması (RLS'e tabidir)
--   n3_worker: arka plan işleri (RLS'e tabidir; iş kuyruğunu tüm sahipler için görür)
-- Giriş yapacak kullanıcıları ayrıca oluşturun, örn:
--   CREATE ROLE api    LOGIN PASSWORD '...' IN ROLE n3_app;
--   CREATE ROLE worker LOGIN PASSWORD '...' IN ROLE n3_worker;
-- -----------------------------------------------------------------------------
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_admin') THEN
    CREATE ROLE n3_admin NOLOGIN BYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_app') THEN
    CREATE ROLE n3_app NOLOGIN NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_worker') THEN
    CREATE ROLE n3_worker NOLOGIN NOBYPASSRLS;
  END IF;
END $$;

-- -----------------------------------------------------------------------------
-- 1. Eklentiler (ayrı şemada) ve çekirdek şema
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector  WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;

CREATE SCHEMA IF NOT EXISTS core AUTHORIZATION n3_admin;
REVOKE ALL ON SCHEMA core FROM PUBLIC;
GRANT USAGE ON SCHEMA extensions TO n3_admin, n3_app, n3_worker;
GRANT USAGE ON SCHEMA core TO n3_app, n3_worker;

ALTER ROLE n3_app    SET search_path = core, extensions, pg_catalog;
ALTER ROLE n3_worker SET search_path = core, extensions, pg_catalog;
ALTER ROLE n3_admin  SET search_path = core, extensions, pg_catalog;

-- Bundan sonraki her şey n3_admin'e ait olur.
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- -----------------------------------------------------------------------------
-- 2. Yardımcı fonksiyonlar
-- -----------------------------------------------------------------------------

-- Oturum sahibi. Ayar yoksa NULL döner => hiçbir satır eşleşmez (varsayılan: reddet).
-- Uygulama her işlemde:  SET LOCAL app.owner_id = '<uuid>';   (PgBouncer işlem modunda güvenlidir)
CREATE FUNCTION core.current_owner() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT NULLIF(current_setting('app.owner_id', true), '')::uuid $$;

CREATE FUNCTION core.touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- Yalnızca eklenebilir tablolar: n3_admin dışında UPDATE/DELETE reddedilir.
-- (KVKK silme talebi n3_admin sahipli kontrollü fonksiyonla yapılır.)
CREATE FUNCTION core.forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF current_user = 'n3_admin' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION '% tablosu yalnizca eklenebilir (% yasak)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;

-- Niyet durum koruması: bitmiş niyet yeniden açılamaz.
CREATE FUNCTION core.guard_intent_state() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.state IN ('closed','failed','expired','cancelled')
     AND NEW.state IS DISTINCT FROM OLD.state THEN
    RAISE EXCEPTION 'Bitmis niyet (%) yeniden acilamaz', OLD.state
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.state IN ('closed','failed','expired','cancelled') AND NEW.closed_at IS NULL THEN
    NEW.closed_at := now();
  END IF;
  RETURN NEW;
END $$;

-- -----------------------------------------------------------------------------
-- 3. ÇEKİRDEK: nodes / edges / intents / memories
-- -----------------------------------------------------------------------------

-- 3.1 nodes: her varlık ve nesne (kişi, sağlayıcı, rol, tür, araç, ilan, reçete...)
--   owner_id NULL  => platforma ait (tür, rol sözlüğü, referans veri)
--   Kişi düğümünde owner_id = id (kullanıcı kendi kapsamının sahibidir).
CREATE TABLE core.nodes (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id     uuid REFERENCES core.nodes(id) ON DELETE CASCADE,
  kind         text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{1,39}$'),
  type_id      uuid REFERENCES core.nodes(id) ON DELETE SET NULL,   -- tür de bir düğümdür
  name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 300),
  attributes   jsonb NOT NULL DEFAULT '{}'::jsonb
               CHECK (jsonb_typeof(attributes) = 'object' AND pg_column_size(attributes) < 65536),
  visibility   text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private','public')),
  status       text NOT NULL DEFAULT 'active'  CHECK (status IN ('proposed','active','archived')),
  source       text,                                                -- 'user','contact_pick','system','recipe',...
  embedding       extensions.vector(1024),                          -- BOYUT: seçilen embedding modeline göre ayarlayın
  embedding_model text,
  embedded_at     timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, owner_id)
);
CREATE INDEX nodes_owner_kind_idx ON core.nodes (owner_id, kind);
CREATE INDEX nodes_name_trgm_idx  ON core.nodes USING gin (name extensions.gin_trgm_ops);
CREATE UNIQUE INDEX nodes_platform_unique_idx ON core.nodes (kind, name) WHERE owner_id IS NULL;
-- Yalnızca herkese açık düğümler için vektör indeksi (özel veriler kullanıcı süzgeciyle taranır).
CREATE INDEX nodes_public_embedding_idx ON core.nodes
  USING hnsw (embedding extensions.vector_cosine_ops)
  WHERE visibility = 'public' AND embedding IS NOT NULL;
CREATE TRIGGER nodes_touch BEFORE UPDATE ON core.nodes
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

-- 3.2 edges: ilişki, rol bağı, izin ve güven
--   Kullanıcının rolleri: (kişi) --holds_role--> (rol düğümü)  => bu kenarın id'si "rol kapsamı"dır.
CREATE TABLE core.edges (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  source_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  target_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  role         text NOT NULL CHECK (role ~ '^[a-z][a-z0-9_]{1,39}$'),
  attributes   jsonb NOT NULL DEFAULT '{}'::jsonb
               CHECK (jsonb_typeof(attributes) = 'object' AND pg_column_size(attributes) < 32768),
  status       text NOT NULL DEFAULT 'active' CHECK (status IN ('proposed','active','revoked')),
  -- Güven: örnek sayısını taşır (Beta(2,2) önsel). 1 olumlu geri bildirim != 50 işlem.
  trust_pos    integer NOT NULL DEFAULT 0 CHECK (trust_pos >= 0),
  trust_neg    integer NOT NULL DEFAULT 0 CHECK (trust_neg >= 0),
  trust_score  numeric(5,4) GENERATED ALWAYS AS
               ((trust_pos + 2)::numeric / (trust_pos + trust_neg + 4)) STORED,
  valid_from   timestamptz NOT NULL DEFAULT now(),
  valid_until  timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (source_id <> target_id),
  CHECK (valid_until IS NULL OR valid_until > valid_from),
  UNIQUE (id, owner_id)
);
CREATE UNIQUE INDEX edges_unique_active_idx ON core.edges (source_id, target_id, role) WHERE status <> 'revoked';
CREATE INDEX edges_owner_source_idx ON core.edges (owner_id, source_id, role);
CREATE INDEX edges_owner_target_idx ON core.edges (owner_id, target_id, role);
CREATE TRIGGER edges_touch BEFORE UPDATE ON core.edges
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

-- 3.3 intents: hedef, kısıt, TTL ve durum. Durum makinesi VERİDİR; yalnızca meta-durumlar sabittir.
CREATE TABLE core.intents (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id         uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  role_edge_id     uuid,                                            -- hangi rol adına (kapsam)
  parent_intent_id uuid REFERENCES core.intents(id) ON DELETE SET NULL,
  kind             text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{1,39}$'),   -- dinamik: request_quote, sell_asset...
  state            text NOT NULL DEFAULT 'draft'
                   CHECK (state IN ('draft','active','awaiting_user','awaiting_external',
                                    'executing','closed','failed','expired','cancelled')),
  phase            text,                                            -- reçete/niyet tanımlı serbest aşama adı
  priority         smallint NOT NULL DEFAULT 5 CHECK (priority BETWEEN 1 AND 10),
  goal_summary     text NOT NULL CHECK (length(goal_summary) BETWEEN 1 AND 2000),
  constraints      jsonb NOT NULL DEFAULT '{}'::jsonb
                   CHECK (jsonb_typeof(constraints) = 'object' AND pg_column_size(constraints) < 65536),
  missing          jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(missing) = 'array'),
  result           jsonb,
  visibility       text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private','public')),
  recipe_id        uuid REFERENCES core.nodes(id) ON DELETE SET NULL,
  ttl_expires_at   timestamptz NOT NULL,
  closed_at        timestamptz,
  embedding        extensions.vector(1024),
  embedding_model  text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  -- Rol kenarı aynı sahibe ait olmak zorunda (başka kullanıcının rolüne bağlanamaz).
  FOREIGN KEY (role_edge_id, owner_id) REFERENCES core.edges (id, owner_id)
    ON DELETE SET NULL (role_edge_id)
);
CREATE INDEX intents_owner_state_idx ON core.intents (owner_id, state);
CREATE INDEX intents_ttl_idx    ON core.intents (ttl_expires_at)
  WHERE state NOT IN ('closed','failed','expired','cancelled');
CREATE INDEX intents_parent_idx ON core.intents (parent_intent_id) WHERE parent_intent_id IS NOT NULL;
CREATE TRIGGER intents_touch BEFORE UPDATE ON core.intents
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
CREATE TRIGGER intents_state_guard BEFORE UPDATE ON core.intents
  FOR EACH ROW EXECUTE FUNCTION core.guard_intent_state();

-- 3.4 memories: rol kapsamlı hafıza. role_edge_id ZORUNLUDUR (rol izolasyonu şemaya gömülü).
--   Etkileşim sinyalleri (beğeni, görüntüleme) buraya otomatik yazılmaz (Anayasa 13.8).
CREATE TABLE core.memories (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id         uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  role_edge_id     uuid NOT NULL,
  source_intent_id uuid REFERENCES core.intents(id) ON DELETE SET NULL,
  memory_type      text NOT NULL CHECK (memory_type IN ('preference','feedback','rule','fact','experience')),
  status           text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','active','archived')),
  content          text NOT NULL CHECK (length(content) BETWEEN 1 AND 2000),
  importance       numeric(3,2) NOT NULL DEFAULT 0.50 CHECK (importance BETWEEN 0 AND 1),
  evidence_n       integer NOT NULL DEFAULT 1 CHECK (evidence_n >= 1),
  embedding        extensions.vector(1024),
  embedding_model  text,
  last_recalled_at timestamptz,
  expires_at       timestamptz,                                      -- unutma politikası (Anayasa 6.5)
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (role_edge_id, owner_id) REFERENCES core.edges (id, owner_id) ON DELETE CASCADE
);
-- Kullanıcı başına hafıza küçüktür: önce (owner, rol) ile daralt, vektör sıralamayı satır içinde yap.
-- Global HNSW kasıtlı olarak YOKTUR (kullanıcılar arası sızıntı ve yavaş filtreli arama riski).
CREATE INDEX memories_scope_idx ON core.memories (owner_id, role_edge_id, status);
CREATE INDEX memories_expiry_idx ON core.memories (expires_at) WHERE expires_at IS NOT NULL;
CREATE TRIGGER memories_touch BEFORE UPDATE ON core.memories
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

-- -----------------------------------------------------------------------------
-- 4. OPERASYONEL: events / jobs / llm_calls / auth_tokens / identities
--    (defter 'ledger' ve planlar Dilim 2'de eklenir)
-- -----------------------------------------------------------------------------

-- 4.1 events: değiştirilemez olay günlüğü (WhatsApp, magic link, ajan araç çağrıları, moderasyon...)
CREATE TABLE core.events (
  id              uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id        uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id       uuid REFERENCES core.intents(id),
  actor_kind      text NOT NULL CHECK (actor_kind IN ('user','provider','agent','system')),
  actor_node_id   uuid,                                              -- denetim izi: bilerek FK yok
  channel         text NOT NULL CHECK (channel ~ '^[a-z][a-z0-9_]{1,39}$'),
  direction       text NOT NULL CHECK (direction IN ('inbound','outbound','internal')),
  kind            text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{1,59}$'),
  payload         jsonb NOT NULL DEFAULT '{}'::jsonb
                  CHECK (jsonb_typeof(payload) = 'object' AND pg_column_size(payload) < 65536),
  verified        boolean NOT NULL DEFAULT false,                    -- 'doğrulanmamış' etiketi (Anayasa 14.4)
  external_ref_id text,
  created_at      timestamptz NOT NULL DEFAULT now()
);
-- İdempotency: aynı dış mesaj iki kez işlenmez (sahip bazlı: kiracılar arası varlık sızıntısı yok).
CREATE UNIQUE INDEX events_idempotency_idx ON core.events (owner_id, channel, external_ref_id)
  WHERE external_ref_id IS NOT NULL;
CREATE INDEX events_intent_idx ON core.events (intent_id, created_at DESC);
CREATE INDEX events_owner_time_idx ON core.events (owner_id, created_at DESC);
CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON core.events
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
-- NOT: hacim büyüyünce aylık bölümlendirilecek (idempotency indeksi bölüm anahtarını içermeli).

-- 4.2 jobs: Redis'siz iş kuyruğu (SKIP LOCKED)
CREATE TABLE core.jobs (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id     uuid REFERENCES core.intents(id) ON DELETE CASCADE,
  job_type      text NOT NULL CHECK (job_type ~ '^[a-z][a-z0-9_]{1,59}$'),
  payload       jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload) = 'object'),
  status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done','failed','dead')),
  attempts      smallint NOT NULL DEFAULT 0,
  max_attempts  smallint NOT NULL DEFAULT 3,
  run_at        timestamptz NOT NULL DEFAULT now(),
  locked_at     timestamptz,
  locked_by     text,
  last_error    text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_poll_idx   ON core.jobs (run_at, id) WHERE status = 'pending';
CREATE INDEX jobs_reaper_idx ON core.jobs (locked_at)  WHERE status = 'running';
CREATE TRIGGER jobs_touch BEFORE UPDATE ON core.jobs
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

-- 4.3 llm_calls: her model çağrısı (maliyet, denetim, eğitim verisi uygunluğu) - değiştirilemez
CREATE TABLE core.llm_calls (
  id                uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id          uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id         uuid REFERENCES core.intents(id),
  purpose           text NOT NULL,                                   -- 'intent_parse','render_card','compare',...
  tier              smallint NOT NULL CHECK (tier BETWEEN 0 AND 3),  -- Anayasa 16.1 katman merdiveni
  provider          text,
  model             text,
  prompt_version    text,
  input_tokens      integer,
  output_tokens     integer,
  cost_usd          numeric(12,6),
  latency_ms        integer,
  status            text NOT NULL CHECK (status IN ('ok','error','invalid_output','blocked')),
  error             text,
  io                jsonb,                                           -- ham girdi/çıktı: VARSAYILAN NULL, yalnızca izin ve gereklilik halinde
  training_eligible boolean NOT NULL DEFAULT false,                  -- açık rıza + anonimleştirme sonrası true (Anayasa 16.3)
  retain_until      timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX llm_calls_owner_time_idx ON core.llm_calls (owner_id, created_at DESC);
CREATE INDEX llm_calls_cost_idx ON core.llm_calls (created_at, tier);
CREATE TRIGGER llm_calls_append_only BEFORE UPDATE OR DELETE ON core.llm_calls
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

-- 4.4 auth_tokens: oturum, magic link, OTP, API anahtarı. Ham token ASLA saklanmaz (SHA-256).
CREATE TABLE core.auth_tokens (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id     uuid REFERENCES core.intents(id) ON DELETE CASCADE,
  token_hash    bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  token_type    text NOT NULL CHECK (token_type IN ('session','magic_link','otp','api_key')),
  scopes        text[] NOT NULL DEFAULT '{}',
  meta          jsonb NOT NULL DEFAULT '{}'::jsonb,                  -- magic_link: {"card": {...}}
  attempts      smallint NOT NULL DEFAULT 0,
  max_attempts  smallint NOT NULL DEFAULT 5,
  expires_at    timestamptz NOT NULL,
  used_at       timestamptz,
  revoked_at    timestamptz,
  last_seen_at  timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  CHECK (expires_at > created_at),
  CHECK (token_type <> 'magic_link' OR intent_id IS NOT NULL)
);
CREATE INDEX auth_tokens_owner_idx   ON core.auth_tokens (owner_id, token_type);
CREATE INDEX auth_tokens_expiry_idx  ON core.auth_tokens (expires_at) WHERE revoked_at IS NULL;

-- 4.5 identities: telefon tekilleştirmesi. Ham numara saklanmaz;
--     arama için HMAC (anahtar uygulamada), gösterim için şifreli değer (şifreleme uygulamada).
CREATE TABLE core.identities (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  kind        text NOT NULL CHECK (kind IN ('phone')),
  value_hmac  bytea NOT NULL CHECK (octet_length(value_hmac) = 32),
  value_enc   bytea,
  verified_at timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (kind, value_hmac)
);
CREATE INDEX identities_owner_idx ON core.identities (owner_id);

-- -----------------------------------------------------------------------------
-- 5. Satır düzeyinde güvenlik (RLS). Varsayılan: REDDET.
-- -----------------------------------------------------------------------------
ALTER TABLE core.nodes       ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.nodes       FORCE ROW LEVEL SECURITY;
ALTER TABLE core.edges       ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.edges       FORCE ROW LEVEL SECURITY;
ALTER TABLE core.intents     ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.intents     FORCE ROW LEVEL SECURITY;
ALTER TABLE core.memories    ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.memories    FORCE ROW LEVEL SECURITY;
ALTER TABLE core.events      ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.events      FORCE ROW LEVEL SECURITY;
ALTER TABLE core.jobs        ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.jobs        FORCE ROW LEVEL SECURITY;
ALTER TABLE core.llm_calls   ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.llm_calls   FORCE ROW LEVEL SECURITY;
ALTER TABLE core.auth_tokens ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.auth_tokens FORCE ROW LEVEL SECURITY;
ALTER TABLE core.identities  ENABLE ROW LEVEL SECURITY;  ALTER TABLE core.identities  FORCE ROW LEVEL SECURITY;

-- nodes: herkese açık düğümler görünür; yazma yalnızca sahibe.
CREATE POLICY nodes_select ON core.nodes FOR SELECT TO n3_app, n3_worker
  USING (visibility = 'public' OR owner_id = (SELECT core.current_owner()));
CREATE POLICY nodes_insert ON core.nodes FOR INSERT TO n3_app, n3_worker
  WITH CHECK (owner_id = (SELECT core.current_owner()));
CREATE POLICY nodes_update ON core.nodes FOR UPDATE TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()))
  WITH CHECK (owner_id = (SELECT core.current_owner()));
CREATE POLICY nodes_delete ON core.nodes FOR DELETE TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));

-- Yalnızca sahibe ait tablolar.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['edges','intents','memories','jobs','llm_calls','auth_tokens','identities'] LOOP
    EXECUTE format('CREATE POLICY %I ON core.%I FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()))', t || '_select', t);
    EXECUTE format('CREATE POLICY %I ON core.%I FOR INSERT TO n3_app, n3_worker WITH CHECK (owner_id = (SELECT core.current_owner()))', t || '_insert', t);
    EXECUTE format('CREATE POLICY %I ON core.%I FOR UPDATE TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()))', t || '_update', t);
    EXECUTE format('CREATE POLICY %I ON core.%I FOR DELETE TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()))', t || '_delete', t);
  END LOOP;
END $$;

-- events: yalnızca okuma ve ekleme.
CREATE POLICY events_select ON core.events FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
CREATE POLICY events_insert ON core.events FOR INSERT TO n3_app, n3_worker
  WITH CHECK (owner_id = (SELECT core.current_owner()));

-- jobs: işçi, kuyruğu tüm sahipler için görür; işi yaparken kendi bağlamını ayrıca ayarlar.
CREATE POLICY jobs_worker_all ON core.jobs FOR ALL TO n3_worker USING (true) WITH CHECK (true);

-- -----------------------------------------------------------------------------
-- 6. Yetkiler (en az yetki)
-- -----------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE, DELETE ON core.nodes, core.edges, core.memories TO n3_app, n3_worker;
GRANT SELECT, INSERT, UPDATE         ON core.intents, core.jobs, core.auth_tokens TO n3_app, n3_worker;
GRANT SELECT, INSERT                 ON core.events, core.llm_calls TO n3_app, n3_worker;
GRANT SELECT                         ON core.identities TO n3_app, n3_worker;   -- yazma: Dilim 2 tanımlı fonksiyonlar
GRANT EXECUTE ON FUNCTION core.current_owner() TO n3_app, n3_worker;

-- -----------------------------------------------------------------------------
-- 7. SECURITY DEFINER fonksiyonlar (RLS'i bilerek ve dar kapsamla aşar)
-- -----------------------------------------------------------------------------

-- 7.1 Misafir oturumu: kişi düğümü + 'personal' rol kenarı + oturum token'ı.
--     Token'ı uygulama üretir (>= 128 bit), yalnızca SHA-256 özeti gelir.
CREATE FUNCTION core.start_guest(p_token_hash bytea, p_ttl interval DEFAULT interval '30 days')
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_id   uuid := uuidv7();
  v_role uuid;
BEGIN
  IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
    RAISE EXCEPTION 'gecersiz token ozeti';
  END IF;
  IF p_ttl > interval '90 days' OR p_ttl <= interval '0' THEN
    RAISE EXCEPTION 'gecersiz omur';
  END IF;

  SELECT id INTO v_role FROM core.nodes
   WHERE kind = 'role' AND name = 'personal' AND owner_id IS NULL;
  IF v_role IS NULL THEN
    RAISE EXCEPTION 'personal rol dugumu tohumlanmamis';
  END IF;

  INSERT INTO core.nodes (id, owner_id, kind, name, attributes, source)
  VALUES (v_id, v_id, 'person', 'Misafir', '{"guest": true}'::jsonb, 'system');

  INSERT INTO core.edges (owner_id, source_id, target_id, role)
  VALUES (v_id, v_id, v_role, 'holds_role');

  INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, scopes, expires_at)
  VALUES (v_id, p_token_hash, 'session', ARRAY['chat'], now() + p_ttl);

  RETURN v_id;
END $$;

-- 7.2 Oturum çözümleme: ham token -> sahip kimliği (uygulama sonra SET LOCAL app.owner_id yapar).
CREATE FUNCTION core.resolve_session(p_token text)
RETURNS TABLE (o_owner_id uuid, o_scopes text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE v_hash bytea := sha256(convert_to(p_token, 'UTF8'));
BEGIN
  RETURN QUERY
  WITH u AS (
    UPDATE core.auth_tokens t
       SET last_seen_at = now()
     WHERE t.token_hash = v_hash
       AND t.token_type = 'session'
       AND t.revoked_at IS NULL
       AND t.expires_at > now()
    RETURNING t.owner_id, t.scopes
  )
  SELECT u.owner_id, u.scopes FROM u;
END $$;

-- 7.3 Magic link önizleme (GET): token'ı TÜKETMEZ. Önizleme botları linki harcayamaz.
CREATE FUNCTION core.peek_link(p_token text)
RETURNS TABLE (o_intent_id uuid, o_card jsonb, o_expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT t.intent_id, t.meta -> 'card', t.expires_at
    FROM core.auth_tokens t
    JOIN core.intents i ON i.id = t.intent_id
   WHERE t.token_hash = sha256(convert_to(p_token, 'UTF8'))
     AND t.token_type = 'magic_link'
     AND t.revoked_at IS NULL
     AND t.used_at IS NULL
     AND t.expires_at > now()
     AND i.state NOT IN ('closed','failed','expired','cancelled')
$$;

-- 7.4 Teklif gönderimi (POST): token'ı tüketir, 'doğrulanmamış' olay yazar, sahibe bildirim işi ekler.
--     Hata mesajı tek tiptir: token'ın neden geçersiz olduğu sızmaz.
CREATE FUNCTION core.submit_quote(p_token text, p_payload jsonb, p_external_ref text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_hash  bytea := sha256(convert_to(p_token, 'UTF8'));
  t       core.auth_tokens%ROWTYPE;
  v_event uuid;
BEGIN
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 16384 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO t
    FROM core.auth_tokens
   WHERE token_hash = v_hash
     AND token_type = 'magic_link'
     AND revoked_at IS NULL
     AND used_at IS NULL
     AND expires_at > now()
     AND 'submit_quote' = ANY (scopes)
   FOR UPDATE;

  IF NOT FOUND OR NOT EXISTS (
       SELECT 1 FROM core.intents
        WHERE id = t.intent_id
          AND state NOT IN ('closed','failed','expired','cancelled')) THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
  END IF;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id)
  VALUES (t.owner_id, t.intent_id, 'provider', 'magic_link', 'inbound', 'quote_submitted',
          p_payload, false, COALESCE(p_external_ref, t.id::text))
  RETURNING id INTO v_event;

  UPDATE core.auth_tokens SET used_at = now() WHERE id = t.id;

  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (t.owner_id, t.intent_id, 'notify_owner', jsonb_build_object('event_id', v_event));

  RETURN v_event;
END $$;

-- 7.5 TTL süpürücü: süresi dolan niyetleri 'expired' yapar (işçi periyodik çağırır).
CREATE FUNCTION core.expire_due() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE n integer;
BEGIN
  UPDATE core.intents
     SET state = 'expired'
   WHERE ttl_expires_at <= now()
     AND state NOT IN ('closed','failed','expired','cancelled');
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $$;

-- 7.6 İş talep etme (SKIP LOCKED). Yalnızca işçi.
CREATE FUNCTION core.claim_jobs(p_worker text, p_limit integer DEFAULT 10)
RETURNS SETOF core.jobs
LANGUAGE sql
AS $$
  WITH c AS (
    SELECT id FROM core.jobs
     WHERE status = 'pending' AND run_at <= now()
     ORDER BY run_at, id
     LIMIT p_limit
     FOR UPDATE SKIP LOCKED
  )
  UPDATE core.jobs j
     SET status = 'running', locked_at = now(), locked_by = p_worker, attempts = j.attempts + 1
    FROM c
   WHERE j.id = c.id
  RETURNING j.*;
$$;

-- Fonksiyon yetkileri: önce herkesten al, sonra dar ver.
REVOKE ALL ON FUNCTION core.start_guest(bytea, interval)         FROM PUBLIC;
REVOKE ALL ON FUNCTION core.resolve_session(text)                FROM PUBLIC;
REVOKE ALL ON FUNCTION core.peek_link(text)                      FROM PUBLIC;
REVOKE ALL ON FUNCTION core.submit_quote(text, jsonb, text)      FROM PUBLIC;
REVOKE ALL ON FUNCTION core.expire_due()                         FROM PUBLIC;
REVOKE ALL ON FUNCTION core.claim_jobs(text, integer)            FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.start_guest(bytea, interval)      TO n3_app;
GRANT EXECUTE ON FUNCTION core.resolve_session(text)             TO n3_app;
GRANT EXECUTE ON FUNCTION core.peek_link(text)                   TO n3_app;
GRANT EXECUTE ON FUNCTION core.submit_quote(text, jsonb, text)   TO n3_app;
GRANT EXECUTE ON FUNCTION core.expire_due()                      TO n3_worker;
GRANT EXECUTE ON FUNCTION core.claim_jobs(text, integer)         TO n3_worker;

-- -----------------------------------------------------------------------------
-- 8. Tohum veri: platform rol düğümü
-- -----------------------------------------------------------------------------
INSERT INTO core.nodes (kind, name, visibility, source, attributes)
VALUES ('role', 'personal', 'public', 'system', '{"label": "Kisisel"}'::jsonb);

RESET ROLE;
