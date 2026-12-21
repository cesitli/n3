-- =============================================================================
-- 060 — Stok: depolar (sayfası olmayan stok yerleri) ve yerler arası transfer (020'nin devamı).
--
-- Stok yeri iki türlüdür:
--   sayfa  işletmenin sipariş alan sayfası (merkez, şube). Stoğu sayfanın sipariş ayarında durur
--          (attributes.order.items[].stock; müşteri o sayıya göre sipariş bırakır) — 020'deki gibi.
--   depo   müşteriye görünmeyen yer (ana depo, arka oda, araç). Stoğu core.depot_stock'ta durur; kalemleri
--          serbesttir (sayfada olmayan kalem de tutulabilir: ham madde, sarf).
-- Transfer bir yerden ötekine mal gönderir ve bir iştir, iki sonuçtan biriyle kapanır:
--   gönder    kaynağın stoğu hemen düşer (mal yolda), hareket: transfer_out
--   teslim al hedefin stoğu artar, hareket: transfer_in → "Teslim alındı"
--   geri al   teslimden önce mal kaynağa döner, hareket: transfer_back → "Geri alındı"
-- Sayfadan gönderilen adet bekleyen siparişlere ayrılanı aşamaz (müşteriye söz verilen mal gönderilmez).
-- Hedef sayfada olmayan kalem gönderilemez (müşteri sayfasına kalem bu yoldan eklenmez); depoya her kalem gider.
-- Hareket defteri yalnız eklenir (020): her hareket ya bir sayfaya ya bir depoya bağlıdır.
--
-- Çalıştırma (020'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/060_stock_transfers.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- --- Depolar ----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.stock_depots (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  name       text NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  note       text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  archived   boolean NOT NULL DEFAULT false,
  -- depoya gelen malin maliyeti hangi sayfanin gelir-gider defterine yazilir (023 defteri sayfa basinadir)
  book_listing uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, owner_id),
  FOREIGN KEY (book_listing, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE SET NULL (book_listing)
);
CREATE UNIQUE INDEX IF NOT EXISTS stock_depots_name_uq ON core.stock_depots (owner_id, lower(name)) WHERE NOT archived;

CREATE TABLE IF NOT EXISTS core.depot_stock (
  depot_id    uuid NOT NULL,
  owner_id    uuid NOT NULL,
  item        text NOT NULL CHECK (length(item) BETWEEN 1 AND 120),
  stock       integer NOT NULL DEFAULT 0 CHECK (stock BETWEEN 0 AND 1000000),
  min_stock   integer CHECK (min_stock IS NULL OR min_stock BETWEEN 0 AND 100000),
  supplier_id uuid,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (depot_id, item),
  FOREIGN KEY (depot_id, owner_id) REFERENCES core.stock_depots (id, owner_id) ON DELETE CASCADE,
  FOREIGN KEY (supplier_id, owner_id) REFERENCES core.suppliers (id, owner_id) ON DELETE SET NULL (supplier_id)
);

-- --- Transferler --------------------------------------------------------------
-- Yer: (kimlik, depo mu). Sayfa ise kimlik core.nodes, depo ise core.stock_depots kaydıdır (fonksiyon denetler).
CREATE TABLE IF NOT EXISTS core.stock_transfers (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  from_place uuid NOT NULL,
  from_depot boolean NOT NULL,
  to_place   uuid NOT NULL CHECK (to_place <> from_place),
  to_depot   boolean NOT NULL,
  items      jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 30),
  state      text NOT NULL DEFAULT 'sent' CHECK (state IN ('sent', 'received', 'cancelled')),
  note       text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  closed_at  timestamptz,
  CHECK ((state = 'sent') = (closed_at IS NULL))
);
CREATE INDEX IF NOT EXISTS stock_transfers_owner_idx ON core.stock_transfers (owner_id, created_at DESC);

