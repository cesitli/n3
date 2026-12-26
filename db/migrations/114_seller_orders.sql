-- =============================================================================
-- 114 — Ürün ilanından sipariş: satıcı bilgisi, ödeme hesabı, kargo takibi, cayma ve iade; sipariş adresinin saklama süresi
-- (Anayasa 7.21, 13.16 d, 8.7 e; v1.42). Ölçü mevzuat ve Türkiye'deki pazaryerlerinin uygulamasıdır.
--
-- * core.sellers: hesabın satıcı bilgisi. `live` güven yöneticisinin doğruladığı, yürürlükteki bilgidir; `draft` onay
--   bekleyen değişikliktir, o arada eskisi yürürlükte kalır. (E-ticaret aracı hizmet sağlayıcı yönetmeliği md. 6: tanıtıcı
--   bilgisi doğrulanmayan satıcıya aracılık edilmez.)
-- * İlanın attributes.order ayarı 012'deki gibidir; ürün ilanında ayrıca "terms" vardır: {"ship_days": 3, "exempt": "custom"}
--   "terms" taşıyan ilana yalnız satıcı bilgisi doğrulanmışken sipariş verilir. İşletme sayfası (terms yok) eskisi gibi çalışır.
-- * shop_orders.terms: alıcının sipariş verirken gördüğü satıcı ve koşullar (sonradan değişmez).
--   shop_orders.payment: satıcının hesabı; yalnız onayda yazılır, alıcı onaydan önce göremez. {"iban","holder","paid_at","refunded_at"}
--   shop_orders.shipment: {"carrier","no","at"}. Kargoya verilen siparişi alıcı iptal edemez, iade eder.
--   shop_orders.return_req: alıcının cayma ya da iade bildirimi. {"kind","note","at","rejected_at","why"}
-- * Platform para almaz, tutmaz, doğrulamaz: "ödeme geldi" ve "parayı geri gönderdim" satıcının işaretidir.
-- * Cayma 14 gündür. İstisnaları veridir: sahipsiz kind='return_exempt' düğümü, {"label", "withdraw"}.
-- * Adres: onaylanan siparişin adresi işlem kaydıyla birlikte saklanır (6563 md. 11: 10 yıl). Onaylanmadan biten isteğin
--   adresi eskisi gibi hemen silinir.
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
     OR length(coalesce(p ->> 'district', '')) NOT BETWEEN 2 AND 60
     OR coalesce(p ->> 'iban', '') !~ '^TR[0-9]{24}$'
     OR length(coalesce(p ->> 'holder', '')) NOT BETWEEN 2 AND 160 THEN
    RAISE EXCEPTION 'gecersiz satici bilgisi' USING ERRCODE = '22023';
  END IF;
  v := jsonb_strip_nulls(jsonb_build_object('title', p -> 'title', 'tax_office', p -> 'tax_office', 'tax_no', p -> 'tax_no',
         'phone', p -> 'phone', 'address', p -> 'address', 'city', p -> 'city', 'district', p -> 'district',
         'iban', p -> 'iban', 'holder', p -> 'holder'));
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

