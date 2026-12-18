-- =============================================================================
-- N3 003: A2A pazaryeri temeli (TASLAK)
--
-- Öneri dokümanı: "N3'ü A2A pazaryerine dönüştürme önerisi". Bu dosya, 001 ve 002'nin
-- üstüne ekler; var olan hiçbir tabloyu yeniden kurmaz, veri silmez.
--
--   1. nodes   : konum (PostGIS), fiyat özeti, kaynak izi, doğrulama, sürüm bağı
--   2. nodes   : 'agent' (Agent Card) ve 'mandate' (yetki belgesi) doğrulaması
--   3. intents : A2A görev kimlikleri, karşı ajan, yetki belgesi, pazarlık turu
--   4. events  : A2A aktör türleri, şema sürümü, sahipler arası bağ kilidi
--   5. orders  : anlaşma kaydı, iki taraflı onay (ödeme yok: offline_direct)
--   6. credit_ledger : yalnız eklenen kredi defteri, bakiye görünümü
--   7. Fonksiyonlar: a2a_deliver, agent_search, create/confirm/set_order_status,
--      credit_spend/credit_release/credit_topup, a2a_task_state
--
-- Kararlar (18 Aralık 2026): son karar her zaman insanda (ajan kabul edemez, otomatik
-- kabul yok); dış ajanlar ayrı ve doğrulamalı bir yoldan gelir (bu dosyada yok);
-- görüşmenin tüm turları olay günlüğünde durur.
--
-- Gereksinim: 001 ve 002 yüklenmiş olmalı; sunucuda PostGIS paketi kurulu olmalı
--   (Debian/Ubuntu: postgresql-18-postgis-3).
-- Çalıştırma (süper kullanıcıyla, bir kez):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/003_a2a.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;

-- Eklenti süper kullanıcı ister; 001'deki gibi ayrı şemaya.
CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA extensions;

SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- -----------------------------------------------------------------------------
-- 0. Ortak yardımcılar
-- -----------------------------------------------------------------------------