-- --- Hareket defteri: depo hareketleri ve transfer türleri ----------------------
ALTER TABLE core.stock_moves ADD COLUMN IF NOT EXISTS depot_id uuid;
ALTER TABLE core.stock_moves ADD COLUMN IF NOT EXISTS transfer_id uuid;
ALTER TABLE core.stock_moves ALTER COLUMN listing_id DROP NOT NULL;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_moves_place_chk') THEN
    ALTER TABLE core.stock_moves ADD CONSTRAINT stock_moves_place_chk CHECK ((listing_id IS NULL) <> (depot_id IS NULL));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_moves_depot_fk') THEN
    ALTER TABLE core.stock_moves ADD CONSTRAINT stock_moves_depot_fk FOREIGN KEY (depot_id, owner_id)
      REFERENCES core.stock_depots (id, owner_id) ON DELETE CASCADE;
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS stock_moves_depot_idx ON core.stock_moves (depot_id, created_at DESC) WHERE depot_id IS NOT NULL;
ALTER TABLE core.stock_moves DROP CONSTRAINT IF EXISTS stock_moves_kind_check;
ALTER TABLE core.stock_moves ADD CONSTRAINT stock_moves_kind_check CHECK (kind IN
  ('order', 'order_cancel', 'restock', 'waste', 'count', 'edit', 'transfer_out', 'transfer_in', 'transfer_back'));

-- --- Erişim: okuma sahibine; depo adı ve ayarı sahibine; stok yalnız fonksiyonlarla değişir ---------------
ALTER TABLE core.stock_depots ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.stock_depots FORCE ROW LEVEL SECURITY;
ALTER TABLE core.depot_stock ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.depot_stock FORCE ROW LEVEL SECURITY;
ALTER TABLE core.stock_transfers ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.stock_transfers FORCE ROW LEVEL SECURITY;
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['stock_depots', 'depot_stock', 'stock_transfers'] LOOP
    EXECUTE format('DROP POLICY IF EXISTS %1$s_select ON core.%1$s', t);
    EXECUTE format('CREATE POLICY %1$s_select ON core.%1$s FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()))', t);
  END LOOP;
END $$;
DROP POLICY IF EXISTS stock_depots_insert ON core.stock_depots;
CREATE POLICY stock_depots_insert ON core.stock_depots FOR INSERT TO n3_app WITH CHECK (owner_id = (SELECT core.current_owner()));
DROP POLICY IF EXISTS stock_depots_update ON core.stock_depots;
CREATE POLICY stock_depots_update ON core.stock_depots FOR UPDATE TO n3_app
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
DROP POLICY IF EXISTS depot_stock_update ON core.depot_stock;
CREATE POLICY depot_stock_update ON core.depot_stock FOR UPDATE TO n3_app
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
GRANT SELECT, INSERT, UPDATE (name, note, archived, book_listing) ON core.stock_depots TO n3_app;
GRANT SELECT, UPDATE (min_stock, supplier_id, updated_at) ON core.depot_stock TO n3_app;   -- stok sütunu yalnız fonksiyonla
GRANT SELECT ON core.stock_transfers TO n3_app;
GRANT SELECT ON core.stock_depots, core.depot_stock, core.stock_transfers TO n3_worker;

