-- =============================================================================
-- 024 — İş emri: işletmenin üstlendiği bir işin kaydı, kalemleri, durumu ve müşteriyle mutabakatı.
--
-- Sektörden bağımsızdır: oto servis, terzi, tamirci, matbaa, ajans, kooperatif ... aynı yapıyı kullanır. İş
-- emri yalnız şunu bilir: ne yapılacak (başlık), kimin için (müşterinin adı/numarası; isteğe bağlı), kim yapacak
-- (ekipten biri; 011 resources), kalemler (ad, adet, birim fiyat: işletmenin yazdığı; model tahmin etmez),
-- teslim günü ve durum. Tür ya da sektöre göre alan yoktur.
--
-- Durum akışı (her geçiş core.work_order_events'e yazılır, yalnız eklenir):
--   open → in_progress | waiting | done | cancelled
--   in_progress → waiting | done | cancelled        waiting → in_progress | done | cancelled
--   done → delivered | in_progress (yeniden aç)       delivered, cancelled: kapanmış (sonuç)
--
-- Mutabakat: işletme müşteriye bir durum bağlantısı verir (tek bağlantı, SHA-256 özeti saklanır; platform
-- göndermez, işletme kendi cihazından paylaşır). Müşteri bağlantıda durumu ve kalemleri görür ve tutarı
-- onaylar; onay gördüğü tutara bağlıdır, kalemler sonra değişirse onay düşer ve olay olarak yazılır.
--
-- Sonuç: teslim edilen (delivered) iş, tutarı varsa gelir-gider defterine aday olur (023 core.cash_outcomes,
-- kaynak 'work_order'); iptal edilirse aday düşer. Defter kodu iş emrini bilmez.
--
-- Erişim: sahip; "workorder.read" (görür) / "workorder.write" (açar, günceller, durumu değiştirir) izinli
-- üye (016). Ekipte bir kişiye bağlı çalışan yalnız kendisine atanan işleri görür ve yürütür.
--
-- Çalıştırma (023'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/024_work_orders.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.work_orders (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id       uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme sahibi
  listing_id     uuid NOT NULL,
  no             integer NOT NULL CHECK (no > 0),                              -- sayfa başına sıra numarası
  title          text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  customer_name  text CHECK (customer_name IS NULL OR length(customer_name) BETWEEN 1 AND 60),
  customer_phone text CHECK (customer_phone IS NULL OR customer_phone ~ '^\+[1-9][0-9]{7,14}$'),
  resource_key   text CHECK (resource_key IS NULL OR resource_key ~ '^[a-z0-9_]{1,40}$'),   -- kim yapacak
  status         text NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open', 'in_progress', 'waiting', 'done', 'delivered', 'cancelled')),
  lines          jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(lines) = 'array' AND jsonb_array_length(lines) <= 50
                                                    AND pg_column_size(lines) < 16384),
  total_kurus    bigint NOT NULL DEFAULT 0 CHECK (total_kurus BETWEEN 0 AND 1000000000),
  due_on         date,
  note           text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 500),
  token_hash     bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),   -- müşteri bağlantısı
  approved_at    timestamptz,
  approved_kurus bigint,
  created_by     uuid,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  closed_at      timestamptz,
  UNIQUE (listing_id, no),
  CHECK ((approved_at IS NULL) = (approved_kurus IS NULL)),
  CHECK ((status IN ('delivered', 'cancelled')) = (closed_at IS NOT NULL)),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS work_orders_open_idx ON core.work_orders (listing_id, due_on NULLS LAST, no)
  WHERE status NOT IN ('delivered', 'cancelled');
CREATE INDEX IF NOT EXISTS work_orders_closed_idx ON core.work_orders (listing_id, closed_at DESC)
  WHERE status IN ('delivered', 'cancelled');

