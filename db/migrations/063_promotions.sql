-- =============================================================================
-- 063 — Kampanya (indirim): işletme kendi sayfasındaki fiyatlara süreli indirim koyar.
--
-- Kampanya işletmenin kendi fiyat beyanıdır (Anayasa: fiyatı model tahmin etmez; yalnız işletmenin yazdığı
-- fiyat). Bir kampanya:
--   sayfa      işletmenin yayındaki bir sayfası (sipariş, randevu, kiralama kalemleri)
--   indirim    yüzde (1-90) ya da tutar (TL, birim başına; fiyat 0'ın altına inmez)
--   kalemler   boş: sayfadaki her şey; dolu: yalnız adı geçen kalemler / hizmetler
--   süre       başlangıç ve bitiş (en çok 92 gün); işletme duraklatabilir ya da erken bitirebilir
-- Aynı kaleme birden çok kampanya uyuyorsa müşteriye en çok indirim veren uygulanır (kampanyalar toplanmaz).
--
-- Uygulama veride, istekle aynı anda: sipariş (core.shop_orders) ve randevu / kiralama (core.bookings) satırı
-- yazılırken tetikleyici kalem fiyatını kampanya fiyatına indirir; liste fiyatı (`list_price_try`) ve kampanyanın
-- adı (`promo`) kalemde kalır. Toplam, gelir-gider defteri (023) ve müşteri defteri (018) indirimli fiyatla
-- yürür. Sonradan değişen kampanya verilmiş siparişin fiyatını değiştirmez.
--
-- Çalıştırma (012, 014 ve 023'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/063_promotions.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.promotions (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id uuid NOT NULL,
  title      text NOT NULL CHECK (length(btrim(title)) BETWEEN 2 AND 60),
  kind       text NOT NULL CHECK (kind IN ('percent', 'amount')),
  value      integer NOT NULL CHECK (value >= 1 AND value <= 1000000 AND (kind <> 'percent' OR value <= 90)),
  items      text[] CHECK (items IS NULL OR cardinality(items) BETWEEN 1 AND 50),
  starts_at  timestamptz NOT NULL,
  ends_at    timestamptz NOT NULL,
  paused     boolean NOT NULL DEFAULT false,
  ended_at   timestamptz,                         -- işletme erken bitirdi
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at > starts_at AND ends_at - starts_at <= interval '92 days'),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS promotions_listing_idx ON core.promotions (listing_id, ends_at DESC);
CREATE INDEX IF NOT EXISTS promotions_owner_idx ON core.promotions (owner_id, created_at DESC);
DROP TRIGGER IF EXISTS promotions_touch ON core.promotions;
CREATE TRIGGER promotions_touch BEFORE UPDATE ON core.promotions FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

-- Metin denetimi (görünmez karakter, kalem adı uzunluğu); bitmiş kampanya yeniden açılmaz.
CREATE OR REPLACE FUNCTION core.promotion_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF core.has_hidden_chars(NEW.title) OR core.has_hidden_chars(coalesce(array_to_string(NEW.items, '|'), ''))
     OR EXISTS (SELECT 1 FROM unnest(coalesce(NEW.items, '{}')) i WHERE length(btrim(i)) NOT BETWEEN 1 AND 120) THEN
    RAISE EXCEPTION 'kampanya: metin gecersiz' USING ERRCODE = '22023';
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.ended_at IS NOT NULL
     AND (NEW.ended_at IS NULL OR NEW.paused IS DISTINCT FROM OLD.paused OR NEW.ends_at IS DISTINCT FROM OLD.ends_at) THEN
    RAISE EXCEPTION 'kampanya: bitmis kampanya degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.listing_id, NEW.kind, NEW.value, NEW.starts_at, NEW.created_at, NEW.owner_id)
       IS DISTINCT FROM (OLD.listing_id, OLD.kind, OLD.value, OLD.starts_at, OLD.created_at, OLD.owner_id)
     AND OLD.starts_at <= now() THEN
    -- başlamış kampanyanın indirimi değişmez (verilen fiyat belli olsun); yenisi açılır
    RAISE EXCEPTION 'kampanya: baslamis kampanyanin indirimi degistirilemez' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS promotions_guard ON core.promotions;
CREATE TRIGGER promotions_guard BEFORE INSERT OR UPDATE ON core.promotions
  FOR EACH ROW EXECUTE FUNCTION core.promotion_guard();

-- Kalemin o anki kampanya fiyatı: en çok indirim veren etkin kampanya. Kampanya yoksa satır dönmez.
CREATE OR REPLACE FUNCTION core.promo_price(p_listing uuid, p_item text, p_price integer, p_at timestamptz DEFAULT now())
RETURNS TABLE (price integer, promo_id uuid, title text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT greatest(0, p_price - d.off)::integer, d.id, d.title
    FROM (SELECT p.id, p.title, p.created_at,
                 CASE WHEN p.kind = 'percent' THEN round(p_price * p.value / 100.0)::integer
                      ELSE least(p.value, p_price) END AS off
            FROM core.promotions p
           WHERE p.listing_id = p_listing AND NOT p.paused AND p.ended_at IS NULL
             AND p.starts_at <= p_at AND p.ends_at > p_at
             AND (p.items IS NULL OR p_item = ANY (p.items))) d
   WHERE p_price IS NOT NULL AND p_price > 0 AND d.off > 0
   ORDER BY d.off DESC, d.created_at
   LIMIT 1
$$;

-- Sayfanın herkese açık yüzü için etkin kampanyalar (yalnız yayındaki sayfa).
CREATE OR REPLACE FUNCTION core.promos_public(p_listing uuid)
RETURNS TABLE (id uuid, title text, kind text, value integer, items text[], ends_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.id, p.title, p.kind, p.value, p.items, p.ends_at
    FROM core.promotions p
    JOIN core.nodes n ON n.id = p.listing_id AND n.kind = 'listing' AND n.status = 'active' AND n.visibility = 'public'
   WHERE p.listing_id = p_listing AND NOT p.paused AND p.ended_at IS NULL
     AND p.starts_at <= now() AND p.ends_at > now()
   ORDER BY p.ends_at, p.created_at
   LIMIT 10
$$;

-- Sipariş isteği yazılırken: kalem fiyatı kampanya fiyatına iner, toplam düşer.
CREATE OR REPLACE FUNCTION core.promo_apply_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  it    jsonb;
  r     record;
  v_out jsonb := '[]'::jsonb;
  v_off bigint := 0;
BEGIN
  FOR it IN SELECT e FROM jsonb_array_elements(NEW.items) e LOOP
    r := NULL;
    IF jsonb_typeof(it -> 'price_try') = 'number' THEN
      SELECT * INTO r FROM core.promo_price(NEW.listing_id, it ->> 'name', (it ->> 'price_try')::integer);
    END IF;
    IF r.promo_id IS NOT NULL THEN
      v_off := v_off + ((it ->> 'price_try')::integer - r.price)::bigint * coalesce((it ->> 'qty')::integer, 1);
      it := it || jsonb_build_object('list_price_try', (it ->> 'price_try')::integer, 'price_try', r.price,
                                     'promo', jsonb_build_object('id', r.promo_id, 'title', r.title));
    END IF;
    v_out := v_out || jsonb_build_array(it);
  END LOOP;
  NEW.items := v_out;
  IF NEW.total_try IS NOT NULL AND v_off > 0 THEN
    NEW.total_try := greatest(0, NEW.total_try - v_off);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_promo ON core.shop_orders;
CREATE TRIGGER shop_orders_promo BEFORE INSERT ON core.shop_orders
  FOR EACH ROW EXECUTE FUNCTION core.promo_apply_order();

-- Randevu ve kiralama isteği yazılırken: hizmet fiyatı (kiralamada günlük fiyat) kampanya fiyatına iner.
CREATE OR REPLACE FUNCTION core.promo_apply_booking() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  s     jsonb;
  r     record;
  v_out jsonb := '[]'::jsonb;
BEGIN
  FOR s IN SELECT e FROM jsonb_array_elements(NEW.services) e LOOP
    r := NULL;
    IF NEW.kind = 'rental' AND jsonb_typeof(s -> 'day_price_try') = 'number' THEN
      SELECT * INTO r FROM core.promo_price(NEW.listing_id, s ->> 'name', (s ->> 'day_price_try')::integer);
      IF r.promo_id IS NOT NULL THEN
        s := s || jsonb_build_object('list_day_price_try', (s ->> 'day_price_try')::integer, 'day_price_try', r.price,
                                     'list_price_try', s -> 'price_try',
                                     'price_try', r.price * coalesce((s ->> 'days')::integer, 1),
                                     'promo', jsonb_build_object('id', r.promo_id, 'title', r.title));
      END IF;
    ELSIF NEW.kind <> 'rental' AND jsonb_typeof(s -> 'price_try') = 'number' THEN
      SELECT * INTO r FROM core.promo_price(NEW.listing_id, s ->> 'name', (s ->> 'price_try')::integer);
      IF r.promo_id IS NOT NULL THEN
        s := s || jsonb_build_object('list_price_try', (s ->> 'price_try')::integer, 'price_try', r.price,
                                     'promo', jsonb_build_object('id', r.promo_id, 'title', r.title));
      END IF;
    END IF;
    v_out := v_out || jsonb_build_array(s);
  END LOOP;
  NEW.services := v_out;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_promo ON core.bookings;
CREATE TRIGGER bookings_promo BEFORE INSERT ON core.bookings
  FOR EACH ROW EXECUTE FUNCTION core.promo_apply_booking();

-- Kampanyanın getirisi (yalnız sahibi): kaç sipariş / randevu, toplam indirim (TL).
CREATE OR REPLACE FUNCTION core.promo_usage(p_promo uuid)
RETURNS TABLE (uses bigint, discount_try bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH me AS (SELECT p.id, p.listing_id FROM core.promotions p
               WHERE p.id = p_promo AND p.owner_id = core.current_owner()),
  o AS (SELECT so.id, (it ->> 'list_price_try')::bigint - (it ->> 'price_try')::bigint AS off,
               coalesce((it ->> 'qty')::bigint, 1) AS qty
          FROM me JOIN core.shop_orders so ON so.listing_id = me.listing_id
         CROSS JOIN LATERAL jsonb_array_elements(so.items) it
         WHERE it -> 'promo' ->> 'id' = me.id::text AND so.status IN ('pending', 'accepted', 'fulfilled')),
  b AS (SELECT bk.id, (s ->> 'list_price_try')::bigint - (s ->> 'price_try')::bigint AS off
          FROM me JOIN core.bookings bk ON bk.listing_id = me.listing_id
         CROSS JOIN LATERAL jsonb_array_elements(bk.services) s
         WHERE s -> 'promo' ->> 'id' = me.id::text AND bk.status IN ('pending', 'confirmed'))
  SELECT (SELECT count(DISTINCT id) FROM o) + (SELECT count(DISTINCT id) FROM b),
         coalesce((SELECT sum(off * qty) FROM o), 0) + coalesce((SELECT sum(off) FROM b), 0)
$$;

-- --- Erişim: sahibi okur, açar, duraklatır, bitirir ----------------------------------------
ALTER TABLE core.promotions ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.promotions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS promotions_select ON core.promotions;
CREATE POLICY promotions_select ON core.promotions FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
DROP POLICY IF EXISTS promotions_insert ON core.promotions;
CREATE POLICY promotions_insert ON core.promotions FOR INSERT TO n3_app
  WITH CHECK (owner_id = (SELECT core.current_owner()));
DROP POLICY IF EXISTS promotions_update ON core.promotions;
CREATE POLICY promotions_update ON core.promotions FOR UPDATE TO n3_app
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
GRANT SELECT, INSERT ON core.promotions TO n3_app;
GRANT UPDATE (title, items, ends_at, paused, ended_at, starts_at, kind, value) ON core.promotions TO n3_app;
GRANT SELECT ON core.promotions TO n3_worker;

REVOKE ALL ON FUNCTION core.promo_price(uuid, text, integer, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.promos_public(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.promo_usage(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.promo_apply_order() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.promo_apply_booking() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.promotion_guard() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.promo_price(uuid, text, integer, timestamptz), core.promos_public(uuid),
                          core.promo_usage(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.promo_apply_order(), core.promo_apply_booking(), core.promotion_guard() TO n3_app, n3_worker;

COMMIT;
