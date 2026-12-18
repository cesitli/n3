-- =============================================================================
-- 012 — Stok ve sipariş isteği (pazaryeri, Anayasa: para platform dışında; cüzdan/emanet yok).
--
-- İşletme sayfasında "order" yeteneği açıksa sayfanın attributes.order ayarı vardır:
--   {"items": [{"name": "Bal · 1 kg", "price_try": 450, "unit": "adet", "stock": 12}, ...],   (stok yoksa sınırsız)
--    "delivery": [{"kind": "pickup"}, {"kind": "delivery", "fee_try": 50}, {"kind": "cargo", "fee_try": 90}]}
-- Müşteri adet ve teslim şekli seçip sipariş İSTEĞİ bırakır; işletme onaylayınca stoktan düşer.
-- Bekleyen istek en çok 24 saat stok tutar (başkası o adedi alamaz). Ödeme ve adres taraflar arasında konuşulur;
-- platform açık adres toplamaz, ödeme almaz.
--
-- Tablo adı core.shop_orders: core.orders 003'te anlaşma kaydıdır (alıcı-satıcı mutabakatı), bu değil.
--
-- Çalıştırma (005'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/012_orders.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.shop_orders (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id           uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme
  listing_id         uuid NOT NULL,
  customer_id        uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  customer_intent_id uuid,
  items              jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 20),
  delivery           jsonb NOT NULL CHECK (jsonb_typeof(delivery) = 'object'),
  total_try          integer CHECK (total_try IS NULL OR total_try >= 0),
  status             text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','accepted','declined','cancelled','fulfilled')),
  hold_until         timestamptz NOT NULL,
  contact            jsonb NOT NULL CHECK (jsonb_typeof(contact) = 'object' AND pg_column_size(contact) < 2048),
  decided_at         timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CHECK (customer_id <> owner_id),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS shop_orders_listing_idx  ON core.shop_orders (listing_id, status, hold_until);
CREATE INDEX IF NOT EXISTS shop_orders_owner_idx    ON core.shop_orders (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS shop_orders_customer_idx ON core.shop_orders (customer_id, created_at DESC);
DROP TRIGGER IF EXISTS shop_orders_touch ON core.shop_orders;
CREATE TRIGGER shop_orders_touch BEFORE UPDATE ON core.shop_orders FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

ALTER TABLE core.shop_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.shop_orders FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS shop_orders_select ON core.shop_orders;
CREATE POLICY shop_orders_select ON core.shop_orders FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR customer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.shop_orders TO n3_app, n3_worker;

-- Bekleyen (süresi dolmamış) isteklerin tuttuğu adet.
CREATE OR REPLACE FUNCTION core.order_reserved(p_listing uuid, p_name text, p_except uuid DEFAULT NULL) RETURNS integer
LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum((i ->> 'qty')::int), 0)::int
    FROM core.shop_orders o, jsonb_array_elements(o.items) i
   WHERE o.listing_id = p_listing AND o.status = 'pending' AND o.hold_until > now()
     AND (p_except IS NULL OR o.id <> p_except) AND i ->> 'name' = p_name
$$;

-- Sayfanın stoğunu değiştirir (onayda düşer, onaylı sipariş iptalinde geri gelir). Stoksuz kalem dokunulmaz.
CREATE OR REPLACE FUNCTION core.order_stock_apply(p_listing uuid, p_items jsonb, p_sign integer) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  v_attrs jsonb;
  v_new   jsonb := '[]'::jsonb;
  it      jsonb;
  q       integer;
