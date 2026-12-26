-- =============================================================================
-- 114 — Sohbetten ve ilandan kartla satın alma: satıcı bilgisi, işlem ödemesi, kargo takibi, cayma ve iade
-- (Anayasa 7.21, 8.7 e, 13.16 d; v1.42).
--
-- * core.deal_payments: bir işlemin kartla ödemesi. Ödeme adımı ürüne ya da siparişe özel değildir: neyin ödendiği
--   (ref_kind, ref_id) yazılır, sonucu core.deal_apply işler. Bugün tek ref_kind 'order' (012); kapora, kiralama ve
--   hizmet aynı tabloya yeni bir ref_kind ile girer. Kredi ödemelerinden (055 core.payments) ayrıdır: kredi doğurmaz,
--   deftere yazılmaz.
-- * Sonucu yalnız ödeme kuruluşunun doğrulanmış bildirimi yazar (n3_payments). Ödeme geçince sipariş kendiliğinden
--   kesinleşir ve satıcıya o an haber gider; ödenmemiş sipariş satıcıda görünmez, 35 dakika adet tutar.
-- * İptalde, iadede ve karşılanamayan siparişte para aynı karta döner: durum değişince iade işi kendiliğinden açılır,
--   ödeme işçisi (python -m app.credit.worker) kuruluşa gönderir.
-- * core.sellers: hesabın satıcı bilgisi. `live` güven yöneticisinin doğruladığı, yürürlükteki bilgidir; `draft` onay
--   bekleyen değişikliktir, o arada eskisi yürürlükte kalır. (E-ticaret aracı hizmet sağlayıcı yönetmeliği md. 6: tanıtıcı
--   bilgisi doğrulanmayan satıcıya aracılık edilmez.)
-- * İlanın attributes.order ayarı 012'deki gibidir; ürün ilanında ayrıca "terms" vardır: {"ship_days": 3, "exempt": "custom"}.
--   "terms" taşıyan ilan yalnız kartla satılır. İşletme sayfası (terms yok) 012'deki gibi istek alır.
-- * shop_orders.terms: alıcının satın alırken gördüğü satıcı ve koşullar (sonradan değişmez).
--   shop_orders.shipment: {"carrier","no","at"}. Kargoya verilen siparişi alıcı iptal edemez, iade eder.
--   shop_orders.return_req: alıcının cayma ya da iade bildirimi. {"kind","note","at","rejected_at","why"}
-- * Cayma 14 gündür. İstisnaları veridir: sahipsiz kind='return_exempt' düğümü, {"label", "withdraw"}.
-- * Adres: ödenen siparişin adresi işlem kaydıyla birlikte saklanır (6563 md. 11: 10 yıl). Ödenmeden ya da onaylanmadan
--   biten isteğin adresi eskisi gibi hemen silinir.
--
-- Çalıştırma (113'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/114_seller_orders.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
SELECT NULL, 'return_exempt', v.k, 'public', 'active', 'seed', v.a::jsonb
  FROM (VALUES ('custom', '{"label": "Kişiye özel hazırlanıyor", "withdraw": false, "sort": 1}'),
               ('fresh',  '{"label": "Çabuk bozulur ya da son kullanma tarihi geçebilir", "withdraw": false, "sort": 2}'),
               ('sealed', '{"label": "Ambalajı açılınca sağlık ve hijyen nedeniyle geri alınmaz", "withdraw": true, "sort": 3}')) v(k, a)
ON CONFLICT (kind, name) WHERE owner_id IS NULL
DO UPDATE SET attributes = EXCLUDED.attributes, updated_at = now();

-- ---------------------------------------------------------------------------
-- 1. Satıcı bilgisi
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.sellers (
  owner_id     uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  live         jsonb CHECK (live IS NULL OR jsonb_typeof(live) = 'object'),
  draft        jsonb CHECK (draft IS NULL OR jsonb_typeof(draft) = 'object'),
  status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'rejected', 'revoked')),
  reason       text CHECK (length(reason) <= 300),
  submitted_at timestamptz NOT NULL DEFAULT now(),
  decided_at   timestamptz,
  decided_by   uuid,
  updated_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (status <> 'active' OR live IS NOT NULL),
  CHECK (status <> 'pending' OR draft IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS sellers_pending_idx ON core.sellers (submitted_at) WHERE status = 'pending';
ALTER TABLE core.sellers ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.sellers FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS sellers_select ON core.sellers;
CREATE POLICY sellers_select ON core.sellers FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.sellers FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT ON core.sellers TO n3_app;

CREATE OR REPLACE FUNCTION core.seller_save(p jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  s     core.sellers%ROWTYPE;
  v     jsonb;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR core.has_hidden_chars(p::text)
     OR length(coalesce(p ->> 'title', '')) NOT BETWEEN 3 AND 160
     OR length(coalesce(p ->> 'tax_office', '')) NOT BETWEEN 2 AND 60
     OR NOT core.vkn_ok(p ->> 'tax_no')
     OR coalesce(p ->> 'phone', '') !~ '^\+90[0-9]{10}$'
     OR length(coalesce(p ->> 'address', '')) NOT BETWEEN 10 AND 300
     OR length(coalesce(p ->> 'city', '')) NOT BETWEEN 2 AND 40
     OR length(coalesce(p ->> 'district', '')) NOT BETWEEN 2 AND 60 THEN
    RAISE EXCEPTION 'gecersiz satici bilgisi' USING ERRCODE = '22023';
  END IF;
  v := jsonb_strip_nulls(jsonb_build_object('title', p -> 'title', 'tax_office', p -> 'tax_office', 'tax_no', p -> 'tax_no',
         'phone', p -> 'phone', 'address', p -> 'address', 'city', p -> 'city', 'district', p -> 'district'));
  SELECT * INTO s FROM core.sellers WHERE owner_id = v_me FOR UPDATE;
  IF s.live = v THEN      -- eski bilgisine döndü: yeniden doğrulama gerekmez
    UPDATE core.sellers SET draft = NULL, status = 'active', reason = NULL, updated_at = now() WHERE owner_id = v_me;
    RETURN 'active';
  END IF;
  INSERT INTO core.sellers (owner_id, draft) VALUES (v_me, v)
  ON CONFLICT (owner_id) DO UPDATE SET draft = v, status = 'pending', reason = NULL, submitted_at = now(), updated_at = now();
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, 'user', coalesce(core.current_actor(), v_me), 'app', 'inbound', 'seller_submitted', '{}');
  RETURN 'pending';
END $$;

-- Alıcının ödemeden önce gördüğü satıcı bilgisi. Yalnız satışa açık, yayındaki ilan için.
CREATE OR REPLACE FUNCTION core.seller_public(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT s.live FROM core.nodes l JOIN core.sellers s ON s.owner_id = l.owner_id
   WHERE l.id = p_listing AND l.kind = 'listing' AND l.visibility = 'public' AND l.status = 'active'
     AND l.attributes #> '{order,terms}' IS NOT NULL AND (l.attributes ->> 'expires_at')::timestamptz > now()
$$;

-- Yönetim: bekleyenler önce, sonra doğrulanmışlar. same_tax: aynı vergi numarasını kullanan başka hesap sayısı.
CREATE OR REPLACE FUNCTION core.admin_sellers(p_limit integer DEFAULT 50)
RETURNS TABLE (owner_id uuid, status text, live jsonb, draft jsonb, submitted_at timestamptz, same_tax bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT s.owner_id, s.status, s.live, s.draft, s.submitted_at,
         (SELECT count(*) FROM core.sellers o WHERE o.owner_id <> s.owner_id
             AND coalesce(s.draft, s.live) ->> 'tax_no' IN (o.live ->> 'tax_no', o.draft ->> 'tax_no'))
    FROM core.sellers s WHERE s.status = 'pending' OR s.live IS NOT NULL
   ORDER BY (s.status = 'pending') DESC, s.submitted_at LIMIT least(greatest(p_limit, 1), 200);
END $$;

CREATE OR REPLACE FUNCTION core.admin_seller_decide(p_owner uuid, p_action text, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  s    core.sellers%ROWTYPE;
  v_st text;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO s FROM core.sellers WHERE owner_id = p_owner FOR UPDATE;
  IF NOT FOUND OR NOT ((p_action IN ('accept', 'reject') AND s.status = 'pending') OR (p_action = 'revoke' AND s.live IS NOT NULL)) THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_st := CASE p_action WHEN 'accept' THEN 'active' WHEN 'reject' THEN 'rejected' ELSE 'revoked' END;
  UPDATE core.sellers
     SET live = CASE p_action WHEN 'accept' THEN s.draft WHEN 'reject' THEN s.live END,
         draft = CASE p_action WHEN 'accept' THEN NULL WHEN 'reject' THEN s.draft ELSE coalesce(s.draft, s.live) END,
         status = v_st, reason = btrim(p_reason), decided_at = now(), decided_by = v_me, updated_at = now()
   WHERE owner_id = p_owner;
  -- Kayda kişisel bilgi yazılmaz: kim, ne karar verdi, neden
  PERFORM core.admin_write_log(v_me, 'seller.' || p_action, 'seller', p_owner, btrim(p_reason), '{}'::jsonb);
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (p_owner, 'system', 'app', 'internal', 'seller_' || v_st, jsonb_build_object('reason', btrim(p_reason)));
  RETURN v_st;
END $$;

-- ---------------------------------------------------------------------------
-- 2. Sipariş: satıcı ve koşullar
-- ---------------------------------------------------------------------------
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS terms jsonb;
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS shipment jsonb;
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS return_req jsonb;
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS owner_intent_id uuid;   -- satıcının işi: ilan yeniden yayınlanınca adresi değişir
ALTER TABLE core.shop_orders DROP CONSTRAINT IF EXISTS shop_orders_status_check;
ALTER TABLE core.shop_orders ADD CONSTRAINT shop_orders_status_check
  CHECK (status IN ('pending', 'accepted', 'declined', 'cancelled', 'fulfilled', 'returned'));
CREATE INDEX IF NOT EXISTS shop_orders_owner_intent_idx ON core.shop_orders (owner_intent_id) WHERE owner_intent_id IS NOT NULL;

CREATE OR REPLACE FUNCTION core.order_terms_fill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_terms jsonb;
  v_live  jsonb;
  v_ex    jsonb;
BEGIN
  SELECT attributes #> '{order,terms}' INTO v_terms FROM core.nodes WHERE id = NEW.listing_id;
  SELECT live INTO v_live FROM core.sellers WHERE owner_id = NEW.owner_id;
  SELECT id INTO NEW.owner_intent_id FROM core.intents
   WHERE owner_id = NEW.owner_id AND constraints ->> 'listing_id' = NEW.listing_id::text ORDER BY updated_at DESC LIMIT 1;
  IF v_terms IS NULL THEN          -- işletme sayfası: sipariş isteği 012'deki gibi
    RETURN NEW;
  END IF;
  IF v_live IS NULL THEN
    RAISE EXCEPTION 'satici dogrulanmadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes INTO v_ex FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'return_exempt' AND name = v_terms ->> 'exempt' AND status = 'active';
  NEW.terms := v_live || jsonb_strip_nulls(jsonb_build_object('ship_days', v_terms -> 'ship_days', 'exempt', v_ex -> 'label',
                 'return_days', CASE WHEN v_ex IS NULL OR (v_ex ->> 'withdraw')::boolean THEN 14 END));
  NEW.hold_until := now() + interval '35 minutes';      -- ödeme formunun süresi (30 dk) ve bildirimin payı
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_terms ON core.shop_orders;
CREATE TRIGGER shop_orders_terms BEFORE INSERT ON core.shop_orders FOR EACH ROW EXECUTE FUNCTION core.order_terms_fill();

-- Alıcının seçenekleri (beden, renk): sipariş isteğiyle aynı işlemde, seçenekler ilandan denetlenmiş olarak yazılır.
CREATE OR REPLACE FUNCTION core.order_choice_set(p_order uuid, p_choice jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF jsonb_typeof(p_choice) IS DISTINCT FROM 'array' OR jsonb_array_length(p_choice) > 6 OR pg_column_size(p_choice) > 2048
     OR core.has_hidden_chars(p_choice::text) THEN
    RAISE EXCEPTION 'gecersiz secim' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET terms = coalesce(terms, '{}') || jsonb_build_object('choice', p_choice)
   WHERE id = p_order AND customer_id = core.current_owner() AND status = 'pending';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Taraflara haber: olay kaydı ve bildirim işi. Yükte kişisel bilgi yoktur.
CREATE OR REPLACE FUNCTION core.order_tell(p_to uuid, p_from uuid, p_kind text, p_order uuid, p_more jsonb DEFAULT '{}') RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_to, 'user', p_from, 'platform', 'inbound', p_kind, jsonb_build_object('order_id', p_order) || p_more);
  INSERT INTO core.jobs (owner_id, job_type, payload) VALUES (p_to, 'notify_owner', jsonb_build_object('order_id', p_order));
$$;

-- Müşteri: sipariş isteği (012'deki gibi; yalnız kartla satılan ilanda satıcıya ödemeden önce haber gitmez). p_items = [{"name": "...", "qty": 2}, ...]; p_delivery = pickup | delivery | cargo.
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

  IF v_cfg ? 'terms' THEN      -- kartla satılan: satıcı ödeme geçince haber alır (deal_apply)
    RETURN v_id;
  END IF;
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

-- ---------------------------------------------------------------------------
-- 3. İşlemin kartla ödemesi
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.deal_payments (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id     uuid NOT NULL REFERENCES core.nodes(id),          -- ödeyen; yasal saklama: CASCADE yok
  payee_id     uuid NOT NULL REFERENCES core.nodes(id),          -- satan
  ref_kind     text NOT NULL CHECK (ref_kind ~ '^[a-z][a-z0-9_]{1,39}$'),
  ref_id       uuid NOT NULL,
  psp          text NOT NULL CHECK (psp ~ '^[a-z][a-z0-9_]{1,19}$'),
  merchant_oid text NOT NULL UNIQUE CHECK (merchant_oid ~ '^[A-Za-z0-9]{8,64}$'),
  amount_kurus integer NOT NULL CHECK (amount_kurus > 0),
  currency     text NOT NULL DEFAULT 'TRY' CHECK (currency = 'TRY'),
  status       text NOT NULL DEFAULT 'created'
               CHECK (status IN ('created', 'paid', 'failed', 'expired', 'review', 'refunding', 'refunded')),
  psp_ref      text CHECK (length(psp_ref) BETWEEN 1 AND 200),
  paid_kurus   integer CHECK (paid_kurus >= 0),
  failure      text CHECK (length(failure) <= 300),
  refund_ref   text CHECK (length(refund_ref) <= 200),
  expires_at   timestamptz NOT NULL,
  paid_at      timestamptz,
  refunded_at  timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (owner_id <> payee_id),
  CHECK (status NOT IN ('paid', 'refunding', 'refunded') OR (paid_at IS NOT NULL AND paid_kurus = amount_kurus))
);
CREATE INDEX IF NOT EXISTS deal_payments_ref_idx ON core.deal_payments (ref_kind, ref_id);
CREATE INDEX IF NOT EXISTS deal_payments_owner_idx ON core.deal_payments (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS deal_payments_open_idx ON core.deal_payments (created_at) WHERE status IN ('created', 'expired');
DROP TRIGGER IF EXISTS deal_payments_touch ON core.deal_payments;
CREATE TRIGGER deal_payments_touch BEFORE UPDATE ON core.deal_payments FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.deal_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.deal_payments FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS deal_payments_select ON core.deal_payments;
CREATE POLICY deal_payments_select ON core.deal_payments FOR SELECT TO n3_app
  USING (owner_id = (SELECT core.current_owner()) OR payee_id = (SELECT core.current_owner()));
REVOKE ALL ON core.deal_payments FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT ON core.deal_payments TO n3_app;

-- Ödeyen: yarım bıraktığı eski satın alma adet tutmasın. Eskisinin ödemesi sonradan gelirse para karta döner (deal_apply).
CREATE OR REPLACE FUNCTION core.order_unpaid_drop(p_listing uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.shop_orders SET status = 'cancelled', decided_at = now()
   WHERE listing_id = p_listing AND customer_id = core.current_owner() AND status = 'pending' AND terms ? 'ship_days'
$$;

-- Ödeyen: ödeme kaydı. Tutar istemciden alınmaz, işlemin kendi kaydından okunur.
CREATE OR REPLACE FUNCTION core.deal_start(p_psp text, p_merchant_oid text, p_ref_kind text, p_ref uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  o       core.shop_orders%ROWTYPE;
BEGIN
  IF p_ref_kind = 'order' THEN
    SELECT * INTO o FROM core.shop_orders WHERE id = p_ref AND customer_id = v_me AND v_me IS NOT NULL AND terms ? 'ship_days' FOR UPDATE;
  END IF;
  IF o.id IS NULL THEN
    RAISE EXCEPTION 'odenecek islem bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status <> 'pending' OR o.hold_until < now() OR coalesce(o.total_try, 0) NOT BETWEEN 1 AND 20000000 THEN
    RAISE EXCEPTION 'islem odenemez' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.deal_payments (owner_id, payee_id, ref_kind, ref_id, psp, merchant_oid, amount_kurus, expires_at)
  VALUES (v_me, o.owner_id, p_ref_kind, p_ref, p_psp, p_merchant_oid, o.total_try * 100, o.hold_until);
  RETURN o.total_try * 100;
END $$;

-- İade işi: aynı ödeme, aynı kart, tamamı. Para hareketi olduğu için yalnız bu fonksiyon açar, işi ödeme işçisi yapar.
CREATE OR REPLACE FUNCTION core.deal_refund(p_payment uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  q core.deal_payments%ROWTYPE;
BEGIN
  UPDATE core.deal_payments SET status = 'refunding' WHERE id = p_payment AND status = 'paid' RETURNING * INTO q;
  IF FOUND THEN
    INSERT INTO core.jobs (owner_id, job_type, payload) VALUES (q.owner_id, 'deal_refund', jsonb_build_object('payment_id', q.id));
  END IF;
END $$;

-- Ödenen işlemi kesinleştirir. false: karşılanamadı (iptal edilmiş, stok bitmiş, başka ödemeyle alınmış); para geri döner.
CREATE OR REPLACE FUNCTION core.deal_apply(q core.deal_payments) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o        core.shop_orders%ROWTYPE;
  v_intent uuid;
BEGIN
  IF q.ref_kind <> 'order' THEN
    RETURN false;
  END IF;
  PERFORM 1 FROM core.nodes n JOIN core.shop_orders x ON x.listing_id = n.id WHERE x.id = q.ref_id FOR UPDATE OF n;
  SELECT * INTO o FROM core.shop_orders WHERE id = q.ref_id FOR UPDATE;
  IF o.id IS NULL OR o.status <> 'pending' THEN
    RETURN false;
  END IF;
  BEGIN
    IF o.delivery ? 'city' AND NOT EXISTS (SELECT 1 FROM core.order_addresses WHERE order_id = o.id) THEN
      RAISE EXCEPTION 'adres silinmis' USING ERRCODE = '23P01';     -- çok geç gelen ödeme: adres artık yok
    END IF;
    PERFORM core.order_stock_apply(o.listing_id, o.items, -1);
  EXCEPTION WHEN exclusion_violation THEN
    UPDATE core.shop_orders SET status = 'cancelled', decided_at = now() WHERE id = o.id;
    PERFORM core.order_tell(o.customer_id, NULL, 'order_unavailable', o.id);
    RETURN false;
  END;
  UPDATE core.shop_orders SET status = 'accepted', decided_at = now() WHERE id = o.id;
  IF o.delivery ? 'city' THEN      -- "Teslim aldın mı?" kargoya verilince sorulur (order_shipped)
    PERFORM core.result_arm('order', o.id, now() + interval '30 days', now() + interval '30 days', 21);
  END IF;
  SELECT id INTO v_intent FROM core.intents WHERE id = o.owner_intent_id AND owner_id = o.owner_id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (o.owner_id, v_intent, 'user', o.customer_id, 'platform', 'inbound', 'order_paid',
          jsonb_build_object('order_id', o.id, 'listing_id', o.listing_id, 'items', o.items), true);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (o.owner_id, v_intent, 'notify_owner', jsonb_build_object('order_id', o.id));
  RETURN true;
END $$;

-- İşçi: ödeme kuruluşunun doğrulanmış sonucu. Tekrar gelen bildirim hiçbir şey yazmaz; "başarısız"dan sonra gelen başarılı
-- ödeme işlenir (para alınmıştır).
CREATE OR REPLACE FUNCTION core.deal_settle(p_merchant_oid text, p_ok boolean, p_paid_kurus integer, p_psp_ref text,
                                            p_failure text DEFAULT NULL) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  q core.deal_payments%ROWTYPE;
BEGIN
  SELECT * INTO q FROM core.deal_payments WHERE merchant_oid = p_merchant_oid FOR UPDATE;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  IF q.status NOT IN ('created', 'expired', 'failed') OR (q.status = 'failed' AND NOT coalesce(p_ok, false)) THEN
    RETURN 'duplicate:' || q.status;
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    UPDATE core.deal_payments SET status = 'failed', failure = left(coalesce(p_failure, 'basarisiz'), 300) WHERE id = q.id;
    RETURN 'failed';
  END IF;
  IF p_paid_kurus IS DISTINCT FROM q.amount_kurus THEN      -- tutar uyuşmazlığı: finans bakar (deal_stuck)
    UPDATE core.deal_payments SET status = 'review', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus, failure = 'tutar uyusmazligi'
     WHERE id = q.id;
    RETURN 'review';
  END IF;
  UPDATE core.deal_payments SET status = 'paid', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus, paid_at = now(), failure = NULL
   WHERE id = q.id RETURNING * INTO q;
  IF NOT core.deal_apply(q) THEN
    PERFORM core.deal_refund(q.id);
    RETURN 'refunding';
  END IF;
  RETURN 'succeeded';
END $$;

CREATE OR REPLACE FUNCTION core.deal_claim_refunds(p_worker text, p_limit integer DEFAULT 10)
RETURNS TABLE (job_id uuid, payment_id uuid, psp text, merchant_oid text, psp_ref text, amount_kurus integer,
               attempts smallint, max_attempts smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.jobs SET status = 'pending', locked_at = NULL, locked_by = NULL
   WHERE job_type = 'deal_refund' AND status = 'running' AND locked_at < now() - interval '15 minutes';
  RETURN QUERY
  WITH c AS (
    SELECT j.id FROM core.jobs j WHERE j.job_type = 'deal_refund' AND j.status = 'pending' AND j.run_at <= now()
     ORDER BY j.run_at, j.id LIMIT least(greatest(coalesce(p_limit, 10), 1), 100) FOR UPDATE SKIP LOCKED
  ), u AS (
    UPDATE core.jobs j SET status = 'running', locked_at = now(), locked_by = left(p_worker, 60), attempts = j.attempts + 1
      FROM c WHERE j.id = c.id RETURNING j.*
  )
  SELECT u.id, p.id, p.psp, p.merchant_oid, p.psp_ref, p.amount_kurus, u.attempts, u.max_attempts
    FROM u JOIN core.deal_payments p ON p.id = (u.payload ->> 'payment_id')::uuid AND p.status = 'refunding';
END $$;

-- done: para kuruluşta geri gönderildi. retry: geri çekilerek yeniden. failed: elle bakılır (deal_stuck gösterir).
CREATE OR REPLACE FUNCTION core.deal_refund_finish(p_job uuid, p_status text, p_ref text DEFAULT NULL, p_error text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  j core.jobs%ROWTYPE;
  q core.deal_payments%ROWTYPE;
BEGIN
  IF p_status NOT IN ('done', 'retry', 'failed') THEN
    RAISE EXCEPTION 'gecersiz is durumu' USING ERRCODE = '22023';
  END IF;
  UPDATE core.jobs
     SET status = CASE p_status WHEN 'retry' THEN 'pending' ELSE p_status END, locked_at = NULL, locked_by = NULL, last_error = left(p_error, 500),
         run_at = CASE WHEN p_status = 'retry' THEN now() + make_interval(mins => 10 * attempts) ELSE run_at END
   WHERE id = p_job AND job_type = 'deal_refund' AND status = 'running' RETURNING * INTO j;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_status = 'done' THEN
    UPDATE core.deal_payments SET status = 'refunded', refunded_at = now(), refund_ref = left(p_ref, 200)
     WHERE id = (j.payload ->> 'payment_id')::uuid AND status = 'refunding' RETURNING * INTO q;
    IF FOUND THEN
      PERFORM core.order_tell(q.owner_id, NULL, 'deal_refunded', q.ref_id);
    END IF;
  END IF;
END $$;

-- Mutabakat: bildirimi gelmemiş ödemeler kuruluşa sorulur (058'deki gibi).
CREATE OR REPLACE FUNCTION core.deal_unsettled(p_limit integer DEFAULT 50)
RETURNS TABLE (psp text, merchant_oid text, amount_kurus integer, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.psp, p.merchant_oid, p.amount_kurus, p.created_at FROM core.deal_payments p
   WHERE p.status IN ('created', 'expired') AND p.created_at BETWEEN now() - interval '3 days' AND now() - interval '5 minutes'
   ORDER BY p.created_at LIMIT least(greatest(coalesce(p_limit, 50), 1), 500)
$$;

-- Süresi geçen ödeme kapanır, tuttuğu sipariş iptal olur (adresi de o anda silinir, 113).
CREATE OR REPLACE FUNCTION core.deal_expire() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  UPDATE core.deal_payments SET status = 'expired' WHERE status = 'created' AND expires_at < now() - interval '10 minutes';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  UPDATE core.shop_orders SET status = 'cancelled', decided_at = now()
   WHERE status = 'pending' AND terms ? 'ship_days' AND hold_until < now() - interval '10 minutes';
  RETURN v_n;
END $$;

-- Denetim: elle bakılacak ödemeler.
CREATE OR REPLACE FUNCTION core.deal_stuck() RETURNS TABLE (check_name text, ref text, detail text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE p.status WHEN 'review' THEN 'deal_amount_mismatch' ELSE 'deal_refund_stuck' END, p.merchant_oid,
         format('%s kurus, %s', p.amount_kurus, coalesce(p.failure, 'iade 1 gunden uzun suruyor'))
    FROM core.deal_payments p
   WHERE p.status = 'review' OR (p.status = 'refunding' AND p.updated_at < now() - interval '1 day')
      OR (p.status = 'refunding' AND EXISTS (SELECT 1 FROM core.jobs j WHERE j.job_type = 'deal_refund' AND j.status = 'failed'
                                                AND j.payload ->> 'payment_id' = p.id::text))
$$;

-- Sipariş ödenmeden kesinleşmez; iptal, ret ya da iade olunca parası karta döner.
CREATE OR REPLACE FUNCTION core.order_paid_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.deal_payments WHERE ref_kind = 'order' AND ref_id = NEW.id AND status = 'paid') THEN
    RAISE EXCEPTION 'siparis odenmedi, degistirilemez' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_paid_guard ON core.shop_orders;
CREATE TRIGGER shop_orders_paid_guard BEFORE UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status = 'accepted' AND NEW.terms ? 'ship_days') EXECUTE FUNCTION core.order_paid_guard();

CREATE OR REPLACE FUNCTION core.order_money_back() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.deal_refund(p.id) FROM core.deal_payments p WHERE p.ref_kind = 'order' AND p.ref_id = NEW.id AND p.status = 'paid';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS shop_orders_money_back ON core.shop_orders;
CREATE TRIGGER shop_orders_money_back AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.status IN ('cancelled', 'declined', 'returned') AND OLD.status IS DISTINCT FROM NEW.status)
  EXECUTE FUNCTION core.order_money_back();

-- Misafirken satın alan hesabına geçince siparişi ve ödemesi de gider (008: merged_into).
CREATE OR REPLACE FUNCTION core.orders_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_to uuid := (NEW.attributes ->> 'merged_into')::uuid;
BEGIN
  UPDATE core.deal_payments SET owner_id = v_to WHERE owner_id = NEW.id AND payee_id <> v_to;
  UPDATE core.shop_orders SET customer_id = v_to WHERE customer_id = NEW.id AND owner_id <> v_to;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS nodes_orders_follow ON core.nodes;
CREATE TRIGGER nodes_orders_follow AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.attributes ? 'merged_into' AND NOT OLD.attributes ? 'merged_into') EXECUTE FUNCTION core.orders_follow();

-- ---------------------------------------------------------------------------
-- 4. Kargo, cayma ve iade
-- ---------------------------------------------------------------------------
-- Satıcı: kargoya verdi (firma ve takip numarası). Yeniden yazılabilir (yanlış numara düzeltilir).
CREATE OR REPLACE FUNCTION core.order_shipped(p_order uuid, p_carrier text, p_no text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status <> 'accepted' THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF length(coalesce(p_carrier, '')) NOT BETWEEN 2 AND 40 OR coalesce(p_no, '') !~ '^[A-Za-z0-9-]{4,40}$' OR core.has_hidden_chars(p_carrier) THEN
    RAISE EXCEPTION 'gecersiz kargo' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET shipment = jsonb_build_object('carrier', p_carrier, 'no', p_no, 'at', coalesce(o.shipment -> 'at', to_jsonb(now())))
   WHERE id = o.id;
  IF o.shipment IS NULL AND o.terms ? 'ship_days' THEN
    PERFORM core.result_arm('order', o.id, now(), now(), 21);
  END IF;
  PERFORM core.order_tell(o.customer_id, o.owner_id, 'order_shipped', o.id);
  RETURN o.status;
END $$;

-- Kargoya verilen siparişi alıcı iptal edemez; ürün gelince iade eder.
CREATE OR REPLACE FUNCTION core.order_cancel_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF core.current_owner() = OLD.customer_id THEN
    RAISE EXCEPTION 'siparis kargoda' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_cancel_guard ON core.shop_orders;
CREATE TRIGGER shop_orders_cancel_guard BEFORE UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.status = 'cancelled' AND OLD.shipment IS NOT NULL) EXECUTE FUNCTION core.order_cancel_guard();

-- Alıcı: cayma ('withdraw', gerekçe istemez) ya da kusurlu/yanlış ürün iadesi ('fault'). Teslim işareti gelmeden de
-- bildirilebilir (satıcı işaretlemeyi unutmuş olabilir).
CREATE OR REPLACE FUNCTION core.order_return(p_order uuid, p_kind text, p_note text DEFAULT '') RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND customer_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_kind NOT IN ('withdraw', 'fault') OR length(coalesce(p_note, '')) > 280 OR core.has_hidden_chars(coalesce(p_note, '')) THEN
    RAISE EXCEPTION 'gecersiz iade' USING ERRCODE = '22023';
  END IF;
  IF o.status NOT IN ('accepted', 'fulfilled') OR o.return_req IS NOT NULL THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF p_kind = 'withdraw' AND (o.terms -> 'return_days' IS NULL OR (o.status = 'fulfilled'
       AND o.decided_at < now() - make_interval(days => (o.terms ->> 'return_days')::int))) THEN
    RAISE EXCEPTION 'cayma suresi gecti' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET return_req = jsonb_strip_nulls(jsonb_build_object('kind', p_kind, 'note', nullif(p_note, ''), 'at', now()))
   WHERE id = o.id;
  PERFORM core.order_tell(o.owner_id, o.customer_id, 'order_return', o.id, jsonb_build_object('kind', p_kind));
  RETURN o.status;
END $$;

CREATE OR REPLACE FUNCTION core.order_return_drop(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND customer_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status NOT IN ('accepted', 'fulfilled') OR o.return_req IS NULL THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET return_req = NULL WHERE id = o.id;
  PERFORM core.order_tell(o.owner_id, o.customer_id, 'order_return_dropped', o.id);
  RETURN o.status;
END $$;

-- Satıcı: iadeyi gerekçesini yazarak reddeder; alıcı gerekçeyi görür. Fikrini değiştirirse iadeyi yine tamamlayabilir.
CREATE OR REPLACE FUNCTION core.order_return_reject(p_order uuid, p_why text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF length(coalesce(p_why, '')) NOT BETWEEN 5 AND 280 OR core.has_hidden_chars(p_why) THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  IF o.status NOT IN ('accepted', 'fulfilled') OR o.return_req IS NULL OR o.return_req ? 'rejected_at' THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET return_req = o.return_req || jsonb_build_object('rejected_at', now(), 'why', p_why) WHERE id = o.id;
  PERFORM core.order_tell(o.customer_id, o.owner_id, 'order_return_rejected', o.id);
  RETURN o.status;
END $$;

-- Satıcı: geri gelen ürünü aldı. Sipariş iade edildi olur, para karta kendiliğinden döner (order_money_back).
CREATE OR REPLACE FUNCTION core.order_return_done(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status NOT IN ('accepted', 'fulfilled') OR o.return_req IS NULL THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders SET status = 'returned', decided_at = now() WHERE id = o.id;
  PERFORM core.order_tell(o.customer_id, o.owner_id, 'order_returned', o.id);
  RETURN 'returned';
END $$;

-- Alıcının "Teslim aldım" cevabı (056) siparişi de bitirir: tek dokunuş, iki tarafın tek sonucu. Cayma süresi o an başlar.
CREATE OR REPLACE FUNCTION core.order_received() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.shop_orders o SET status = 'fulfilled', decided_at = now()
    FROM core.results r
   WHERE r.id = NEW.result_id AND r.source = 'order' AND o.id = r.ref_id AND o.status = 'accepted' AND o.terms ? 'ship_days';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS result_attest_order ON core.result_attest;
CREATE TRIGGER result_attest_order AFTER INSERT ON core.result_attest
  FOR EACH ROW WHEN (NEW.party = 'customer' AND NEW.answer = 'done') EXECUTE FUNCTION core.order_received();

-- İade edilen satış deftere aday olmaktan çıkar, sonucu soruluyorsa sorulmaz (022, 056).
CREATE OR REPLACE FUNCTION core.order_returned() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.cash_outcome_void('order', NEW.id);
  PERFORM core.result_void('order', NEW.id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS shop_orders_returned ON core.shop_orders;
CREATE TRIGGER shop_orders_returned AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.status = 'returned' AND OLD.status <> 'returned') EXECUTE FUNCTION core.order_returned();

-- ---------------------------------------------------------------------------
-- 5. Teslimat adresi: işlem kaydıyla birlikte saklanır
-- ---------------------------------------------------------------------------
DROP TRIGGER IF EXISTS shop_orders_address_drop ON core.shop_orders;
CREATE TRIGGER shop_orders_address_drop AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status IN ('declined', 'cancelled')) EXECUTE FUNCTION core.order_address_drop();

-- 113'teki gibi; bitmiş siparişin (iade, iptal) adresini de satıcı görmeye devam eder.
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
  IF v_me = o.owner_id AND o.status IN ('pending', 'declined') THEN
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

DROP FUNCTION IF EXISTS core.order_address_purge(integer, integer);
CREATE OR REPLACE FUNCTION core.order_address_purge(p_keep_days integer DEFAULT 3653) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  IF p_keep_days < 1 THEN
    RAISE EXCEPTION 'gecersiz sure' USING ERRCODE = '22023';
  END IF;
  DELETE FROM core.order_addresses a USING core.shop_orders o
   WHERE o.id = a.order_id
     AND CASE WHEN o.status = 'pending' THEN o.hold_until < now()
              WHEN o.status = 'declined' THEN true
              ELSE o.created_at < now() - make_interval(days => p_keep_days) END;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['order_terms_fill()', 'order_tell(uuid, uuid, text, uuid, jsonb)', 'order_cancel_guard()', 'order_returned()',
    'order_paid_guard()', 'order_money_back()', 'orders_follow()', 'order_received()', 'deal_refund(uuid)', 'deal_apply(core.deal_payments)'] LOOP
    EXECUTE 'REVOKE ALL ON FUNCTION core.' || f || ' FROM PUBLIC';
  END LOOP;
  FOREACH f IN ARRAY ARRAY['seller_save(jsonb)', 'seller_public(uuid)', 'admin_sellers(integer)', 'admin_seller_decide(uuid, text, text)',
    'order_choice_set(uuid, jsonb)', 'order_shipped(uuid, text, text)', 'order_return(uuid, text, text)', 'order_return_drop(uuid)',
    'order_return_reject(uuid, text)', 'order_return_done(uuid)', 'order_unpaid_drop(uuid)',
    'deal_start(text, text, text, uuid)', 'order_address_purge(integer)'] LOOP
    EXECUTE 'REVOKE ALL ON FUNCTION core.' || f || ' FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION core.' || f || ' TO n3_app';
  END LOOP;
  FOREACH f IN ARRAY ARRAY['deal_settle(text, boolean, integer, text, text)', 'deal_claim_refunds(text, integer)',
    'deal_refund_finish(uuid, text, text, text)', 'deal_unsettled(integer)', 'deal_expire()', 'deal_stuck()'] LOOP
    EXECUTE 'REVOKE ALL ON FUNCTION core.' || f || ' FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION core.' || f || ' TO n3_payments';
  END LOOP;
  GRANT EXECUTE ON FUNCTION core.order_address_purge(integer) TO n3_worker;
END $$;

RESET ROLE;
COMMIT;
