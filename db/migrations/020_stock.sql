-- =============================================================================
-- 020 — ERP-lite: stok hareketleri, az kalan uyarısı ve tedarikçiler.
--
-- Stoğun kendisi 012'deki gibi sayfanın sipariş ayarında durur (attributes.order.items[].stock; müşteri o
-- sayıya göre sipariş bırakır). Bu migration her değişikliği bir hareket olarak yazar (core.stock_moves,
-- yalnız eklenir, güncellenmez):
--   order        sipariş onaylandı (−)          order_cancel  onaylı sipariş iptal (+)
--   restock      mal geldi / üretildi (+)       waste         fire, bozuldu, kayıp (−)
--   count        sayım: stok bu sayıya ayarlandı (fark yazılır)
--   edit         sayfa formundan elle değişti (fark yazılır)
-- Sipariş hareketleri core.shop_orders üzerindeki tetikleyiciyle yazılır (012'deki onay/iptal kuralı değişmez).
--
-- core.stock_items: kalem başına işletmenin ayarı (az kalan sınırı, tedarikçi). core.suppliers: işletmenin
-- tedarikçi defteri (ad, numara, not). Platform tedarikçiye mesaj göndermez; işletme kendi cihazından yazar.
-- Maliyet ve fiyat yalnız işletmenin yazdığıdır; model tahmin etmez.
--
-- Çalıştırma (019'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/020_stock.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.suppliers (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  phone_e164 text CHECK (phone_e164 IS NULL OR phone_e164 ~ '^\+[1-9][0-9]{7,14}$'),
  note       text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 300),
  archived   boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, owner_id)
);
CREATE INDEX IF NOT EXISTS suppliers_owner_idx ON core.suppliers (owner_id) WHERE NOT archived;

CREATE TABLE IF NOT EXISTS core.stock_items (
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id  uuid NOT NULL,
  item        text NOT NULL CHECK (length(item) BETWEEN 1 AND 120),
  min_stock   integer CHECK (min_stock IS NULL OR min_stock BETWEEN 0 AND 100000),
  supplier_id uuid,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (listing_id, item),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE,
  FOREIGN KEY (supplier_id, owner_id) REFERENCES core.suppliers (id, owner_id) ON DELETE SET NULL (supplier_id)
);

