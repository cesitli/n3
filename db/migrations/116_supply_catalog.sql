-- =============================================================================
-- 116 — Tedarikçi kataloğu: satıcı bayisi olduğu tedarikçinin ürün bağlantısını (XML) bağlar, ürünler onun ilanı olur
-- (Anayasa 13.19; app/supply). Her ürün 097/114'teki ürün ilanıyla aynı kayıttır (nodes, kind='listing'): aynı sayfa,
-- aynı satın alma kartı, aynı sipariş ve yazışma.
--
-- * core.supply_feeds: bir katalog, tek iştir. `sealed` bağlantı adresleridir; içinde bayi anahtarı olduğu için şifreli
--   durur (app/privacy/seal.py) ve uygulamanın okuma yetkisi yoktur, yalnız core.supply_links verir. `snapshot` dosyanın
--   son okunan hali (sıkıştırılmış): alış fiyatı yalnız burada durur, herkese açık kayda girmez.
--   `key_hash` aynı bağlantının ikinci bir hesapta açılmasını engeller (13.19 j).
-- * Ürün kaydı: source='supply', source_ref='<katalog>:<stok kodunun özeti>'; attributes.supply = {feed, job, sku}.
--   Süresi son okumadan 24 saat sonra biter: bağlantı okunamazsa ürün kendiliğinden satıştan çekilir (13.19 d).
-- * shop_orders.supply: satıcının siparişi tedarikçiye ilettiği an. Alıcıya gösterilmez.
-- * İşi `python -m app.supply.worker` yapar (10 dakikada bir).
--
-- Çalıştırma (depo klasöründen, 115'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/116_supply_catalog.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.supply_feeds (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id   uuid NOT NULL UNIQUE,
  host        text CHECK (length(host) BETWEEN 3 AND 200),
  sealed      bytea,
  key_hash    bytea,
  config      jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) < 262144),
  stats       jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(stats) = 'object' AND pg_column_size(stats) < 262144),
  snapshot    bytea CHECK (octet_length(snapshot) <= 67108864),
  state       text NOT NULL DEFAULT 'empty' CHECK (state IN ('empty', 'reading', 'setup', 'live', 'paused', 'closed')),
  error       text CHECK (length(error) <= 300),
  read_at     timestamptz,                         -- son başarılı okuma
  due_at      timestamptz,                         -- sıradaki okuma ya da yazma; boş: iş yok
  locked_at   timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (state IN ('empty', 'closed') OR sealed IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS supply_feeds_key_idx ON core.supply_feeds (key_hash) WHERE key_hash IS NOT NULL AND state <> 'closed';
CREATE INDEX IF NOT EXISTS supply_feeds_due_idx ON core.supply_feeds (due_at) WHERE due_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS supply_feeds_owner_idx ON core.supply_feeds (owner_id);
CREATE INDEX IF NOT EXISTS nodes_supply_feed_idx ON core.nodes ((attributes #>> '{supply,feed}')) WHERE kind = 'listing' AND source = 'supply';
DROP TRIGGER IF EXISTS supply_feeds_touch ON core.supply_feeds;
CREATE TRIGGER supply_feeds_touch BEFORE UPDATE ON core.supply_feeds FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.supply_feeds ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.supply_feeds FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS supply_feeds_own ON core.supply_feeds;
CREATE POLICY supply_feeds_own ON core.supply_feeds TO n3_app USING (owner_id = (SELECT core.current_owner()))
  WITH CHECK (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.supply_feeds FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT (id, owner_id, intent_id, host, config, stats, snapshot, state, error, read_at, due_at, locked_at, created_at, updated_at) ON core.supply_feeds TO n3_app;
GRANT INSERT (id, owner_id, intent_id) ON core.supply_feeds TO n3_app;
GRANT UPDATE (config, stats, snapshot, state, error, read_at, due_at, locked_at) ON core.supply_feeds TO n3_app;

ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS supply jsonb CHECK (supply IS NULL OR jsonb_typeof(supply) = 'object');

-- Bağlantıyı yazar. Aynı anahtar başka bir açık katalogdaysa reddedilir; kimin kullandığı söylenmez.
CREATE OR REPLACE FUNCTION core.supply_links_set(p_feed uuid, p_host text, p_sealed bytea, p_hash bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_sealed IS NULL OR octet_length(p_sealed) NOT BETWEEN 30 AND 20000 OR octet_length(p_hash) IS DISTINCT FROM 32 THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '22023';
  END IF;
  UPDATE core.supply_feeds
     SET host = p_host, sealed = p_sealed, key_hash = p_hash, error = NULL, read_at = NULL, locked_at = NULL,
         due_at = CASE WHEN state <> 'paused' THEN now() END,         -- durdurulan katalog sürdürülünce okunur
         state = CASE WHEN state IN ('live', 'paused') THEN state ELSE 'reading' END
   WHERE id = p_feed AND owner_id = core.current_owner() AND state <> 'closed';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'katalog bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION core.supply_links(p_feed uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT sealed FROM core.supply_feeds WHERE id = p_feed AND owner_id = core.current_owner() AND state <> 'closed'
$$;

-- Görev: sırası gelen kataloğu alır. Yarıda kalan görevin kilidi 20 dakika sonra düşer.
CREATE OR REPLACE FUNCTION core.supply_claim(p_feed uuid DEFAULT NULL) RETURNS TABLE (id uuid, owner_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.supply_feeds f SET locked_at = now()
   WHERE f.id = (SELECT x.id FROM core.supply_feeds x
                  WHERE x.due_at <= now() AND x.state IN ('reading', 'setup', 'live') AND (p_feed IS NULL OR x.id = p_feed)
                    AND (x.locked_at IS NULL OR x.locked_at < now() - interval '20 minutes')
                  ORDER BY x.due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
  RETURNING f.id, f.owner_id
$$;

-- Ürün resmi: katalog işine bağlı durur (093'teki sınırların dışında; ürün başına sınırı uygulama koyar).
CREATE OR REPLACE FUNCTION core.supply_photo_add(p_feed uuid, p_body bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f    core.supply_feeds%ROWTYPE;
  v_id uuid;
BEGIN
  SELECT * INTO f FROM core.supply_feeds WHERE id = p_feed AND owner_id = core.current_owner() AND state <> 'closed';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'katalog bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.page_images (owner_id, intent_id, kind, body, sha) VALUES (f.owner_id, f.intent_id, 'photo', p_body, sha256(p_body))
  ON CONFLICT (intent_id, kind, sha) DO UPDATE SET pos = core.page_images.pos RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Hiçbir üründe kalmayan resimler silinir. Yayından kalkan ürünün resmi durur (geri gelince yeniden indirilmez).
CREATE OR REPLACE FUNCTION core.supply_photos_sweep(p_feed uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  DELETE FROM core.page_images g USING core.supply_feeds f
   WHERE f.id = p_feed AND f.owner_id = core.current_owner() AND g.intent_id = f.intent_id AND g.created_at < now() - interval '1 hour'
     AND NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.kind = 'listing' AND n.source = 'supply'
                        AND n.attributes #>> '{supply,feed}' = p_feed::text AND n.attributes -> 'photos' ? g.id::text);
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- Satıcı: siparişi tedarikçisine iletti (13.19, Bölüm 3). Yalnız ödenmiş ve henüz kargolanmamış siparişte.
CREATE OR REPLACE FUNCTION core.supply_sent(p_order uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  UPDATE core.shop_orders SET supply = coalesce(supply, '{}') || jsonb_build_object('sent_at', now())
   WHERE id = p_order AND owner_id = v_me AND status = 'accepted';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, 'user', coalesce(core.current_actor(), v_me), 'app', 'inbound', 'order_to_supplier', jsonb_build_object('order_id', p_order));
END $$;

-- Siparişin işi: katalog ürününde katalog işidir (114'teki order_terms_fill'den önce çalışmaz, sonra düzeltir).
CREATE OR REPLACE FUNCTION core.supply_order_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  s jsonb;
BEGIN
  SELECT attributes -> 'supply' INTO s FROM core.nodes WHERE id = NEW.listing_id AND source = 'supply';
  IF s IS NOT NULL THEN
    NEW.owner_intent_id := (s ->> 'job')::uuid;
    NEW.supply := jsonb_build_object('sku', s ->> 'sku');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_zsupply ON core.shop_orders;      -- ad sırası: shop_orders_terms'ten sonra
CREATE TRIGGER shop_orders_zsupply BEFORE INSERT ON core.shop_orders FOR EACH ROW EXECUTE FUNCTION core.supply_order_job();

-- İş kapanınca katalog da kapanır: bağlantı, dosyanın kopyası ve ürün resimleri silinir, ürünler yayından kalkar; verilmiş
-- siparişler durur. Misafir hesap açınca iş yeni sahibine geçer, katalog da onunla gider.
CREATE OR REPLACE FUNCTION core.supply_job_state() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_feed uuid;
BEGIN
  IF OLD.owner_id IS DISTINCT FROM NEW.owner_id THEN
    UPDATE core.supply_feeds SET owner_id = NEW.owner_id WHERE intent_id = NEW.id;
  END IF;
  IF NEW.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    UPDATE core.supply_feeds SET state = 'closed', sealed = NULL, key_hash = NULL, snapshot = NULL, due_at = NULL, locked_at = NULL
     WHERE intent_id = NEW.id AND state <> 'closed' RETURNING id INTO v_feed;
    IF v_feed IS NOT NULL THEN
      UPDATE core.nodes SET status = 'archived', attributes = jsonb_set(attributes, '{photos}', '[]')
       WHERE owner_id = NEW.owner_id AND kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = v_feed::text;
      DELETE FROM core.page_images WHERE intent_id = NEW.id;
    END IF;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS intents_supply_state ON core.intents;
CREATE TRIGGER intents_supply_state AFTER UPDATE OF state, owner_id ON core.intents
  FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state OR OLD.owner_id IS DISTINCT FROM NEW.owner_id) EXECUTE FUNCTION core.supply_job_state();

-- 002'deki işlev; tek fark: katalog ürününe gelen ilgi katalogun işine düşer
CREATE OR REPLACE FUNCTION core.express_interest(p_listing uuid, p_payload jsonb)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  l        core.nodes%ROWTYPE;
  v_intent uuid;
  v_event  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 8192
     OR coalesce(p_payload ->> 'phone', '') !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_payload ->> 'note', '')) > 280 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND (attributes ->> 'expires_at')::timestamptz > now();
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND (constraints ->> 'listing_id' = l.id::text OR id::text = l.attributes #>> '{supply,job}')
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind,
                           payload, verified, external_ref_id)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'interest_received',
          jsonb_build_object('listing_id', l.id, 'listing_title', l.name,
                             'phone', p_payload ->> 'phone', 'note', coalesce(p_payload ->> 'note', ''),
                             'from', coalesce(p_payload -> 'from', '{}'::jsonb)),
          false, 'interest:' || v_me::text || ':' || l.id::text)
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_event;

  IF v_event IS NOT NULL THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('event_id', v_event));
  END IF;
  RETURN v_event;
END $$;

REVOKE ALL ON FUNCTION core.supply_links_set(uuid, text, bytea, bytea), core.supply_links(uuid), core.supply_claim(uuid),
  core.supply_photo_add(uuid, bytea), core.supply_photos_sweep(uuid), core.supply_sent(uuid), core.supply_order_job(), core.supply_job_state() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.supply_links_set(uuid, text, bytea, bytea), core.supply_links(uuid), core.supply_claim(uuid),
  core.supply_photo_add(uuid, bytea), core.supply_photos_sweep(uuid), core.supply_sent(uuid) TO n3_app;

RESET ROLE;
COMMIT;