-- Görünmez ve yön değiştiren Unicode karakterleri (istem enjeksiyonunda gizleme için
-- kullanılır). Dışarıdan gelen ve modele girecek metinlerde reddedilir.
CREATE FUNCTION core.has_hidden_chars(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT p ~ '[\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF]' $$;

-- intents.state -> A2A v1.0 TaskState
CREATE FUNCTION core.a2a_task_state(p_state text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
  SELECT CASE p_state
    WHEN 'draft'             THEN 'TASK_STATE_SUBMITTED'
    WHEN 'active'            THEN 'TASK_STATE_WORKING'
    WHEN 'executing'         THEN 'TASK_STATE_WORKING'
    WHEN 'awaiting_external' THEN 'TASK_STATE_WORKING'
    WHEN 'awaiting_user'     THEN 'TASK_STATE_INPUT_REQUIRED'
    WHEN 'closed'            THEN 'TASK_STATE_COMPLETED'
    WHEN 'failed'            THEN 'TASK_STATE_FAILED'
    WHEN 'expired'           THEN 'TASK_STATE_FAILED'
    WHEN 'cancelled'         THEN 'TASK_STATE_CANCELED'
    ELSE 'TASK_STATE_UNSPECIFIED'
  END
$$;

-- -----------------------------------------------------------------------------
-- 1. nodes: konum, fiyat özeti, kaynak izi, doğrulama, sürüm bağı
-- -----------------------------------------------------------------------------
ALTER TABLE core.nodes
  ADD COLUMN geom              extensions.geography(Point, 4326),
  ADD COLUMN city              text CHECK (city IS NULL OR length(city) BETWEEN 1 AND 80),
  ADD COLUMN district          text CHECK (district IS NULL OR length(district) BETWEEN 1 AND 80),
  ADD COLUMN price_min_try     bigint CHECK (price_min_try IS NULL OR price_min_try >= 0),
  ADD COLUMN price_max_try     bigint CHECK (price_max_try IS NULL OR price_max_try >= 0),
  ADD COLUMN price_unit        text CHECK (price_unit IS NULL OR price_unit ~ '^[a-z][a-z0-9_]{1,19}$'),
  -- Dış kaynak kimliği (Overture, iş ortağı XML vb.); kaynak türü var olan `source` sütunudur.
  ADD COLUMN source_ref        text CHECK (source_ref IS NULL OR length(source_ref) BETWEEN 1 AND 200),
  ADD COLUMN source_confidence real CHECK (source_confidence IS NULL OR source_confidence BETWEEN 0 AND 1),
  -- Yalnız platform (n3_admin) işaretler; uygulama değiştiremez (aşağıdaki tetikleyici).
  ADD COLUMN is_verified       boolean NOT NULL DEFAULT false,
  ADD COLUMN valid_until       timestamptz,
  -- Sürüm zinciri (yetki belgesi gibi değişmez düğümler): yalnız aynı sahibin düğümüne bağlanır.
  ADD COLUMN supersedes_id     uuid,
  ADD CONSTRAINT nodes_price_range_chk
    CHECK (price_min_try IS NULL OR price_max_try IS NULL OR price_max_try >= price_min_try),
  ADD CONSTRAINT nodes_supersedes_fk FOREIGN KEY (supersedes_id, owner_id)
    REFERENCES core.nodes (id, owner_id) ON DELETE SET NULL (supersedes_id),
  ADD CONSTRAINT nodes_supersedes_self_chk CHECK (supersedes_id IS NULL OR supersedes_id <> id);

CREATE UNIQUE INDEX nodes_source_ref_idx ON core.nodes (source, source_ref)
  WHERE source_ref IS NOT NULL;
CREATE INDEX nodes_public_geo_idx ON core.nodes USING gist (geom)
  WHERE visibility = 'public' AND status = 'active' AND geom IS NOT NULL;
CREATE INDEX nodes_public_place_idx ON core.nodes (city, district, kind)
  WHERE visibility = 'public' AND status = 'active';

-- Düğüm kuralları: doğrulama işareti, ajan kartı, yetki belgesi.
CREATE FUNCTION core.guard_node() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_card jsonb;
  v_keys text[];
BEGIN
  -- Doğrulama işaretini yalnız platform koyar/kaldırır.
  IF current_user <> 'n3_admin' AND (
       (TG_OP = 'INSERT' AND NEW.is_verified)
    OR (TG_OP = 'UPDATE' AND NEW.is_verified IS DISTINCT FROM OLD.is_verified)) THEN
    RAISE EXCEPTION 'is_verified yalniz platform tarafindan degistirilir'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.kind = 'agent' THEN
    -- Agent Card: attributes.card. A2A alanlarının küçük bir alt kümesi zorunlu.
    v_card := NEW.attributes -> 'card';
    IF NEW.owner_id IS NULL
       OR jsonb_typeof(v_card) IS DISTINCT FROM 'object'
       OR length(coalesce(v_card ->> 'name', '')) NOT BETWEEN 1 AND 100
       OR length(coalesce(v_card ->> 'description', '')) > 1000
       OR jsonb_typeof(v_card -> 'skills') IS DISTINCT FROM 'array'
       OR jsonb_array_length(v_card -> 'skills') NOT BETWEEN 1 AND 20
       OR pg_column_size(v_card) > 16384 THEN
      RAISE EXCEPTION 'gecersiz ajan karti' USING ERRCODE = '22023';
    END IF;
    IF core.has_hidden_chars(NEW.name) OR core.has_hidden_chars(v_card::text) THEN
      RAISE EXCEPTION 'ajan kartinda gorunmez karakter var' USING ERRCODE = '22023';
    END IF;
    IF coalesce(NEW.attributes ->> 'mode', 'native') NOT IN ('native', 'proxy') THEN
      RAISE EXCEPTION 'gecersiz ajan modu' USING ERRCODE = '22023';
    END IF;
  END IF;

  IF NEW.kind = 'mandate' THEN
    -- Yetki belgesi: özeldir, değişmez; yenisi `supersedes_id` ile eskisinin yerini alır.
    IF NEW.owner_id IS NULL OR NEW.visibility <> 'private' THEN
      RAISE EXCEPTION 'yetki belgesi ozel olmali' USING ERRCODE = '22023';
    END IF;
    IF NEW.attributes ? 'auto_accept' THEN
      RAISE EXCEPTION 'otomatik kabul yok: son karar her zaman insanda' USING ERRCODE = '22023';
    END IF;
    SELECT array_agg(k) INTO v_keys FROM jsonb_object_keys(NEW.attributes) k;
    IF NOT coalesce(v_keys, '{}') <@ ARRAY['price_min_try','price_max_try','max_rounds',
                                         'valid_until','share_fields','region','note'] THEN
      RAISE EXCEPTION 'yetki belgesinde bilinmeyen alan' USING ERRCODE = '22023';
    END IF;
    IF (NEW.attributes ? 'max_rounds' AND (jsonb_typeof(NEW.attributes -> 'max_rounds') <> 'number'
          OR (NEW.attributes ->> 'max_rounds')::numeric NOT BETWEEN 1 AND 10))
       OR (NEW.attributes ? 'share_fields' AND jsonb_typeof(NEW.attributes -> 'share_fields') <> 'array')
       OR (NEW.attributes ? 'price_min_try' AND jsonb_typeof(NEW.attributes -> 'price_min_try') <> 'number')
       OR (NEW.attributes ? 'price_max_try' AND jsonb_typeof(NEW.attributes -> 'price_max_try') <> 'number') THEN
      RAISE EXCEPTION 'gecersiz yetki belgesi' USING ERRCODE = '22023';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.attributes, NEW.name, NEW.visibility, NEW.supersedes_id, NEW.kind)
         IS DISTINCT FROM (OLD.attributes, OLD.name, OLD.visibility, OLD.supersedes_id, OLD.kind) THEN
      RAISE EXCEPTION 'yetki belgesi degistirilemez; yeni surum olusturun' USING ERRCODE = '22023';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER nodes_guard BEFORE INSERT OR UPDATE ON core.nodes
  FOR EACH ROW EXECUTE FUNCTION core.guard_node();

-- -----------------------------------------------------------------------------
-- 2. intents: A2A görev alanları ve pazarlık turu
-- -----------------------------------------------------------------------------
ALTER TABLE core.intents
  ADD COLUMN a2a_task_id          text CHECK (a2a_task_id IS NULL OR length(a2a_task_id) BETWEEN 1 AND 200),
  ADD COLUMN a2a_context_id       text CHECK (a2a_context_id IS NULL OR length(a2a_context_id) BETWEEN 1 AND 200),
  -- Karşı tarafın (başka sahibin) herkese açık ajan/sağlayıcı düğümü.
  ADD COLUMN counterparty_node_id uuid REFERENCES core.nodes(id) ON DELETE SET NULL,
  ADD COLUMN mandate_id           uuid,
  ADD COLUMN negotiation_round    smallint NOT NULL DEFAULT 0,
  ADD COLUMN max_rounds           smallint NOT NULL DEFAULT 3 CHECK (max_rounds BETWEEN 1 AND 10),
  ADD CONSTRAINT intents_round_chk CHECK (negotiation_round BETWEEN 0 AND max_rounds),
  ADD CONSTRAINT intents_id_owner_key UNIQUE (id, owner_id),
  -- Yetki belgesi yalnız aynı sahibin düğümü olabilir.
  ADD CONSTRAINT intents_mandate_fk FOREIGN KEY (mandate_id, owner_id)
    REFERENCES core.nodes (id, owner_id) ON DELETE SET NULL (mandate_id);

CREATE UNIQUE INDEX intents_a2a_task_idx ON core.intents (owner_id, a2a_task_id)
  WHERE a2a_task_id IS NOT NULL;
CREATE INDEX intents_a2a_context_idx ON core.intents (owner_id, a2a_context_id)
  WHERE a2a_context_id IS NOT NULL;

-- -----------------------------------------------------------------------------
-- 3. events: A2A aktörleri, şema sürümü, sahipler arası bağ kilidi
-- -----------------------------------------------------------------------------
ALTER TABLE core.events DROP CONSTRAINT events_actor_kind_check;
ALTER TABLE core.events
  ADD CONSTRAINT events_actor_kind_check
    CHECK (actor_kind IN ('user','provider','agent','remote_agent','proxy_agent','system')),
  ADD COLUMN schema_version text CHECK (schema_version IS NULL OR schema_version ~ '^[a-z0-9][a-z0-9_./-]{1,39}$'),
  ADD CONSTRAINT events_id_owner_key UNIQUE (id, owner_id),
  -- Bir olay yalnız kendi sahibinin niyetine bağlanabilir.
  ADD CONSTRAINT events_intent_owner_fk FOREIGN KEY (intent_id, owner_id)
    REFERENCES core.intents (id, owner_id);

-- -----------------------------------------------------------------------------
-- 4. orders: anlaşma kaydı (ödeme yok; Faz 4'e kadar yalnız offline_direct)
--    owner_id = alıcı. Satıcı platform dışındaysa (magic link esnafı) seller_owner_id NULL.
-- -----------------------------------------------------------------------------
CREATE TABLE core.orders (
  id                  uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id            uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  seller_owner_id     uuid REFERENCES core.nodes(id) ON DELETE SET NULL,
  intent_id           uuid NOT NULL,
  accepted_event_id   uuid NOT NULL UNIQUE,
  amount_try          bigint NOT NULL CHECK (amount_try >= 0),
  settlement_mode     text NOT NULL DEFAULT 'offline_direct'
                      CHECK (settlement_mode IN ('offline_direct','psp_marketplace')),
  status              text NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending','confirmed','completed','disputed','cancelled')),
  buyer_confirmed_at  timestamptz NOT NULL DEFAULT now(),
  seller_confirmed_at timestamptz,
  meta                jsonb NOT NULL DEFAULT '{}'::jsonb
                      CHECK (jsonb_typeof(meta) = 'object' AND pg_column_size(meta) < 16384),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CHECK (seller_owner_id IS NULL OR seller_owner_id <> owner_id),
  FOREIGN KEY (intent_id, owner_id) REFERENCES core.intents (id, owner_id) ON DELETE CASCADE,
  FOREIGN KEY (accepted_event_id, owner_id) REFERENCES core.events (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX orders_buyer_idx  ON core.orders (owner_id, status);
CREATE INDEX orders_seller_idx ON core.orders (seller_owner_id, status) WHERE seller_owner_id IS NOT NULL;
CREATE TRIGGER orders_touch BEFORE UPDATE ON core.orders
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

ALTER TABLE core.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.orders FORCE ROW LEVEL SECURITY;
-- İki taraf da görür; yazma yalnız aşağıdaki fonksiyonlarla.
CREATE POLICY orders_select ON core.orders FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR seller_owner_id = (SELECT core.current_owner()));

-- -----------------------------------------------------------------------------
-- 5. credit_ledger: yalnız eklenen kredi defteri. Bakiye defterden türetilir.
--    Gelir kalemleri (item): quote_request, match_fee, seller_agent_subscription, ...
-- -----------------------------------------------------------------------------
CREATE TABLE core.credit_ledger (
  id              uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id        uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  entry_kind      text NOT NULL
                  CHECK (entry_kind IN ('topup','spend','hold','release','refund','expire','adjust')),
  amount          integer NOT NULL CHECK (amount <> 0),
  item            text CHECK (item IS NULL OR item ~ '^[a-z][a-z0-9_]{1,39}$'),
  intent_id       uuid,
  order_id        uuid,                                   -- denetim izi: bilerek FK yok
  ref_entry_id    uuid,                                   -- release/refund -> ilgili hold/spend
  idempotency_key text NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 1 AND 300),
  psp_ref         text,
  meta            jsonb NOT NULL DEFAULT '{}'::jsonb
                  CHECK (jsonb_typeof(meta) = 'object' AND pg_column_size(meta) < 8192),
  created_at      timestamptz NOT NULL DEFAULT now(),
  -- Yön: yükleme/çözülme/iade artı, harcama/blokaj/süre dolumu eksi, düzeltme iki yönlü.
  CHECK (CASE entry_kind
           WHEN 'topup'   THEN amount > 0
           WHEN 'release' THEN amount > 0
           WHEN 'refund'  THEN amount > 0
           WHEN 'spend'   THEN amount < 0
           WHEN 'hold'    THEN amount < 0
           WHEN 'expire'  THEN amount < 0
           ELSE true END),
  CHECK (entry_kind <> 'topup' OR psp_ref IS NOT NULL),
  FOREIGN KEY (intent_id, owner_id) REFERENCES core.intents (id, owner_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX credit_ledger_psp_idx ON core.credit_ledger (psp_ref) WHERE entry_kind = 'topup';
CREATE INDEX credit_ledger_owner_idx ON core.credit_ledger (owner_id, created_at DESC);
CREATE TRIGGER credit_ledger_append_only BEFORE UPDATE OR DELETE ON core.credit_ledger
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

ALTER TABLE core.credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.credit_ledger FORCE ROW LEVEL SECURITY;
CREATE POLICY credit_ledger_select ON core.credit_ledger FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));

CREATE VIEW core.credit_balances WITH (security_invoker = true) AS
  SELECT owner_id, sum(amount)::bigint AS balance, max(created_at) AS last_entry_at
    FROM core.credit_ledger
   GROUP BY owner_id;

-- -----------------------------------------------------------------------------
-- 6. SECURITY DEFINER fonksiyonlar
-- -----------------------------------------------------------------------------

-- 6.1 Ajanlar arası mesaj teslimi (N3 içi). RLS'i delmeden tek yazma kapısı.
--   Çağıran, oturum sahibidir (app.owner_id); gönderen ajan ona ait olmalıdır.
--   Ajan teklifi KABUL EDEMEZ: kabul yalnız insanın create_order çağrısıdır.
--   Dönüş: alıcı tarafındaki olayın id'si (aynı mesaj tekrar gelirse aynı id).
CREATE FUNCTION core.a2a_deliver(
  p_from_agent     uuid,
  p_to_agent       uuid,
  p_kind           text,
  p_payload        jsonb,
  p_message_id     text,
  p_target_intent  uuid DEFAULT NULL,
  p_sender_intent  uuid DEFAULT NULL
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me      uuid := core.current_owner();
  v_from    core.nodes%ROWTYPE;
  v_to      core.nodes%ROWTYPE;
  v_si      core.intents%ROWTYPE;
  v_ref     text;
  v_in      uuid;
  v_job     text;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_kind NOT IN ('quote_request','offer','counter_offer','reject','withdraw','info') THEN
    RAISE EXCEPTION 'gecersiz mesaj turu' USING ERRCODE = '22023';
  END IF;
  IF p_message_id IS NULL OR length(p_message_id) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'mesaj kimligi gerekli' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 16384
     OR core.has_hidden_chars(p_payload::text)
     OR length(coalesce(p_payload ->> 'note', '')) > 1000 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;
  IF p_kind IN ('offer','counter_offer')
     AND (jsonb_typeof(p_payload -> 'price_try') IS DISTINCT FROM 'number'
          OR (p_payload ->> 'price_try')::numeric < 0) THEN
    RAISE EXCEPTION 'teklifte price_try gerekli' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO v_from FROM core.nodes
   WHERE id = p_from_agent AND kind = 'agent' AND status = 'active' AND owner_id = v_me;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'gonderen ajan bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT * INTO v_to FROM core.nodes
   WHERE id = p_to_agent AND kind = 'agent' AND status = 'active' AND visibility = 'public'
     AND owner_id IS NOT NULL AND (valid_until IS NULL OR valid_until > now());
  IF NOT FOUND OR v_to.owner_id = v_me THEN
    RAISE EXCEPTION 'alici ajan bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  -- Alıcı, göndereni ya da sahibini engellediyse sessizce değil açıkça reddedilir.
  IF EXISTS (SELECT 1 FROM core.edges
              WHERE owner_id = v_to.owner_id AND role = 'blocks' AND status = 'active'
                AND target_id IN (p_from_agent, v_me)) THEN
    RAISE EXCEPTION 'alici bu gondericiyi engelledi' USING ERRCODE = '42501';
  END IF;

  -- Hız sınırı: saatte en çok 120 giden mesaj, aynı alıcıya en çok 20.
  IF (SELECT count(*) FROM core.events
       WHERE owner_id = v_me AND channel = 'a2a' AND direction = 'outbound'
         AND created_at > now() - interval '1 hour') >= 120
     OR (SELECT count(*) FROM core.events
          WHERE owner_id = v_me AND channel = 'a2a' AND direction = 'outbound'
            AND created_at > now() - interval '1 hour'
            AND payload ->> 'to_agent' = p_to_agent::text) >= 20 THEN
    RAISE EXCEPTION 'hiz siniri asildi' USING ERRCODE = '53400';
  END IF;

  IF p_target_intent IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM core.intents
        WHERE id = p_target_intent AND owner_id = v_to.owner_id
          AND state NOT IN ('closed','failed','expired','cancelled')) THEN
    RAISE EXCEPTION 'hedef gorev bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  IF p_sender_intent IS NOT NULL THEN
    SELECT * INTO v_si FROM core.intents
     WHERE id = p_sender_intent AND owner_id = v_me
       AND state NOT IN ('closed','failed','expired','cancelled')
     FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'gonderen gorevi bulunamadi' USING ERRCODE = 'P0002';
    END IF;
  ELSIF p_kind = 'counter_offer' THEN
    RAISE EXCEPTION 'karsi teklif bir goreve bagli olmali' USING ERRCODE = '22023';
  END IF;

  v_ref := 'a2a:' || p_from_agent::text || ':' || p_message_id;

  -- Alıcı tarafı (idempotent).
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind,
                           payload, verified, external_ref_id, schema_version)
  VALUES (v_to.owner_id, p_target_intent, 'agent', p_from_agent, 'a2a', 'inbound', p_kind,
          p_payload || jsonb_build_object('from_agent', p_from_agent, 'to_agent', p_to_agent),
          false, v_ref, 'n3-negotiation/v1')
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_in;

  IF v_in IS NULL THEN
    SELECT id INTO v_in FROM core.events
     WHERE owner_id = v_to.owner_id AND channel = 'a2a' AND external_ref_id = v_ref;
    RETURN v_in;                                          -- tekrar: hiçbir şey değişmez
  END IF;

  -- Tur sınırı yalnız ilk teslimde sayılır.
  IF p_kind = 'counter_offer' THEN
    IF v_si.negotiation_round >= v_si.max_rounds THEN
      RAISE EXCEPTION 'pazarlik tur siniri doldu' USING ERRCODE = '22023';
    END IF;
    UPDATE core.intents SET negotiation_round = negotiation_round + 1 WHERE id = v_si.id;
  END IF;
  IF p_sender_intent IS NOT NULL AND v_si.counterparty_node_id IS NULL THEN
    UPDATE core.intents SET counterparty_node_id = p_to_agent WHERE id = v_si.id;
  END IF;

  -- Gönderen tarafı: görüşmenin tüm turları kullanıcının kendi günlüğünde de durur.
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind,
                           payload, verified, external_ref_id, schema_version)
  VALUES (v_me, p_sender_intent, 'agent', p_from_agent, 'a2a', 'outbound', p_kind,
          p_payload || jsonb_build_object('from_agent', p_from_agent, 'to_agent', p_to_agent),
          true, v_ref, 'n3-negotiation/v1');

  -- Vekil ajan (sahibi ajan kullanmıyor): işçi mesajı magic link / WhatsApp'a çevirir.
  v_job := CASE WHEN v_to.attributes ->> 'mode' = 'proxy' THEN 'a2a_proxy_relay' ELSE 'a2a_inbound' END;
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (v_to.owner_id, p_target_intent, v_job,
          jsonb_build_object('event_id', v_in, 'to_agent', p_to_agent));

  RETURN v_in;
