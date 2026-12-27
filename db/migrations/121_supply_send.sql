-- =============================================================================
-- 121 — Siparişi tedarikçiye iletme (Anayasa 13.19 m; app/supply/send.py). Proje sahibi istedi (2026-12-27).
--
-- * core.supply_accounts: satıcının sipariş hesapları. feed_id dolu: o kataloğun tedarikçisindeki hesabı; boş: kargo
--   hizmetindeki hesabı (bütün kataloglarda geçer). `sealed` hesabın anahtarıdır, şifreli durur (app/privacy/seal.py) ve
--   uygulamanın okuma yetkisi yoktur, yalnız core.supply_account_key verir.
-- * core.supply_sends: siparişin iletim durumu. Sipariş ödenince kendiliğinden açılır.
--     check (fiyat, stok ve kargo ücretine bakılacak) · ask (tutar hazır, satıcının onayını bekliyor) ·
--     label (kargo barkodu alınacak) · order (sipariş geçilecek) · sent (tedarikçide) · shipped (kargoda) ·
--     held (satıcıya sorulacak bir engel var) · done · stop
--   Her dış çağrının tekrar anahtarı sipariş numarasıdır: görev yarıda kesilse de ikinci sipariş açılmaz.
--
-- Çalıştırma (depo kökünden, 120'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/121_supply_send.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.supply_accounts (
  id          uuid PRIMARY KEY,
  owner_id    uuid NOT NULL REFERENCES core.nodes (id) ON DELETE CASCADE,
  feed_id     uuid REFERENCES core.supply_feeds (id) ON DELETE CASCADE,
  service     text NOT NULL CHECK (service ~ '^[a-z][a-z0-9_]{1,39}$'),
  sealed      bytea NOT NULL CHECK (octet_length(sealed) BETWEEN 30 AND 2000),
  config      jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(config) = 'object' AND pg_column_size(config) < 8192),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (owner_id, feed_id)
);
ALTER TABLE core.supply_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.supply_accounts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS supply_accounts_own ON core.supply_accounts;
CREATE POLICY supply_accounts_own ON core.supply_accounts TO n3_app USING (owner_id = (SELECT core.current_owner()))
  WITH CHECK (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.supply_accounts FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT (id, owner_id, feed_id, service, config, created_at), DELETE ON core.supply_accounts TO n3_app;
GRANT UPDATE (config) ON core.supply_accounts TO n3_app;

CREATE OR REPLACE FUNCTION core.supply_account_set(p_id uuid, p_feed uuid, p_service text, p_sealed bytea, p_config jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR p_feed IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.supply_feeds WHERE id = p_feed AND owner_id = v_me AND state <> 'closed') THEN
    RAISE EXCEPTION 'katalog bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.supply_accounts (id, owner_id, feed_id, service, sealed, config) VALUES (p_id, v_me, p_feed, p_service, p_sealed, p_config)
  ON CONFLICT (owner_id, feed_id) DO UPDATE SET id = EXCLUDED.id, service = EXCLUDED.service, sealed = EXCLUDED.sealed, config = EXCLUDED.config, created_at = now();
END $$;

CREATE OR REPLACE FUNCTION core.supply_account_key(p_id uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT sealed FROM core.supply_accounts WHERE id = p_id AND owner_id = core.current_owner()
$$;

CREATE TABLE IF NOT EXISTS core.supply_sends (
  order_id    uuid PRIMARY KEY REFERENCES core.shop_orders (id) ON DELETE CASCADE,
  owner_id    uuid NOT NULL REFERENCES core.nodes (id) ON DELETE CASCADE,
  feed_id     uuid NOT NULL REFERENCES core.supply_feeds (id) ON DELETE CASCADE,
  state       text NOT NULL DEFAULT 'check' CHECK (state IN ('check', 'ask', 'label', 'order', 'sent', 'shipped', 'held', 'done', 'stop')),
  info        jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(info) = 'object' AND pg_column_size(info) < 16384),
  error       text CHECK (length(error) <= 400),
  tries       smallint NOT NULL DEFAULT 0,
  ok_at       timestamptz,                       -- satıcının bu sipariş için onayı
  due_at      timestamptz,                       -- sıradaki adım; boş: satıcıyı bekliyor ya da bitti
  locked_at   timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS supply_sends_due_idx ON core.supply_sends (due_at) WHERE due_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS supply_sends_feed_idx ON core.supply_sends (feed_id);
DROP TRIGGER IF EXISTS supply_sends_touch ON core.supply_sends;
CREATE TRIGGER supply_sends_touch BEFORE UPDATE ON core.supply_sends FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.supply_sends ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.supply_sends FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS supply_sends_own ON core.supply_sends;
CREATE POLICY supply_sends_own ON core.supply_sends TO n3_app USING (owner_id = (SELECT core.current_owner()))
  WITH CHECK (owner_id = (SELECT core.current_owner())
              AND EXISTS (SELECT 1 FROM core.shop_orders o WHERE o.id = order_id AND o.owner_id = (SELECT core.current_owner())));
REVOKE ALL ON core.supply_sends FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT, INSERT ON core.supply_sends TO n3_app;
GRANT UPDATE (state, info, error, tries, ok_at, due_at, locked_at) ON core.supply_sends TO n3_app;

-- Ödenen katalog siparişi, tedarikçisi ve kargosu bağlıysa iletim sırasına girer; iptal olunca görev bunu görür.
CREATE OR REPLACE FUNCTION core.supply_send_open() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_feed uuid := (NEW.supply ->> 'feed')::uuid;
BEGIN
  IF NEW.status = 'accepted' THEN
    INSERT INTO core.supply_sends (order_id, owner_id, feed_id, due_at)
    SELECT NEW.id, NEW.owner_id, v_feed, now()
     WHERE EXISTS (SELECT 1 FROM core.supply_accounts WHERE owner_id = NEW.owner_id AND feed_id = v_feed)
       AND EXISTS (SELECT 1 FROM core.supply_accounts WHERE owner_id = NEW.owner_id AND feed_id IS NULL)
    ON CONFLICT DO NOTHING;
  ELSE
    UPDATE core.supply_sends SET due_at = now() WHERE order_id = NEW.id AND state NOT IN ('done', 'stop');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS shop_orders_supply_send ON core.shop_orders;
CREATE TRIGGER shop_orders_supply_send AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.supply ? 'feed' AND OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION core.supply_send_open();

-- Görev: sırası gelen iletim. Yarıda kalan görevin kilidi 10 dakika sonra düşer.
CREATE OR REPLACE FUNCTION core.supply_send_claim(p_order uuid DEFAULT NULL) RETURNS TABLE (order_id uuid, owner_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.supply_sends s SET locked_at = now()
   WHERE s.order_id = (SELECT x.order_id FROM core.supply_sends x
                        WHERE x.due_at <= now() AND (x.locked_at IS NULL OR x.locked_at < now() - interval '10 minutes') AND (p_order IS NULL OR x.order_id = p_order)
                        ORDER BY x.due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
  RETURNING s.order_id, s.owner_id
$$;

-- Satıcıya haber: siparişi onayını bekliyor ya da bir engel var.
CREATE OR REPLACE FUNCTION core.supply_send_tell(p_order uuid, p_kind text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_kind NOT IN ('supply_send_ask', 'supply_send_held')
     OR NOT EXISTS (SELECT 1 FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner()) THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.order_tell(core.current_owner(), NULL, p_kind, p_order);
END $$;

-- Katalog kapanınca tedarikçi hesabının anahtarı silinir.
CREATE OR REPLACE FUNCTION core.supply_accounts_drop() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.supply_accounts WHERE feed_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS supply_feeds_accounts_drop ON core.supply_feeds;
CREATE TRIGGER supply_feeds_accounts_drop AFTER UPDATE OF state ON core.supply_feeds
  FOR EACH ROW WHEN (NEW.state = 'closed' AND OLD.state <> 'closed') EXECUTE FUNCTION core.supply_accounts_drop();

REVOKE ALL ON FUNCTION core.supply_account_set(uuid, uuid, text, bytea, jsonb), core.supply_account_key(uuid), core.supply_send_open(), core.supply_send_claim(uuid),
  core.supply_send_tell(uuid, text), core.supply_accounts_drop() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.supply_account_set(uuid, uuid, text, bytea, jsonb), core.supply_account_key(uuid), core.supply_send_claim(uuid), core.supply_send_tell(uuid, text) TO n3_app;

COMMIT;