-- Kalemin stoğunu yaz (sayfanın sipariş ayarındaki kalem listesi; sıra korunur).
CREATE OR REPLACE FUNCTION core.stock_items_with(p_attrs jsonb, p_item text, p_stock integer) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(jsonb_agg(CASE WHEN it ->> 'name' = p_item THEN jsonb_set(it, '{stock}', to_jsonb(p_stock)) ELSE it END
                            ORDER BY i), '[]')
    FROM jsonb_array_elements(coalesce(p_attrs #> '{order,items}', '[]')) WITH ORDINALITY x(it, i)
$$;

-- Bir yerin bir kalemine adet ekle/çıkar ve hareketi yaz (iç yardımcı; yalnız aşağıdaki fonksiyonlar çağırır).
-- p_set: verilirse stok bu sayıya ayarlanır (sayım), p_delta yok sayılır.
CREATE OR REPLACE FUNCTION core.stock_shift(p_owner uuid, p_place uuid, p_depot boolean, p_item text, p_delta integer,
                                            p_kind text, p_transfer uuid, p_set integer DEFAULT NULL,
                                            p_supplier uuid DEFAULT NULL, p_unit_cost integer DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_attrs jsonb;
  v_cur   integer;
  v_new   integer;
BEGIN
  IF p_depot THEN
    SELECT stock INTO v_cur FROM core.depot_stock WHERE depot_id = p_place AND item = p_item FOR UPDATE;
    IF NOT FOUND AND p_set IS NULL AND p_delta < 0 THEN
      RAISE EXCEPTION 'stok yetersiz: %', p_item USING ERRCODE = '23P01';
    END IF;
  ELSE
    SELECT n.attributes INTO v_attrs FROM core.nodes n WHERE n.id = p_place AND n.owner_id = p_owner;
    IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(v_attrs #> '{order,items}', '[]')) it WHERE it ->> 'name' = p_item) THEN
      RAISE EXCEPTION 'kalem bulunamadi: %', p_item USING ERRCODE = 'P0002';
    END IF;
    v_cur := core.stock_of(v_attrs, p_item);
    IF v_cur IS NULL AND p_set IS NULL AND p_delta < 0 THEN
      RAISE EXCEPTION 'once sayim gir' USING ERRCODE = '55000';
    END IF;
  END IF;
  v_new := coalesce(p_set, coalesce(v_cur, 0) + p_delta);
  IF v_new < 0 THEN
    RAISE EXCEPTION 'stok yetersiz: %', p_item USING ERRCODE = '23P01';
  END IF;
  IF v_new > 1000000 THEN
    RAISE EXCEPTION 'adet gecersiz' USING ERRCODE = '22023';
  END IF;
  -- sayfadan giden mal, bekleyen siparişlere ayrılanın altına inemez
  IF NOT p_depot AND p_kind = 'transfer_out' AND v_new < core.order_reserved(p_place, p_item) THEN
    RAISE EXCEPTION 'stok yetersiz: %', p_item USING ERRCODE = '23P01';
  END IF;
  IF p_depot THEN
    INSERT INTO core.depot_stock (depot_id, owner_id, item, stock) VALUES (p_place, p_owner, p_item, v_new)
    ON CONFLICT (depot_id, item) DO UPDATE SET stock = EXCLUDED.stock, updated_at = now();
  ELSE
    UPDATE core.nodes n SET attributes = jsonb_set(n.attributes, '{order,items}', core.stock_items_with(v_attrs, p_item, v_new))
     WHERE n.id = p_place;
  END IF;
  INSERT INTO core.stock_moves (owner_id, listing_id, depot_id, item, kind, delta, stock_after, transfer_id,
                                supplier_id, unit_cost_try, actor_id)
  VALUES (p_owner, CASE WHEN p_depot THEN NULL ELSE p_place END, CASE WHEN p_depot THEN p_place END, p_item, p_kind,
          v_new - coalesce(v_cur, 0), v_new, p_transfer, p_supplier, p_unit_cost, core.current_owner());
  RETURN v_new;
END $$;

-- Yer sahibin mi? Sayfa: sipariş alan listing; depo: arşivlenmemiş depo. Kaydı kilitler.
CREATE OR REPLACE FUNCTION core.stock_place_lock(p_owner uuid, p_place uuid, p_depot boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_depot THEN
    PERFORM 1 FROM core.stock_depots d WHERE d.id = p_place AND d.owner_id = p_owner AND NOT d.archived FOR UPDATE;
  ELSE
    PERFORM 1 FROM core.nodes n WHERE n.id = p_place AND n.owner_id = p_owner AND n.kind = 'listing'
       AND jsonb_typeof(n.attributes -> 'order') = 'object' FOR UPDATE;
  END IF;
  RETURN FOUND;
END $$;

-- Sahip: depoda hareket. restock (+p_qty), waste (−p_qty), count (stok = p_qty; kalem yoksa açar).
CREATE OR REPLACE FUNCTION core.depot_move(p_depot uuid, p_item text, p_kind text, p_qty integer,
                                           p_supplier uuid DEFAULT NULL, p_unit_cost integer DEFAULT NULL,
                                           OUT stock integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR NOT core.stock_place_lock(v_me, p_depot, true) THEN
    RAISE EXCEPTION 'depo bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_kind NOT IN ('restock', 'waste', 'count') OR p_qty IS NULL OR p_qty < 0 OR p_qty > 100000
     OR (p_kind <> 'count' AND p_qty = 0) OR length(coalesce(btrim(p_item), '')) NOT BETWEEN 1 AND 120 THEN
    RAISE EXCEPTION 'adet gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_supplier IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.suppliers s WHERE s.id = p_supplier AND s.owner_id = v_me) THEN
    RAISE EXCEPTION 'tedarikci bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_kind <> 'count' AND NOT EXISTS (SELECT 1 FROM core.depot_stock WHERE depot_id = p_depot AND item = btrim(p_item)) THEN
    IF p_kind = 'waste' THEN
      RAISE EXCEPTION 'stok yetersiz: %', btrim(p_item) USING ERRCODE = '23P01';
    END IF;
  END IF;
  stock := core.stock_shift(v_me, p_depot, true, btrim(p_item),
                            CASE p_kind WHEN 'restock' THEN p_qty WHEN 'waste' THEN -p_qty ELSE 0 END, p_kind, NULL,
                            CASE WHEN p_kind = 'count' THEN p_qty END, p_supplier,
                            CASE WHEN p_kind = 'restock' THEN p_unit_cost END);
END $$;

-- Gönder: p_items = [{"item": "...", "qty": 5}, ...]. Kaynağın stoğu hemen düşer; transferin kimliği döner.
CREATE OR REPLACE FUNCTION core.stock_transfer_send(p_from uuid, p_from_depot boolean, p_to uuid, p_to_depot boolean,
                                                    p_items jsonb, p_note text DEFAULT NULL) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_id   uuid;
  v_to   jsonb;
  v_it   jsonb;
BEGIN
  IF v_me IS NULL OR p_from = p_to THEN
    RAISE EXCEPTION 'yer gecersiz' USING ERRCODE = '22023';
  END IF;
  -- iki yer sabit sırayla kilitlenir (eşzamanlı karşılıklı transferde kilitlenme olmaz)
  IF p_from < p_to THEN
    IF NOT core.stock_place_lock(v_me, p_from, p_from_depot) OR NOT core.stock_place_lock(v_me, p_to, p_to_depot) THEN
      RAISE EXCEPTION 'yer bulunamadi' USING ERRCODE = 'P0002';
    END IF;
  ELSIF NOT core.stock_place_lock(v_me, p_to, p_to_depot) OR NOT core.stock_place_lock(v_me, p_from, p_from_depot) THEN
    RAISE EXCEPTION 'yer bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR jsonb_array_length(p_items) NOT BETWEEN 1 AND 30
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_items) it
                 WHERE jsonb_typeof(it -> 'qty') IS DISTINCT FROM 'number' OR (it ->> 'qty')::numeric <> floor((it ->> 'qty')::numeric)
                    OR (it ->> 'qty')::numeric NOT BETWEEN 1 AND 100000 OR length(coalesce(it ->> 'item', '')) NOT BETWEEN 1 AND 120)
     OR (SELECT count(DISTINCT it ->> 'item') FROM jsonb_array_elements(p_items) it) <> jsonb_array_length(p_items) THEN
    RAISE EXCEPTION 'adet gecersiz' USING ERRCODE = '22023';
  END IF;
  IF NOT p_to_depot THEN   -- müşteri sayfasına kalem bu yoldan eklenmez
    SELECT n.attributes INTO v_to FROM core.nodes n WHERE n.id = p_to;
    FOR v_it IN SELECT * FROM jsonb_array_elements(p_items) LOOP
      IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(v_to #> '{order,items}', '[]')) t WHERE t ->> 'name' = v_it ->> 'item') THEN
        RAISE EXCEPTION 'kalem hedefte yok: %', v_it ->> 'item' USING ERRCODE = 'P0002';
      END IF;
    END LOOP;
  END IF;
  INSERT INTO core.stock_transfers (owner_id, from_place, from_depot, to_place, to_depot, items, note)
  VALUES (v_me, p_from, p_from_depot, p_to, p_to_depot,
          (SELECT jsonb_agg(jsonb_build_object('item', it ->> 'item', 'qty', (it ->> 'qty')::int)) FROM jsonb_array_elements(p_items) it),
          nullif(btrim(p_note), ''))
  RETURNING id INTO v_id;
  FOR v_it IN SELECT * FROM jsonb_array_elements(p_items) LOOP
    PERFORM core.stock_shift(v_me, p_from, p_from_depot, v_it ->> 'item', -((v_it ->> 'qty')::int), 'transfer_out', v_id);
  END LOOP;
  RETURN v_id;
END $$;

-- Teslim al (hedefe ekler) ya da geri al (kaynağa döner). Yalnız yoldaki transfer.
CREATE OR REPLACE FUNCTION core.stock_transfer_close(p_id uuid, p_receive boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_t     core.stock_transfers;
  v_it    jsonb;
  v_at    uuid;
  v_depot boolean;
BEGIN
  SELECT * INTO v_t FROM core.stock_transfers WHERE id = p_id AND owner_id = v_me AND v_me IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'transfer bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_t.state <> 'sent' THEN
    RAISE EXCEPTION 'transfer kapanmis' USING ERRCODE = '55000';
  END IF;
  v_at := CASE WHEN p_receive THEN v_t.to_place ELSE v_t.from_place END;
  v_depot := CASE WHEN p_receive THEN v_t.to_depot ELSE v_t.from_depot END;
  IF NOT core.stock_place_lock(v_me, v_at, v_depot) THEN
    RAISE EXCEPTION 'yer bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  FOR v_it IN SELECT * FROM jsonb_array_elements(v_t.items) LOOP
    PERFORM core.stock_shift(v_me, v_at, v_depot, v_it ->> 'item', (v_it ->> 'qty')::int,
                             CASE WHEN p_receive THEN 'transfer_in' ELSE 'transfer_back' END, v_t.id);
  END LOOP;
  UPDATE core.stock_transfers SET state = CASE WHEN p_receive THEN 'received' ELSE 'cancelled' END, closed_at = now()
   WHERE id = p_id;
  RETURN CASE WHEN p_receive THEN 'received' ELSE 'cancelled' END;
END $$;

-- Mal alımının gideri (023): depo hareketinde deposunun defter sayfasına yazılır; sayfası yoksa yazılmaz.
CREATE OR REPLACE FUNCTION core.cash_from_stock() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_book uuid := NEW.listing_id;
BEGIN
  IF NEW.kind = 'restock' AND NEW.unit_cost_try > 0 AND NEW.delta > 0 THEN
    IF v_book IS NULL THEN
      SELECT d.book_listing INTO v_book FROM core.stock_depots d WHERE d.id = NEW.depot_id;
    END IF;
    IF v_book IS NOT NULL THEN
      PERFORM core.cash_outcome_put('stock', NEW.id, NEW.owner_id, v_book, 'expense',
        NEW.delta::bigint * NEW.unit_cost_try * 100, 'Mal alımı', NEW.delta || ' × ' || NEW.item,
        (NEW.created_at AT TIME ZONE 'Europe/Istanbul')::date);
    END IF;
  END IF;
  RETURN NEW;
END $$;

REVOKE ALL ON FUNCTION core.stock_shift(uuid, uuid, boolean, text, integer, text, uuid, integer, uuid, integer),
  core.stock_place_lock(uuid, uuid, boolean),
  core.depot_move(uuid, text, text, integer, uuid, integer),
  core.stock_transfer_send(uuid, boolean, uuid, boolean, jsonb, text), core.stock_transfer_close(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.depot_move(uuid, text, text, integer, uuid, integer),
  core.stock_transfer_send(uuid, boolean, uuid, boolean, jsonb, text), core.stock_transfer_close(uuid, boolean),
  core.stock_items_with(jsonb, text, integer) TO n3_app;

COMMIT;