END $$;

-- 6.2 Ajan / ilan / sağlayıcı araması (yalnız herkese açık düğümler).
--   İki aşama: HNSW ile 200 aday, sonra konum, metin ve doğrulama ile yeniden sıralama.
--   SECURITY INVOKER: RLS'in herkese açık okuma kuralıyla çalışır.
CREATE FUNCTION core.agent_search(
  p_embedding  extensions.vector(1024),
  p_text       text DEFAULT NULL,
  p_lon        double precision DEFAULT NULL,
  p_lat        double precision DEFAULT NULL,
  p_radius_m   double precision DEFAULT 25000,
  p_kinds      text[] DEFAULT ARRAY['agent','listing','provider'],
  p_limit      integer DEFAULT 15
) RETURNS TABLE (
  node_id       uuid,
  kind          text,
  name          text,
  city          text,
  district      text,
  price_min_try bigint,
  price_max_try bigint,
  is_verified   boolean,
  distance_km   double precision,
  score         double precision,
  card          jsonb
)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog
AS $$
  WITH cand AS (
    SELECT n.id, (n.embedding <=> p_embedding) AS dist
      FROM core.nodes n
     WHERE n.visibility = 'public' AND n.embedding IS NOT NULL
     ORDER BY n.embedding <=> p_embedding
     LIMIT 200
  ), here AS (
    SELECT CASE WHEN p_lon IS NULL OR p_lat IS NULL THEN NULL
                ELSE ST_SetSRID(ST_MakePoint(p_lon, p_lat), 4326)::geography END AS g
  )
  SELECT n.id, n.kind, n.name, n.city, n.district, n.price_min_try, n.price_max_try, n.is_verified,
         CASE WHEN here.g IS NULL OR n.geom IS NULL THEN NULL
              ELSE ST_Distance(n.geom, here.g) / 1000.0 END,
         0.75 * (1 - c.dist)
           + 0.15 * coalesce(similarity(n.name, p_text), 0)
           + CASE WHEN n.is_verified THEN 0.10 ELSE 0 END,
         CASE WHEN n.kind = 'agent' THEN n.attributes -> 'card' END
    FROM cand c
    JOIN core.nodes n ON n.id = c.id
   CROSS JOIN here
   WHERE n.status = 'active'
     AND n.kind = ANY (p_kinds)
     AND (n.valid_until IS NULL OR n.valid_until > now())
     AND (here.g IS NULL OR (n.geom IS NOT NULL AND ST_DWithin(n.geom, here.g, p_radius_m)))
   ORDER BY 10 DESC
   LIMIT least(greatest(p_limit, 1), 50)