CREATE TABLE IF NOT EXISTS core.work_order_events (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  order_id   uuid NOT NULL REFERENCES core.work_orders(id) ON DELETE CASCADE,
  kind       text NOT NULL CHECK (kind IN ('created', 'status', 'changed', 'link', 'approved', 'approval_dropped')),
  payload    jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object' AND pg_column_size(payload) < 2048),
  actor_id   uuid,                                        -- NULL: müşteri (bağlantıdan)
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS work_order_events_idx ON core.work_order_events (order_id, created_at);
DROP TRIGGER IF EXISTS work_order_events_append_only ON core.work_order_events;
CREATE TRIGGER work_order_events_append_only BEFORE UPDATE ON core.work_order_events
  FOR EACH ROW EXECUTE FUNCTION core.forbid_update();   -- 020

DROP TRIGGER IF EXISTS work_orders_touch ON core.work_orders;
CREATE TRIGGER work_orders_touch BEFORE UPDATE ON core.work_orders
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

ALTER TABLE core.work_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.work_orders FORCE ROW LEVEL SECURITY;
ALTER TABLE core.work_order_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.work_order_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS work_orders_select ON core.work_orders;
CREATE POLICY work_orders_select ON core.work_orders FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
DROP POLICY IF EXISTS work_order_events_select ON core.work_order_events;
CREATE POLICY work_order_events_select ON core.work_order_events FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.work_orders, core.work_order_events TO n3_app, n3_worker;   -- yazma yalnız fonksiyonlarla

-- Erişim: sahip ya da izinli üye; ekipte bir kişiye bağlı üye yalnız o kişinin işlerini (res).
CREATE OR REPLACE FUNCTION core.wo_scope(p_listing uuid, p_perm text, OUT owner uuid, OUT res text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  owner := core.listing_access(p_listing, p_perm);   -- 023: izin yoksa hata
  IF owner <> core.current_owner() THEN
    SELECT m.resource_key INTO res FROM core.members m
     WHERE m.listing_id = p_listing AND m.member_id = core.current_owner() AND m.status = 'active';
  END IF;
END $$;

-- Kalemler: [{"name": "...", "qty": 1.5, "unit_kurus": 12000}] → temizlenmiş kalemler ve toplam.
-- Fiyat işletmenin yazdığıdır; boş birim fiyat 0 (ücretsiz ya da sonra yazılacak).
CREATE OR REPLACE FUNCTION core.wo_lines(p_lines jsonb, OUT lines jsonb, OUT total bigint)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  it jsonb;
  q  numeric;
  u  bigint;
BEGIN
  lines := '[]'; total := 0;
  IF p_lines IS NULL OR jsonb_typeof(p_lines) <> 'array' OR jsonb_array_length(p_lines) > 50 THEN
    RAISE EXCEPTION 'kalemler gecersiz' USING ERRCODE = '22023';
  END IF;
  FOR it IN SELECT * FROM jsonb_array_elements(p_lines) LOOP
    IF jsonb_typeof(it -> 'name') <> 'string' OR length(btrim(it ->> 'name')) NOT BETWEEN 1 AND 80
       OR jsonb_typeof(it -> 'qty') <> 'number' OR jsonb_typeof(coalesce(it -> 'unit_kurus', '0')) <> 'number' THEN
      RAISE EXCEPTION 'kalemler gecersiz' USING ERRCODE = '22023';
    END IF;
    q := (it ->> 'qty')::numeric;
    u := coalesce((it ->> 'unit_kurus')::numeric, 0)::bigint;
    IF q <= 0 OR q > 10000 OR scale(q) > 2 OR u < 0 OR u > 100000000 OR (it ->> 'unit_kurus')::numeric <> u THEN
      RAISE EXCEPTION 'kalemler gecersiz' USING ERRCODE = '22023';
    END IF;
    lines := lines || jsonb_build_object('name', btrim(it ->> 'name'), 'qty', q, 'unit_kurus', u);
    total := total + round(q * u)::bigint;
  END LOOP;
  IF total > 1000000000 THEN
    RAISE EXCEPTION 'kalemler gecersiz' USING ERRCODE = '22023';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION core.wo_check_res(p_listing uuid, p_res text) RETURNS void
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_res IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM core.nodes n, jsonb_array_elements(coalesce(n.attributes #> '{booking,resources}', '[]')) r
        WHERE n.id = p_listing AND r ->> 'key' = p_res) THEN
    RAISE EXCEPTION 'ekipte bu kisi yok' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Aç (sahip ya da workorder.write). Kişiye bağlı çalışan yalnız kendisine açar.
CREATE OR REPLACE FUNCTION core.wo_create(p_listing uuid, p_title text, p_customer_name text, p_customer_phone text,
                                          p_resource text, p_lines jsonb, p_due date, p_note text,
                                          OUT id uuid, OUT no integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
  v_res   text;
  l       record;
BEGIN
  SELECT x.owner, x.res INTO v_owner, v_res FROM core.wo_scope(p_listing, 'workorder.write') x;
  IF v_res IS NOT NULL THEN
    p_resource := v_res;
  END IF;
  PERFORM core.wo_check_res(p_listing, p_resource);
  SELECT * INTO l FROM core.wo_lines(coalesce(p_lines, '[]'));
  IF p_due IS NOT NULL AND (p_due < (now() AT TIME ZONE 'Europe/Istanbul')::date - 1
                            OR p_due > (now() AT TIME ZONE 'Europe/Istanbul')::date + 366) THEN
    RAISE EXCEPTION 'tarih gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('wo:' || p_listing::text, 0));
  IF (SELECT count(*) FROM core.work_orders w WHERE w.listing_id = p_listing
         AND w.status NOT IN ('delivered', 'cancelled')) >= 500 THEN
    RAISE EXCEPTION 'acik is emri siniri' USING ERRCODE = '54000';
  END IF;
  SELECT coalesce(max(w.no), 0) + 1 INTO no FROM core.work_orders w WHERE w.listing_id = p_listing;
  INSERT INTO core.work_orders (owner_id, listing_id, no, title, customer_name, customer_phone, resource_key, lines,
                                total_kurus, due_on, note, created_by)
  VALUES (v_owner, p_listing, no, btrim(p_title), nullif(btrim(p_customer_name), ''), p_customer_phone, p_resource,
          l.lines, l.total, p_due, nullif(btrim(p_note), ''), core.current_owner())
  RETURNING work_orders.id INTO id;
  INSERT INTO core.work_order_events (owner_id, order_id, kind, payload, actor_id)
  VALUES (v_owner, id, 'created', jsonb_build_object('total_kurus', l.total), core.current_owner());
END $$;

-- Erişilebilen iş emri satırı (kilitli). İzin yoksa ya da kişiye bağlı üyenin işi değilse "bulunamadı".
CREATE OR REPLACE FUNCTION core.wo_row(p_id uuid, p_perm text) RETURNS core.work_orders
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w     core.work_orders%ROWTYPE;
  v_res text;
BEGIN
  SELECT * INTO w FROM core.work_orders x WHERE x.id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is emri bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  BEGIN
    SELECT x.res INTO v_res FROM core.wo_scope(w.listing_id, p_perm) x;
  EXCEPTION WHEN insufficient_privilege OR no_data_found THEN
    RAISE EXCEPTION 'is emri bulunamadi' USING ERRCODE = 'P0002';
  END;
  IF v_res IS NOT NULL AND w.resource_key IS DISTINCT FROM v_res THEN
    RAISE EXCEPTION 'is emri bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  RETURN w;
END $$;

-- Güncelle (kapanmamış işte). Toplam onaylanandan farklı olursa müşteri onayı düşer.
CREATE OR REPLACE FUNCTION core.wo_update(p_id uuid, p_title text, p_customer_name text, p_customer_phone text,
                                          p_resource text, p_lines jsonb, p_due date, p_note text) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w     core.work_orders%ROWTYPE := core.wo_row(p_id, 'workorder.write');
  v_res text;
  l     record;
  v_drop boolean;
BEGIN
  IF w.status IN ('delivered', 'cancelled') THEN
    RAISE EXCEPTION 'kapanmis is degistirilemez' USING ERRCODE = '55000';
  END IF;
  SELECT x.res INTO v_res FROM core.wo_scope(w.listing_id, 'workorder.write') x;
  IF v_res IS NOT NULL THEN
    p_resource := v_res;
  END IF;
  PERFORM core.wo_check_res(w.listing_id, p_resource);
  SELECT * INTO l FROM core.wo_lines(coalesce(p_lines, '[]'));
  v_drop := w.approved_at IS NOT NULL AND w.approved_kurus <> l.total;
  UPDATE core.work_orders x
     SET title = btrim(p_title), customer_name = nullif(btrim(p_customer_name), ''), customer_phone = p_customer_phone,
         resource_key = p_resource, lines = l.lines, total_kurus = l.total, due_on = p_due, note = nullif(btrim(p_note), ''),
         approved_at = CASE WHEN v_drop THEN NULL ELSE x.approved_at END,
         approved_kurus = CASE WHEN v_drop THEN NULL ELSE x.approved_kurus END
   WHERE x.id = p_id;
  INSERT INTO core.work_order_events (owner_id, order_id, kind, payload, actor_id)
  VALUES (w.owner_id, p_id, 'changed', jsonb_build_object('total_kurus', l.total), core.current_owner());
  IF v_drop THEN
    INSERT INTO core.work_order_events (owner_id, order_id, kind, payload, actor_id)
    VALUES (w.owner_id, p_id, 'approval_dropped', jsonb_build_object('approved_kurus', w.approved_kurus, 'total_kurus', l.total),
            core.current_owner());
  END IF;
  RETURN l.total;
END $$;

-- Durum geçişi. Teslim edilen iş tutarı varsa deftere aday olur (023); iptal adayı düşürür.
CREATE OR REPLACE FUNCTION core.wo_set_status(p_id uuid, p_status text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w core.work_orders%ROWTYPE := core.wo_row(p_id, 'workorder.write');
  v_ok boolean;
BEGIN
  v_ok := CASE w.status
    WHEN 'open'        THEN p_status IN ('in_progress', 'waiting', 'done', 'cancelled')
    WHEN 'in_progress' THEN p_status IN ('waiting', 'done', 'cancelled')
    WHEN 'waiting'     THEN p_status IN ('in_progress', 'done', 'cancelled')
    WHEN 'done'        THEN p_status IN ('delivered', 'in_progress')
    ELSE false END;
  IF NOT v_ok THEN
    RAISE EXCEPTION 'bu durumdan gecilemez: % -> %', w.status, p_status USING ERRCODE = '55000';
  END IF;
  UPDATE core.work_orders x SET status = p_status,
         closed_at = CASE WHEN p_status IN ('delivered', 'cancelled') THEN now() END
   WHERE x.id = p_id;
  INSERT INTO core.work_order_events (owner_id, order_id, kind, payload, actor_id)
  VALUES (w.owner_id, p_id, 'status', jsonb_build_object('from', w.status, 'to', p_status), core.current_owner());
  IF p_status = 'delivered' THEN
    PERFORM core.cash_outcome_put('work_order', w.id, w.owner_id, w.listing_id, 'income', w.total_kurus, 'İş emri',
      '#' || w.no || ' ' || w.title, (now() AT TIME ZONE 'Europe/Istanbul')::date);
  ELSIF p_status = 'cancelled' THEN
    PERFORM core.cash_outcome_void('work_order', w.id);
  END IF;
  RETURN p_status;
END $$;

-- Müşteri bağlantısı: yeni bağlantı eskisini geçersiz kılar. Uygulama token'ı üretir, yalnız özetini verir.
CREATE OR REPLACE FUNCTION core.wo_link(p_id uuid, p_token_hash bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE w core.work_orders%ROWTYPE := core.wo_row(p_id, 'workorder.write');
BEGIN
  IF w.status = 'cancelled' THEN
    RAISE EXCEPTION 'kapanmis is' USING ERRCODE = '55000';
  END IF;
  UPDATE core.work_orders x SET token_hash = p_token_hash WHERE x.id = p_id;
  INSERT INTO core.work_order_events (owner_id, order_id, kind, actor_id) VALUES (w.owner_id, p_id, 'link', core.current_owner());
END $$;

-- Liste (sahip ve izinli üye; kişiye bağlı üye yalnız kendisinin). p_open: açıklar ya da son 60 günün kapanmışları.
CREATE OR REPLACE FUNCTION core.wo_list(p_listing uuid, p_open boolean DEFAULT true, p_limit integer DEFAULT 200)
RETURNS SETOF core.work_orders
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
  v_res   text;
BEGIN
  SELECT x.owner, x.res INTO v_owner, v_res FROM core.wo_scope(p_listing, 'workorder.read') x;
  RETURN QUERY SELECT w.* FROM core.work_orders w
   WHERE w.listing_id = p_listing AND w.owner_id = v_owner AND (v_res IS NULL OR w.resource_key = v_res)
     AND CASE WHEN p_open THEN w.status NOT IN ('delivered', 'cancelled')
              ELSE w.status IN ('delivered', 'cancelled') AND w.closed_at > now() - interval '60 days' END
   ORDER BY CASE WHEN p_open THEN w.due_on END NULLS LAST, CASE WHEN p_open THEN w.no END,
            w.closed_at DESC NULLS LAST
   LIMIT greatest(1, least(p_limit, 500));
END $$;

CREATE OR REPLACE FUNCTION core.wo_get(p_id uuid) RETURNS core.work_orders
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  RETURN core.wo_row(p_id, 'workorder.read');
END $$;

CREATE OR REPLACE FUNCTION core.wo_history(p_id uuid)
RETURNS TABLE (kind text, payload jsonb, by_customer boolean, created_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE w core.work_orders%ROWTYPE := core.wo_row(p_id, 'workorder.read');
BEGIN
  RETURN QUERY SELECT e.kind, e.payload, e.actor_id IS NULL, e.created_at FROM core.work_order_events e
   WHERE e.order_id = w.id ORDER BY e.created_at LIMIT 200;
END $$;

-- --- Müşteri (bağlantıyla; oturum gerekmez) -----------------------------------------------------------
-- Görür: işletmenin adı, iş no, başlık, durum, kalemler, toplam, teslim günü, onay. Müşterinin numarası,
-- ekipten kimin yaptığı ve iç not görünmez.
CREATE OR REPLACE FUNCTION core.wo_peek(p_token_hash bytea)
RETURNS TABLE (business text, no integer, title text, status text, lines jsonb, total_kurus bigint, due_on date,
               approved_at timestamptz, approved_kurus bigint, updated_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, w.no, w.title, w.status, w.lines, w.total_kurus, w.due_on, w.approved_at, w.approved_kurus, w.updated_at
    FROM core.work_orders w JOIN core.nodes n ON n.id = w.listing_id
   WHERE w.token_hash = p_token_hash AND p_token_hash IS NOT NULL
     AND (w.closed_at IS NULL OR w.closed_at > now() - interval '30 days')
$$;

-- Müşteri onayı: gördüğü tutara bağlı (tutar o arada değiştiyse reddedilir, sayfa yenilenir).
CREATE OR REPLACE FUNCTION core.wo_approve(p_token_hash bytea, p_seen_kurus bigint) RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE w core.work_orders%ROWTYPE;
BEGIN
  SELECT * INTO w FROM core.work_orders x WHERE x.token_hash = p_token_hash AND p_token_hash IS NOT NULL FOR UPDATE;
  IF NOT FOUND OR w.status IN ('delivered', 'cancelled') THEN
    RAISE EXCEPTION 'is emri bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF w.total_kurus <> p_seen_kurus THEN
    RAISE EXCEPTION 'tutar degisti' USING ERRCODE = '40001';
  END IF;
  IF w.approved_at IS NOT NULL THEN
    RETURN w.approved_at;
  END IF;
  UPDATE core.work_orders x SET approved_at = now(), approved_kurus = w.total_kurus WHERE x.id = w.id;
  INSERT INTO core.work_order_events (owner_id, order_id, kind, payload, actor_id)
  VALUES (w.owner_id, w.id, 'approved', jsonb_build_object('total_kurus', w.total_kurus), NULL);
  RETURN now();
END $$;

REVOKE ALL ON FUNCTION core.wo_scope(uuid, text), core.wo_check_res(uuid, text), core.wo_row(uuid, text),
  core.wo_create(uuid, text, text, text, text, jsonb, date, text), core.wo_update(uuid, text, text, text, text, jsonb, date, text),
  core.wo_set_status(uuid, text), core.wo_link(uuid, bytea), core.wo_list(uuid, boolean, integer), core.wo_get(uuid),
  core.wo_history(uuid), core.wo_peek(bytea), core.wo_approve(bytea, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.wo_create(uuid, text, text, text, text, jsonb, date, text),
  core.wo_update(uuid, text, text, text, text, jsonb, date, text), core.wo_set_status(uuid, text), core.wo_link(uuid, bytea),
  core.wo_list(uuid, boolean, integer), core.wo_get(uuid), core.wo_history(uuid), core.wo_peek(bytea),
  core.wo_approve(bytea, bigint), core.wo_lines(jsonb) TO n3_app;

COMMIT;