BEGIN
  SELECT attributes INTO v_attrs FROM core.nodes WHERE id = p_listing FOR UPDATE;
  FOR it IN SELECT * FROM jsonb_array_elements(coalesce(v_attrs #> '{order,items}', '[]')) LOOP
    SELECT coalesce(sum((x ->> 'qty')::int), 0) INTO q FROM jsonb_array_elements(p_items) x WHERE x ->> 'name' = it ->> 'name';
    IF q > 0 AND jsonb_typeof(it -> 'stock') = 'number' THEN
      IF (it ->> 'stock')::int + p_sign * q < 0 THEN
        RAISE EXCEPTION 'stok yetersiz: %', it ->> 'name' USING ERRCODE = '23P01';
      END IF;
      it := jsonb_set(it, '{stock}', to_jsonb((it ->> 'stock')::int + p_sign * q));
    END IF;
    v_new := v_new || jsonb_build_array(it);
  END LOOP;
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{order,items}', v_new) WHERE id = p_listing;
END $$;

-- Herkese açık: kalemlerin şu an alınabilecek adedi (stoksuzda NULL = sınırsız). Kim aldı görünmez.
CREATE OR REPLACE FUNCTION core.order_available(p_listing uuid)
RETURNS TABLE (name text, available integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT it ->> 'name',
         CASE WHEN jsonb_typeof(it -> 'stock') = 'number'
              THEN greatest(0, (it ->> 'stock')::int - core.order_reserved(l.id, it ->> 'name')) END
    FROM core.nodes l, jsonb_array_elements(l.attributes #> '{order,items}') it
   WHERE l.id = p_listing AND l.kind = 'listing' AND l.visibility = 'public' AND l.status = 'active'
     AND jsonb_typeof(l.attributes -> 'order') = 'object'
$$;

-- Müşteri: sipariş isteği. p_items = [{"name": "...", "qty": 2}, ...]; p_delivery = pickup | delivery | cargo.
CREATE OR REPLACE FUNCTION core.request_order(p_listing uuid, p_items jsonb, p_delivery text, p_contact jsonb,
                                              p_intent uuid DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  l        core.nodes%ROWTYPE;
  v_cfg    jsonb;
  v_dlv    jsonb;
  v_items  jsonb := '[]'::jsonb;
  v_total  integer := 0;
  v_priced boolean := true;
  v_id     uuid;
  v_intent uuid;
  x        jsonb;
  it       jsonb;
  q        integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object'
     OR coalesce(p_contact ->> 'phone', '') !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_contact ->> 'name', '')) NOT BETWEEN 2 AND 60
     OR length(coalesce(p_contact ->> 'note', '')) > 280
     OR core.has_hidden_chars(p_contact::text) THEN
    RAISE EXCEPTION 'gecersiz iletisim' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR jsonb_array_length(p_items) NOT BETWEEN 1 AND 20
     OR (SELECT count(DISTINCT e ->> 'name') FROM jsonb_array_elements(p_items) e) <> jsonb_array_length(p_items) THEN
    RAISE EXCEPTION 'gecersiz kalem' USING ERRCODE = '22023';
  END IF;

  -- Sayfa kilitlenir: aynı sayfaya gelen istekler sırayla işlenir (aynı adet iki kişiye satılmaz).
  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND jsonb_typeof(attributes -> 'order') = 'object'
     AND (attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'siparis sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'order';

  SELECT d INTO v_dlv FROM jsonb_array_elements(v_cfg -> 'delivery') d WHERE d ->> 'kind' = p_delivery LIMIT 1;
  IF v_dlv IS NULL THEN
    RAISE EXCEPTION 'teslim sekli gecersiz' USING ERRCODE = '22023';
  END IF;

  -- Fiyat, birim ve stok sayfanın kendi listesinden (istemciden gelen fiyat kullanılmaz)
  FOR x IN SELECT * FROM jsonb_array_elements(p_items) LOOP
    IF jsonb_typeof(x -> 'qty') IS DISTINCT FROM 'number' OR (x ->> 'qty')::numeric <> floor((x ->> 'qty')::numeric)
       OR (x ->> 'qty')::int NOT BETWEEN 1 AND 999 THEN
      RAISE EXCEPTION 'gecersiz adet' USING ERRCODE = '22023';
    END IF;
    q := (x ->> 'qty')::int;
    it := NULL;
    SELECT e INTO it FROM jsonb_array_elements(v_cfg -> 'items') e WHERE e ->> 'name' = x ->> 'name' LIMIT 1;
    IF it IS NULL THEN
      RAISE EXCEPTION 'kalem bulunamadi: %', x ->> 'name' USING ERRCODE = '22023';
    END IF;
    IF jsonb_typeof(it -> 'stock') = 'number'
       AND q > (it ->> 'stock')::int - core.order_reserved(l.id, it ->> 'name') THEN
      RAISE EXCEPTION 'stok yetersiz: %', it ->> 'name' USING ERRCODE = '23P01';
    END IF;
    IF jsonb_typeof(it -> 'price_try') = 'number' THEN
      v_total := v_total + q * (it ->> 'price_try')::int;
    ELSE
      v_priced := false;
    END IF;
    v_items := v_items || jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
                 'name', it ->> 'name', 'qty', q, 'unit', it -> 'unit', 'price_try', it -> 'price_try')));
  END LOOP;
  IF jsonb_typeof(v_dlv -> 'fee_try') = 'number' THEN
    v_total := v_total + (v_dlv ->> 'fee_try')::int;
  END IF;

  -- Aynı kişi aynı sayfada en çok 2 bekleyen istek tutabilir (stok kapatma kötüye kullanımı)
  IF (SELECT count(*) FROM core.shop_orders o WHERE o.listing_id = l.id AND o.customer_id = v_me
        AND o.status = 'pending' AND o.hold_until > now()) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  INSERT INTO core.shop_orders (owner_id, listing_id, customer_id, customer_intent_id, items, delivery, total_try,
                           hold_until, contact)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_items,
          jsonb_strip_nulls(jsonb_build_object('kind', p_delivery, 'fee_try', v_dlv -> 'fee_try')),
          CASE WHEN v_priced THEN v_total END, now() + interval '24 hours',
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', '')))
  RETURNING id INTO v_id;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'order_requested',
          jsonb_build_object('order_id', v_id, 'listing_id', l.id, 'items', v_items), false);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('order_id', v_id));
  RETURN v_id;