$$;

-- 6.3 Anlaşma: alıcının (insanın) kabulü. Ajan bunu çağıramaz; uygulama yalnız
--     kullanıcının kartta "kabul ediyorum" seçiminden sonra çağırır (L3).
CREATE FUNCTION core.create_order(
  p_intent          uuid,
  p_accepted_event  uuid,
  p_amount_try      bigint,
  p_settlement      text DEFAULT 'offline_direct'
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  e        core.events%ROWTYPE;
  v_seller uuid;
  v_order  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_settlement <> 'offline_direct' THEN
    RAISE EXCEPTION 'odeme henuz kapali (Faz 4)' USING ERRCODE = '0A000';
  END IF;
  IF p_amount_try IS NULL OR p_amount_try < 0 THEN
    RAISE EXCEPTION 'gecersiz tutar' USING ERRCODE = '22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.intents
                  WHERE id = p_intent AND owner_id = v_me
                    AND state NOT IN ('closed','failed','expired','cancelled')) THEN
    RAISE EXCEPTION 'gorev bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT * INTO e FROM core.events
   WHERE id = p_accepted_event AND owner_id = v_me AND intent_id = p_intent
     AND direction = 'inbound' AND kind IN ('quote_submitted','offer','counter_offer');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kabul edilecek teklif bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  -- Satıcı N3 kullanıcısıysa (ajan mesajı) sahibini bul; magic link esnafında NULL kalır.
  IF e.channel = 'a2a' AND e.actor_node_id IS NOT NULL THEN
    SELECT owner_id INTO v_seller FROM core.nodes WHERE id = e.actor_node_id;
  END IF;

  INSERT INTO core.orders (owner_id, seller_owner_id, intent_id, accepted_event_id, amount_try, settlement_mode)
  VALUES (v_me, v_seller, p_intent, p_accepted_event, p_amount_try, p_settlement)
  RETURNING id INTO v_order;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, p_intent, 'user', v_me, 'platform', 'internal', 'order_created',
          jsonb_build_object('order_id', v_order, 'accepted_event_id', p_accepted_event,
                             'amount_try', p_amount_try));

  IF v_seller IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (v_seller, 'user', v_me, 'platform', 'inbound', 'order_received',
            jsonb_build_object('order_id', v_order, 'amount_try', p_amount_try));
    INSERT INTO core.jobs (owner_id, job_type, payload)
    VALUES (v_seller, 'notify_owner', jsonb_build_object('order_id', v_order));
  END IF;
  RETURN v_order;
