-- =============================================================================
-- 113 — Siparişte teslimat adresi (Anayasa 8.7, v1.41). 012'deki "platform açık adres toplamaz" tercihinin yerine geçer.
--
-- * Hangi teslim şeklinin adres istediği veridir: sahipsiz kind='delivery_kind' düğümü,
--   attributes = {"label": "Kargo", "address": true}. Kodda teslim şekli adıyla koşul yoktur.
-- * Açık adres uygulamada şifrelenir (app/privacy/seal.py); veritabanı yalnız şifreli değeri tutar ve çözemez.
--   İl ve ilçe siparişin teslim bilgisinde açıktır: işletme kargo kararını onaydan önce verebilsin.
-- * Tabloya doğrudan yetki yoktur. Müşteri kendi siparişine yazar (order_address_set); müşteri her zaman, işletme yalnız
--   onayladıktan sonra açar (order_address_open). İşletmenin her açışı müşterinin olay kaydına düşer, adres yazılmaz.
-- * Silme: ret ve iptalde hemen (tetikleyici); teslimden p_days gün sonra, cevapsız kalan istekte süre dolunca ve
--   onaylanıp p_open_days gün teslim edilmeyende gece görevinde (order_address_purge).
--
-- Çalıştırma (012 ve 056'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/113_order_address.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
SELECT NULL, 'delivery_kind', v.k, 'public', 'active', 'seed', v.a::jsonb
  FROM (VALUES ('pickup',   '{"label": "Gelip alma", "address": false, "sort": 1}'),
               ('delivery', '{"label": "Adrese teslim", "address": true, "sort": 2}'),
               ('cargo',    '{"label": "Kargo", "address": true, "sort": 3}')) v(k, a)
ON CONFLICT (kind, name) WHERE owner_id IS NULL
DO UPDATE SET attributes = EXCLUDED.attributes, updated_at = now();

CREATE TABLE IF NOT EXISTS core.order_addresses (
  order_id   uuid PRIMARY KEY REFERENCES core.shop_orders(id) ON DELETE CASCADE,
  value_enc  bytea NOT NULL CHECK (octet_length(value_enc) BETWEEN 30 AND 4096),   -- sürüm + nonce + AES-GCM
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.order_addresses ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.order_addresses FORCE ROW LEVEL SECURITY;
-- İki taraf yalnız "adres duruyor mu" bilgisini okur; şifreli değer sütununa yetki yoktur.
DROP POLICY IF EXISTS order_addresses_select ON core.order_addresses;
CREATE POLICY order_addresses_select ON core.order_addresses FOR SELECT TO n3_app, n3_worker
  USING (EXISTS (SELECT 1 FROM core.shop_orders o WHERE o.id = order_id
                    AND (SELECT core.current_owner()) IN (o.owner_id, o.customer_id)));
REVOKE ALL ON core.order_addresses FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT (order_id) ON core.order_addresses TO n3_app, n3_worker;

-- Müşteri: bekleyen siparişinin adresi (sipariş isteğiyle aynı işlemde).
CREATE OR REPLACE FUNCTION core.order_address_set(p_order uuid, p_value bytea, p_city text, p_district text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF length(coalesce(p_city, '')) NOT BETWEEN 2 AND 40 OR length(coalesce(p_district, '')) NOT BETWEEN 2 AND 60
     OR core.has_hidden_chars(p_city || p_district) THEN
    RAISE EXCEPTION 'gecersiz adres' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET delivery = delivery || jsonb_build_object('city', p_city, 'district', p_district)
   WHERE id = p_order AND customer_id = v_me AND v_me IS NOT NULL AND status = 'pending';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.order_addresses (order_id, value_enc) VALUES (p_order, p_value)
  ON CONFLICT (order_id) DO UPDATE SET value_enc = EXCLUDED.value_enc, created_at = now();
END $$;

-- Şifreli adres: müşteriye her zaman, işletmeye yalnız onaydan sonra. Silinmişse NULL.
CREATE OR REPLACE FUNCTION core.order_address_open(p_order uuid) RETURNS bytea
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  o     core.shop_orders%ROWTYPE;
  v_val bytea;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND v_me IS NOT NULL AND v_me IN (owner_id, customer_id);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_me = o.owner_id AND o.status NOT IN ('accepted', 'fulfilled') THEN
    RAISE EXCEPTION 'adres onaydan sonra gorunur' USING ERRCODE = '42501';
  END IF;
  SELECT value_enc INTO v_val FROM core.order_addresses WHERE order_id = o.id;
  IF v_val IS NOT NULL AND v_me = o.owner_id THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (o.customer_id, 'user', coalesce(core.current_actor(), v_me), 'platform', 'inbound', 'order_address_viewed',
            jsonb_build_object('order_id', o.id, 'by', o.owner_id));
  END IF;
  RETURN v_val;
END $$;

-- Ret ve iptalde adres hemen gider.
CREATE OR REPLACE FUNCTION core.order_address_drop() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.order_addresses WHERE order_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS shop_orders_address_drop ON core.shop_orders;
CREATE TRIGGER shop_orders_address_drop AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.status IN ('declined', 'cancelled')) EXECUTE FUNCTION core.order_address_drop();

-- Gece görevi (app/privacy/retention.py): süresi dolan adresleri siler, kaç tane sildiğini döndürür.
CREATE OR REPLACE FUNCTION core.order_address_purge(p_days integer DEFAULT 30, p_open_days integer DEFAULT 180) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  IF p_days < 1 OR p_open_days < 1 THEN
    RAISE EXCEPTION 'gecersiz sure' USING ERRCODE = '22023';
  END IF;
  DELETE FROM core.order_addresses a USING core.shop_orders o
   WHERE o.id = a.order_id
     AND CASE o.status
           WHEN 'fulfilled' THEN o.decided_at < now() - make_interval(days => p_days)
           WHEN 'accepted'  THEN o.decided_at < now() - make_interval(days => p_open_days)
           WHEN 'pending'   THEN o.hold_until < now()
           ELSE true END;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.order_address_set(uuid, bytea, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.order_address_open(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.order_address_drop() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.order_address_purge(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.order_address_set(uuid, bytea, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.order_address_open(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.order_address_purge(integer, integer) TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