END $$;

-- İşletme: onay (stoktan düşer) ya da ret.
CREATE OR REPLACE FUNCTION core.decide_order(p_order uuid, p_accept boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me  uuid := core.current_owner();
  o     core.shop_orders%ROWTYPE;
  v_new text := CASE WHEN p_accept THEN 'accepted' ELSE 'declined' END;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = v_me AND v_me IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.nodes WHERE id = o.listing_id FOR UPDATE;
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order FOR UPDATE;
  IF o.status <> 'pending' THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez: %', o.status USING ERRCODE = '22023';
  END IF;
  IF p_accept THEN
    PERFORM core.order_stock_apply(o.listing_id, o.items, -1);
  END IF;
  UPDATE core.shop_orders SET status = v_new, decided_at = now() WHERE id = o.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (o.customer_id,
          (SELECT id FROM core.intents WHERE id = o.customer_intent_id AND owner_id = o.customer_id),
          'user', v_me, 'platform', 'inbound', 'order_' || v_new, jsonb_build_object('order_id', o.id));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (o.customer_id, 'notify_owner', jsonb_build_object('order_id', o.id));
  RETURN v_new;
END $$;

-- İptal: müşteri bekleyen ya da onaylı isteğini, işletme onayladığını iptal edebilir (teslim edilmemişse).
-- Onaylı sipariş iptal olunca adet stoğa geri döner.
CREATE OR REPLACE FUNCTION core.cancel_order(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  o       core.shop_orders%ROWTYPE;
  v_other uuid;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND v_me IS NOT NULL AND v_me IN (owner_id, customer_id);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.nodes WHERE id = o.listing_id FOR UPDATE;
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order FOR UPDATE;
  IF o.status NOT IN ('pending', 'accepted') THEN
    RAISE EXCEPTION 'siparis iptal edilemez' USING ERRCODE = '22023';
  END IF;
  IF o.status = 'accepted' THEN
    PERFORM core.order_stock_apply(o.listing_id, o.items, 1);
  END IF;
  UPDATE core.shop_orders SET status = 'cancelled', decided_at = now() WHERE id = o.id;
  v_other := CASE WHEN v_me = o.owner_id THEN o.customer_id ELSE o.owner_id END;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_other, 'user', v_me, 'platform', 'inbound', 'order_cancelled',
          jsonb_build_object('order_id', o.id, 'by', CASE WHEN v_me = o.owner_id THEN 'business' ELSE 'customer' END));
  RETURN 'cancelled';
END $$;

-- İşletme: teslim edildi.
CREATE OR REPLACE FUNCTION core.fulfill_order(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me uuid := core.current_owner();
  o    core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = v_me AND v_me IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status <> 'accepted' THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez: %', o.status USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET status = 'fulfilled', decided_at = now() WHERE id = o.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (o.customer_id, 'user', v_me, 'platform', 'inbound', 'order_fulfilled', jsonb_build_object('order_id', o.id));
  RETURN 'fulfilled';
END $$;

REVOKE ALL ON FUNCTION core.order_reserved(uuid, text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.order_stock_apply(uuid, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.order_available(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.request_order(uuid, jsonb, text, jsonb, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.decide_order(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.cancel_order(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.fulfill_order(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.order_available(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.request_order(uuid, jsonb, text, jsonb, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.decide_order(uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.cancel_order(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.fulfill_order(uuid) TO n3_app;

COMMIT;