END $$;

-- 6.4 Satıcının onayı: iki taraf da onaylayınca eşleşme doğrulanmış olur ('confirmed').
CREATE FUNCTION core.confirm_order(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me uuid := core.current_owner();
  o    core.orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.orders
   WHERE id = p_order AND seller_owner_id = v_me AND v_me IS NOT NULL
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status <> 'pending' THEN
    RAISE EXCEPTION 'siparis bu durumda onaylanamaz: %', o.status USING ERRCODE = '22023';
  END IF;
  UPDATE core.orders SET seller_confirmed_at = now(), status = 'confirmed' WHERE id = o.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (o.owner_id, o.intent_id, 'user', v_me, 'platform', 'inbound', 'order_confirmed',
          jsonb_build_object('order_id', o.id));
  RETURN 'confirmed';
END $$;

-- 6.5 Durum değişikliği. İzinli geçişler:
--   pending   -> cancelled  (iki taraf)
--   confirmed -> completed  (alıcı)
--   confirmed/completed -> disputed (iki taraf)
CREATE FUNCTION core.set_order_status(p_order uuid, p_status text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  o       core.orders%ROWTYPE;
  v_buyer boolean;
BEGIN
  SELECT * INTO o FROM core.orders
   WHERE id = p_order AND v_me IS NOT NULL AND v_me IN (owner_id, seller_owner_id)
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_buyer := (o.owner_id = v_me);
  IF NOT ((o.status = 'pending' AND p_status = 'cancelled')
       OR (o.status = 'confirmed' AND p_status = 'completed' AND v_buyer)
       OR (o.status IN ('confirmed','completed') AND p_status = 'disputed')) THEN
    RAISE EXCEPTION 'izinsiz durum gecisi: % -> %', o.status, p_status USING ERRCODE = '22023';
  END IF;
  UPDATE core.orders SET status = p_status WHERE id = o.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (o.owner_id, o.intent_id, 'user', v_me, 'platform', 'internal', 'order_' || p_status,
          jsonb_build_object('order_id', o.id, 'by', CASE WHEN v_buyer THEN 'buyer' ELSE 'seller' END));
  IF o.seller_owner_id IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (o.seller_owner_id, 'user', v_me, 'platform', 'inbound', 'order_' || p_status,
            jsonb_build_object('order_id', o.id, 'by', CASE WHEN v_buyer THEN 'buyer' ELSE 'seller' END));
  END IF;
  RETURN p_status;
END $$;

-- 6.6 Kredi harcama / blokaj: yalnız oturum sahibi, yalnız kendi bakiyesinden.
--     Uygulama bunu kullanıcının onayından sonra çağırır; model çağıramaz.
CREATE FUNCTION core.credit_spend(
  p_amount   integer,
  p_item     text,
  p_key      text,
  p_intent   uuid DEFAULT NULL,
  p_hold     boolean DEFAULT false
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_key text;
  v_id  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_amount IS NULL OR p_amount <= 0 OR p_key IS NULL OR length(p_key) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'gecersiz harcama' USING ERRCODE = '22023';
  END IF;
  v_key := v_me::text || ':' || p_key;                   -- anahtarlar sahip bazlı (sızıntı yok)

  PERFORM pg_advisory_xact_lock(hashtextextended(v_me::text, 0));
  SELECT id INTO v_id FROM core.credit_ledger WHERE idempotency_key = v_key;
  IF FOUND THEN
    RETURN v_id;
  END IF;
  IF coalesce((SELECT sum(amount) FROM core.credit_ledger WHERE owner_id = v_me), 0) < p_amount THEN
    RAISE EXCEPTION 'yetersiz kredi' USING ERRCODE = '22023';
  END IF;

  INSERT INTO core.credit_ledger (owner_id, entry_kind, amount, item, intent_id, idempotency_key)
  VALUES (v_me, CASE WHEN p_hold THEN 'hold' ELSE 'spend' END, -p_amount, p_item, p_intent, v_key)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- 6.7 Blokajı çöz (eşleşme doğrulanmadıysa). Aynı blokaj iki kez çözülemez.
CREATE FUNCTION core.credit_release(p_hold uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me uuid := core.current_owner();
  h    core.credit_ledger%ROWTYPE;
  v_id uuid;
BEGIN
  SELECT * INTO h FROM core.credit_ledger
   WHERE id = p_hold AND owner_id = v_me AND v_me IS NOT NULL AND entry_kind = 'hold';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'blokaj bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.credit_ledger (owner_id, entry_kind, amount, item, intent_id, ref_entry_id, idempotency_key)
  VALUES (v_me, 'release', -h.amount, h.item, h.intent_id, h.id, 'release:' || h.id::text)
  ON CONFLICT (idempotency_key) DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    SELECT id INTO v_id FROM core.credit_ledger WHERE idempotency_key = 'release:' || h.id::text;
  END IF;
  RETURN v_id;
END $$;

-- 6.8 Kredi yükleme: yalnız işçi, PSP bildirimi doğrulandıktan sonra.
--     Aynı ödeme (psp_ref) iki kez kredi üretmez.
CREATE FUNCTION core.credit_topup(p_owner uuid, p_amount integer, p_psp_ref text)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE v_id uuid;
BEGIN
  IF p_amount IS NULL OR p_amount <= 0 OR p_psp_ref IS NULL OR length(p_psp_ref) NOT BETWEEN 1 AND 200 THEN
    RAISE EXCEPTION 'gecersiz yukleme' USING ERRCODE = '22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_owner AND kind = 'person') THEN
    RAISE EXCEPTION 'kullanici bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.credit_ledger (owner_id, entry_kind, amount, psp_ref, idempotency_key)
  VALUES (p_owner, 'topup', p_amount, p_psp_ref, 'topup:' || p_psp_ref)
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    SELECT id INTO v_id FROM core.credit_ledger WHERE idempotency_key = 'topup:' || p_psp_ref;
    IF (SELECT owner_id FROM core.credit_ledger WHERE id = v_id) <> p_owner THEN
      RAISE EXCEPTION 'odeme referansi baska kullaniciya ait' USING ERRCODE = '23505';
    END IF;
  END IF;
  RETURN v_id;
END $$;

-- -----------------------------------------------------------------------------
-- 7. Yetkiler (en az yetki). Fonksiyonlar önce herkesten alınır, sonra dar verilir.
-- -----------------------------------------------------------------------------
GRANT SELECT ON core.orders, core.credit_ledger, core.credit_balances TO n3_app, n3_worker;

REVOKE ALL ON FUNCTION core.has_hidden_chars(text)                                   FROM PUBLIC;
REVOKE ALL ON FUNCTION core.a2a_task_state(text)                                     FROM PUBLIC;
REVOKE ALL ON FUNCTION core.guard_node()                                             FROM PUBLIC;
REVOKE ALL ON FUNCTION core.a2a_deliver(uuid, uuid, text, jsonb, text, uuid, uuid)   FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_search(extensions.vector, text, double precision, double precision,
                                         double precision, text[], integer)          FROM PUBLIC;
REVOKE ALL ON FUNCTION core.create_order(uuid, uuid, bigint, text)                   FROM PUBLIC;
REVOKE ALL ON FUNCTION core.confirm_order(uuid)                                      FROM PUBLIC;
REVOKE ALL ON FUNCTION core.set_order_status(uuid, text)                             FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_spend(integer, text, text, uuid, boolean)         FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_release(uuid)                                     FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_topup(uuid, integer, text)                        FROM PUBLIC;

GRANT EXECUTE ON FUNCTION core.has_hidden_chars(text)                                TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.a2a_task_state(text)                                  TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.a2a_deliver(uuid, uuid, text, jsonb, text, uuid, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_search(extensions.vector, text, double precision, double precision,
                                            double precision, text[], integer)       TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.create_order(uuid, uuid, bigint, text)                TO n3_app;
GRANT EXECUTE ON FUNCTION core.confirm_order(uuid)                                   TO n3_app;
GRANT EXECUTE ON FUNCTION core.set_order_status(uuid, text)                          TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_spend(integer, text, text, uuid, boolean)      TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_release(uuid)                                  TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_topup(uuid, integer, text)                     TO n3_worker;

RESET ROLE;
COMMIT;