CREATE TABLE IF NOT EXISTS core.stock_moves (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id  uuid NOT NULL,
  item        text NOT NULL CHECK (length(item) BETWEEN 1 AND 120),
  kind        text NOT NULL CHECK (kind IN ('order', 'order_cancel', 'restock', 'waste', 'count', 'edit')),
  delta       integer NOT NULL CHECK (delta BETWEEN -1000000 AND 1000000),
  stock_after integer CHECK (stock_after IS NULL OR stock_after >= 0),
  order_id    uuid,
  supplier_id uuid,
  unit_cost_try integer CHECK (unit_cost_try IS NULL OR unit_cost_try BETWEEN 0 AND 10000000),   -- işletmenin yazdığı
  actor_id    uuid,
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS stock_moves_listing_idx ON core.stock_moves (listing_id, created_at DESC);
CREATE INDEX IF NOT EXISTS stock_moves_item_idx ON core.stock_moves (listing_id, item, created_at DESC);

-- Hareket defteri yalnız eklenir (silme yalnız sayfa/hesap silinince zincirleme olur; uygulamanın silme yetkisi yok).
CREATE OR REPLACE FUNCTION core.forbid_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% tablosu yalnizca eklenebilir', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$;
DROP TRIGGER IF EXISTS stock_moves_append_only ON core.stock_moves;
CREATE TRIGGER stock_moves_append_only BEFORE UPDATE ON core.stock_moves
  FOR EACH ROW EXECUTE FUNCTION core.forbid_update();

ALTER TABLE core.suppliers ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.suppliers FORCE ROW LEVEL SECURITY;
ALTER TABLE core.stock_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.stock_items FORCE ROW LEVEL SECURITY;
ALTER TABLE core.stock_moves ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.stock_moves FORCE ROW LEVEL SECURITY;
DO $$
DECLARE t text; op text;
BEGIN
  FOREACH t IN ARRAY ARRAY['suppliers', 'stock_items'] LOOP
    FOREACH op IN ARRAY ARRAY['select', 'insert', 'update'] LOOP
      EXECUTE format('DROP POLICY IF EXISTS %1$s_%2$s ON core.%1$s', t, op);
    END LOOP;
    EXECUTE format('CREATE POLICY %1$s_select ON core.%1$s FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()))', t);
    EXECUTE format('CREATE POLICY %1$s_insert ON core.%1$s FOR INSERT TO n3_app WITH CHECK (owner_id = (SELECT core.current_owner()))', t);
    EXECUTE format('CREATE POLICY %1$s_update ON core.%1$s FOR UPDATE TO n3_app USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()))', t);
  END LOOP;
END $$;
DROP POLICY IF EXISTS stock_moves_select ON core.stock_moves;
CREATE POLICY stock_moves_select ON core.stock_moves FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT, INSERT, UPDATE ON core.suppliers, core.stock_items TO n3_app;
GRANT SELECT ON core.suppliers, core.stock_items, core.stock_moves TO n3_worker;
GRANT SELECT ON core.stock_moves TO n3_app;

-- Kalemin şu anki stoğu (stoksuz = NULL).
CREATE OR REPLACE FUNCTION core.stock_of(p_attrs jsonb, p_item text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN jsonb_typeof(it -> 'stock') = 'number' THEN (it ->> 'stock')::int END
    FROM jsonb_array_elements(coalesce(p_attrs #> '{order,items}', '[]')) it WHERE it ->> 'name' = p_item LIMIT 1
$$;

-- Sipariş onayı/iptali: stok 012'deki kuralla değişti; burada yalnız hareket yazılır (stoklu kalemler).
CREATE OR REPLACE FUNCTION core.stock_log_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_kind  text;
  v_sign  integer;
  v_attrs jsonb;
BEGIN
  IF OLD.status = 'pending' AND NEW.status = 'accepted' THEN
    v_kind := 'order'; v_sign := -1;
  ELSIF OLD.status = 'accepted' AND NEW.status = 'cancelled' THEN
    v_kind := 'order_cancel'; v_sign := 1;
  ELSE
    RETURN NEW;
  END IF;
  SELECT attributes INTO v_attrs FROM core.nodes WHERE id = NEW.listing_id;
  INSERT INTO core.stock_moves (owner_id, listing_id, item, kind, delta, stock_after, order_id, actor_id)
  SELECT NEW.owner_id, NEW.listing_id, x.name, v_kind, v_sign * x.q, core.stock_of(v_attrs, x.name), NEW.id,
         core.current_owner()
    FROM (SELECT i ->> 'name' AS name, sum((i ->> 'qty')::int) AS q FROM jsonb_array_elements(NEW.items) i GROUP BY 1) x
   WHERE core.stock_of(v_attrs, x.name) IS NOT NULL AND x.q > 0;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_stock_log ON core.shop_orders;
CREATE TRIGGER shop_orders_stock_log AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION core.stock_log_order();

-- Sahip: stok hareketi. p_kind: restock (+p_qty), waste (−p_qty), count (stok = p_qty).
-- Stoksuz (sınırsız) kalemde yalnız sayım yapılabilir: sayım stoğu takibe alır.
CREATE OR REPLACE FUNCTION core.stock_move(p_listing uuid, p_item text, p_kind text, p_qty integer,
                                           p_supplier uuid DEFAULT NULL, p_unit_cost integer DEFAULT NULL,
                                           OUT stock integer, OUT delta integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_attrs jsonb;
  v_cur   integer;
  v_items jsonb;
BEGIN
  SELECT n.attributes INTO v_attrs FROM core.nodes n
   WHERE n.id = p_listing AND n.owner_id = v_me AND n.kind = 'listing' AND v_me IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(v_attrs #> '{order,items}', '[]')) it WHERE it ->> 'name' = p_item) THEN
    RAISE EXCEPTION 'kalem bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_kind NOT IN ('restock', 'waste', 'count') OR p_qty IS NULL OR p_qty < 0 OR p_qty > 100000
     OR (p_kind <> 'count' AND p_qty = 0) THEN
    RAISE EXCEPTION 'adet gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_supplier IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.suppliers s WHERE s.id = p_supplier AND s.owner_id = v_me) THEN
    RAISE EXCEPTION 'tedarikci bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cur := core.stock_of(v_attrs, p_item);
  IF v_cur IS NULL AND p_kind <> 'count' THEN
    RAISE EXCEPTION 'once sayim gir' USING ERRCODE = '55000';
  END IF;
  stock := CASE p_kind WHEN 'restock' THEN v_cur + p_qty WHEN 'waste' THEN v_cur - p_qty ELSE p_qty END;
  IF stock < 0 THEN
    RAISE EXCEPTION 'stok yetersiz' USING ERRCODE = '23P01';
  END IF;
  IF stock > 1000000 THEN
    RAISE EXCEPTION 'adet gecersiz' USING ERRCODE = '22023';
  END IF;
  delta := stock - coalesce(v_cur, 0);
  SELECT jsonb_agg(CASE WHEN it ->> 'name' = p_item THEN jsonb_set(it, '{stock}', to_jsonb(stock)) ELSE it END ORDER BY i)
    INTO v_items FROM jsonb_array_elements(v_attrs #> '{order,items}') WITH ORDINALITY x(it, i);
  UPDATE core.nodes n SET attributes = jsonb_set(n.attributes, '{order,items}', v_items) WHERE n.id = p_listing;
  INSERT INTO core.stock_moves (owner_id, listing_id, item, kind, delta, stock_after, supplier_id, unit_cost_try, actor_id)
  VALUES (v_me, p_listing, p_item, p_kind, delta, stock, p_supplier,
          CASE WHEN p_kind = 'restock' THEN p_unit_cost END, v_me);
END $$;

-- Sahip: sayfa formu kaydedildikten sonra elle değişen stokları hareket olarak yazar (p_old: kayıttan önceki
-- attributes.order.items). Uygulama kayıttan hemen sonra çağırır.
CREATE OR REPLACE FUNCTION core.stock_note_edit(p_listing uuid, p_old jsonb) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_attrs jsonb;
  v_n     integer;
BEGIN
  SELECT n.attributes INTO v_attrs FROM core.nodes n WHERE n.id = p_listing AND n.owner_id = v_me AND v_me IS NOT NULL;
  IF NOT FOUND OR jsonb_typeof(p_old) IS DISTINCT FROM 'array' THEN
    RETURN 0;
  END IF;
  INSERT INTO core.stock_moves (owner_id, listing_id, item, kind, delta, stock_after, actor_id)
  SELECT v_me, p_listing, it ->> 'name', 'edit',
         (it ->> 'stock')::int - coalesce(core.stock_of(jsonb_build_object('order', jsonb_build_object('items', p_old)), it ->> 'name'), 0),
         (it ->> 'stock')::int, v_me
    FROM jsonb_array_elements(coalesce(v_attrs #> '{order,items}', '[]')) it
   WHERE jsonb_typeof(it -> 'stock') = 'number'
     AND (it ->> 'stock')::int IS DISTINCT FROM core.stock_of(jsonb_build_object('order', jsonb_build_object('items', p_old)), it ->> 'name');
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.stock_log_order(), core.stock_move(uuid, text, text, integer, uuid, integer),
  core.stock_note_edit(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.stock_move(uuid, text, text, integer, uuid, integer), core.stock_note_edit(uuid, jsonb),
  core.stock_of(jsonb, text) TO n3_app;

COMMIT;