-- Alıcının siparişten önce gördüğü satıcı bilgisi (hesap bilgisi hiç dönmez). Yalnız sipariş alan, yayındaki kayıt için.
-- Satıcı bilgisi yoksa ve sayfanın sahibi evden çalışıyorsa sayfada yazmayan açık adresi döner (13.11).
CREATE OR REPLACE FUNCTION core.seller_public(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(
           s.live - ARRAY['iban', 'holder'],
           (SELECT jsonb_strip_nulls(jsonb_build_object('title', l.name, 'address', nullif(i.constraints #>> '{booking,contact,address}', '')))
              FROM core.intents i
             WHERE i.owner_id = l.owner_id AND i.constraints ->> 'listing_id' = l.id::text AND l.attributes #> '{order,terms}' IS NULL
             ORDER BY i.updated_at DESC LIMIT 1))
    FROM core.nodes l LEFT JOIN core.sellers s ON s.owner_id = l.owner_id
   WHERE l.id = p_listing AND l.kind = 'listing' AND l.visibility = 'public' AND l.status = 'active'
     AND jsonb_typeof(l.attributes -> 'order') = 'object' AND (l.attributes ->> 'expires_at')::timestamptz > now()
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
-- 2. Sipariş: satıcı ve koşullar, ödeme hesabı, cayma ve iade
-- ---------------------------------------------------------------------------
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS terms jsonb;
ALTER TABLE core.shop_orders ADD COLUMN IF NOT EXISTS payment jsonb;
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
  SELECT live - ARRAY['iban', 'holder'] INTO v_live FROM core.sellers WHERE owner_id = NEW.owner_id;
  SELECT id INTO NEW.owner_intent_id FROM core.intents
   WHERE owner_id = NEW.owner_id AND constraints ->> 'listing_id' = NEW.listing_id::text ORDER BY updated_at DESC LIMIT 1;
  IF v_terms IS NULL THEN          -- işletme sayfası: satıcı bilgisi varsa yazılır, cayma süresi sayfada söylenmediği için yazılmaz
    NEW.terms := v_live;
    RETURN NEW;
  END IF;
  IF v_live IS NULL THEN
    RAISE EXCEPTION 'satici dogrulanmadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes INTO v_ex FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'return_exempt' AND name = v_terms ->> 'exempt' AND status = 'active';
  NEW.terms := v_live || jsonb_strip_nulls(jsonb_build_object('ship_days', v_terms -> 'ship_days', 'exempt', v_ex -> 'label',
                 'return_days', CASE WHEN v_ex IS NULL OR (v_ex ->> 'withdraw')::boolean THEN 14 END));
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

-- Onayda satıcının hesabı siparişe yazılır; alıcı ancak o andan sonra görür. Tutar belli değilse hesap da gösterilmez.
CREATE OR REPLACE FUNCTION core.order_payment_fill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  SELECT jsonb_build_object('iban', live ->> 'iban', 'holder', live ->> 'holder') INTO NEW.payment
    FROM core.sellers WHERE owner_id = NEW.owner_id AND live IS NOT NULL AND NEW.total_try > 0;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_payment ON core.shop_orders;
CREATE TRIGGER shop_orders_payment BEFORE UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status = 'accepted') EXECUTE FUNCTION core.order_payment_fill();

-- Taraflara haber: olay kaydı ve bildirim işi. Yükte kişisel bilgi yoktur.
CREATE OR REPLACE FUNCTION core.order_tell(p_to uuid, p_from uuid, p_kind text, p_order uuid, p_more jsonb DEFAULT '{}') RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_to, 'user', p_from, 'platform', 'inbound', p_kind, jsonb_build_object('order_id', p_order) || p_more);
  INSERT INTO core.jobs (owner_id, job_type, payload) VALUES (p_to, 'notify_owner', jsonb_build_object('order_id', p_order));
$$;

-- Parayı alan işaretler: yalnız satıcı.
CREATE OR REPLACE FUNCTION core.order_paid(p_order uuid, p_paid boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o core.shop_orders%ROWTYPE;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND OR o.payment IS NULL THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status NOT IN ('accepted', 'fulfilled') THEN
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF p_paid <> (o.payment ? 'paid_at') THEN
    UPDATE core.shop_orders SET payment = CASE WHEN p_paid THEN o.payment || jsonb_build_object('paid_at', now()) ELSE o.payment - 'paid_at' END
     WHERE id = o.id;
    PERFORM core.order_tell(o.customer_id, o.owner_id, 'order_paid', o.id, jsonb_build_object('paid', p_paid));
  END IF;
  RETURN o.status;
END $$;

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

-- Satıcı: süren iade bitti (ürün geldi, para geri gitti) ya da iptal edilen siparişin parası geri gönderildi.
CREATE OR REPLACE FUNCTION core.order_refunded(p_order uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  o     core.shop_orders%ROWTYPE;
  v_new text;
BEGIN
  SELECT * INTO o FROM core.shop_orders WHERE id = p_order AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'siparis bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF o.status IN ('accepted', 'fulfilled') AND o.return_req IS NOT NULL THEN
    v_new := 'returned';
  ELSIF o.status = 'cancelled' AND o.payment ? 'paid_at' AND NOT o.payment ? 'refunded_at' THEN
    v_new := 'cancelled';
  ELSE
    RAISE EXCEPTION 'siparis bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  UPDATE core.shop_orders
     SET status = v_new, decided_at = CASE WHEN v_new = 'returned' THEN now() ELSE decided_at END,
         payment = CASE WHEN o.payment ? 'paid_at' THEN o.payment || jsonb_build_object('refunded_at', now()) ELSE o.payment END
   WHERE id = o.id;
  PERFORM core.order_tell(o.customer_id, o.owner_id, 'order_refunded', o.id);
  RETURN v_new;
END $$;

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
-- 3. Teslimat adresi: işlem kaydıyla birlikte saklanır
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
  FOREACH f IN ARRAY ARRAY['seller_save(jsonb)', 'seller_public(uuid)', 'admin_sellers(integer)',
    'admin_seller_decide(uuid, text, text)', 'order_terms_fill()', 'order_choice_set(uuid, jsonb)', 'order_payment_fill()',
    'order_tell(uuid, uuid, text, uuid, jsonb)', 'order_paid(uuid, boolean)', 'order_return(uuid, text, text)', 'order_return_drop(uuid)',
    'order_shipped(uuid, text, text)', 'order_return_reject(uuid, text)', 'order_cancel_guard()',
    'order_refunded(uuid)', 'order_returned()', 'order_address_purge(integer)'] LOOP
    EXECUTE 'REVOKE ALL ON FUNCTION core.' || f || ' FROM PUBLIC';
  END LOOP;
  FOREACH f IN ARRAY ARRAY['seller_save(jsonb)', 'seller_public(uuid)', 'admin_sellers(integer)', 'admin_seller_decide(uuid, text, text)',
    'order_choice_set(uuid, jsonb)', 'order_paid(uuid, boolean)', 'order_return(uuid, text, text)', 'order_return_drop(uuid)',
    'order_shipped(uuid, text, text)', 'order_return_reject(uuid, text)', 'order_refunded(uuid)', 'order_address_purge(integer)'] LOOP
    EXECUTE 'GRANT EXECUTE ON FUNCTION core.' || f || ' TO n3_app';
  END LOOP;
  GRANT EXECUTE ON FUNCTION core.order_address_purge(integer) TO n3_worker;
END $$;

RESET ROLE;
COMMIT;
