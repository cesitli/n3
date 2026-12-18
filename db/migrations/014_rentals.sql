-- =============================================================================
-- 014 — Kiralama: gün aralıklı rezervasyon (karavan, gelinlik, bungalov, iskele, kamera...).
--
-- Randevu saat içindir (005: en çok 8 saat). Kiralık bir şey ise günle tutulur: müşteri başlangıç ve
-- bitiş gününü seçer, işletme onaylar. Aynı tablo (core.bookings) kullanılır; kind = 'rental'.
--
-- Sayfanın kiralama ayarı (listing attributes.rental):
--   {"items": [{"name": "Karavan", "units": 2, "price_try": 3000}, ...],   -- price_try: günlük, isteğe bağlı
--    "horizon_days": 60, "min_notice": 60, "max_days": 30}
--   units: o şeyden kaç tane var. Aynı günlere en çok units kadar kiralama tutulur (bekleyen + onaylı).
-- Kiralama saat randevularını kapatmaz (booking_holds artık yalnız saat randevuları içindir).
-- Fiyatı işletme yazar; toplam yalnız "günlük fiyat x gün" çarpımıdır. Ödeme platformda alınmaz.
--
-- Çalıştırma (011'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/014_rentals.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'slot';
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_kind_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_kind_chk CHECK (kind IN ('slot','rental'));

-- 005'teki adsız "en çok 8 saat" kuralı kaldırılır; yerine türe göre süre kuralı gelir.
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
            WHERE conrelid = 'core.bookings'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%08:00:00%' AND conname <> 'bookings_span_chk' LOOP
    EXECUTE format('ALTER TABLE core.bookings DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_span_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_span_chk CHECK (
  ends_at > starts_at AND ends_at - starts_at <= CASE WHEN kind = 'rental' THEN interval '32 days'
                                                       ELSE interval '8 hours' END);
CREATE INDEX IF NOT EXISTS bookings_rental_idx ON core.bookings (listing_id, (services -> 0 ->> 'name'), starts_at)
  WHERE kind = 'rental' AND status IN ('pending','confirmed');

-- Saat randevusu tutuyor mu (kiralama saatleri kapatmaz).
CREATE OR REPLACE FUNCTION core.booking_holds(b core.bookings) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT b.kind = 'slot' AND (b.status = 'confirmed' OR (b.status = 'pending' AND b.hold_until > now()))
$$;

-- Kiralama bu günleri tutuyor mu.
CREATE OR REPLACE FUNCTION core.rental_holds(b core.bookings) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT b.kind = 'rental' AND (b.status = 'confirmed' OR (b.status = 'pending' AND b.hold_until > now()))
$$;

-- Müşteri: kiralama isteği. p_from ve p_to dahil günlerdir (1 gün: p_from = p_to).
CREATE OR REPLACE FUNCTION core.request_rental(p_listing uuid, p_item text, p_from date, p_to date,
                                               p_contact jsonb, p_intent uuid DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  l        core.nodes%ROWTYPE;
  v_cfg    jsonb;
  it       jsonb;
  v_days   integer := p_to - p_from + 1;
  v_starts timestamptz := p_from::timestamp AT TIME ZONE 'Europe/Istanbul';
  v_ends   timestamptz := (p_to + 1)::timestamp AT TIME ZONE 'Europe/Istanbul';
  v_today  date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_units  integer;
  v_busy   integer;
  v_svc    jsonb;
  v_id     uuid;
  v_intent uuid;
  d        date;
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
  IF p_from IS NULL OR p_to IS NULL OR p_to < p_from THEN
    RAISE EXCEPTION 'tarih kiralamaya acik degil' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND jsonb_typeof(attributes -> 'rental') = 'object'
     AND (attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'kiralama sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'rental';
  SELECT e INTO it FROM jsonb_array_elements(v_cfg -> 'items') e WHERE e ->> 'name' = p_item LIMIT 1;
  IF it IS NULL THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  v_units := greatest(1, least(50, coalesce((it ->> 'units')::int, 1)));

  -- Gün sınırları: en erken bugün (bildirim süresi bir günse yarın), en geç sayfanın ileri sınırı.
  IF v_days > least(31, greatest(1, coalesce((v_cfg ->> 'max_days')::int, 30)))
     OR p_from < v_today + (coalesce((v_cfg ->> 'min_notice')::int, 60) >= 1440)::int
     OR p_to > v_today + least(90, coalesce((v_cfg ->> 'horizon_days')::int, 60)) THEN
    RAISE EXCEPTION 'tarih kiralamaya acik degil' USING ERRCODE = '22023';
  END IF;

  IF (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me
        AND b.status = 'pending' AND b.hold_until > now()) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  -- Her gün için ayrı sayılır: aralığın herhangi bir gününde boş kalmadıysa dolu.
  FOR d IN SELECT generate_series(p_from, p_to, interval '1 day')::date LOOP
    SELECT count(*) INTO v_busy FROM core.bookings b
     WHERE b.listing_id = l.id AND core.rental_holds(b) AND b.services -> 0 ->> 'name' = p_item
       AND b.starts_at < (d + 1)::timestamp AT TIME ZONE 'Europe/Istanbul'
       AND b.ends_at > d::timestamp AT TIME ZONE 'Europe/Istanbul';
    IF v_busy >= v_units THEN
      RAISE EXCEPTION 'bu tarih dolu' USING ERRCODE = '23P01';
    END IF;
  END LOOP;

  v_svc := jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
             'name', it ->> 'name', 'days', v_days, 'day_price_try', it -> 'price_try',
             'price_try', CASE WHEN jsonb_typeof(it -> 'price_try') = 'number'
                               THEN to_jsonb((it ->> 'price_try')::int * v_days) END)));

  INSERT INTO core.bookings (owner_id, listing_id, customer_id, customer_intent_id, services, starts_at, ends_at,
                             hold_until, contact, kind)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_svc, v_starts, v_ends,
          least(greatest(v_starts, now() + interval '1 hour'), now() + interval '24 hours'),
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', '')), 'rental')
  RETURNING id INTO v_id;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'rental_requested',
          jsonb_build_object('booking_id', v_id, 'listing_id', l.id, 'from', p_from, 'to', p_to,
                             'services', v_svc), false);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('booking_id', v_id));
  RETURN v_id;
END $$;

-- İşletme: onay ya da ret. Onayda çakışma yeniden denetlenir (saat randevusunda o saat/kaynak,
-- kiralamada aralığın her günü için o şeyin adedi).
CREATE OR REPLACE FUNCTION core.decide_booking(p_booking uuid, p_accept boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  b       core.bookings%ROWTYPE;
  v_cfg   jsonb;
  v_rent  jsonb;
  v_busy  integer;
  v_units integer;
  v_new   text := CASE WHEN p_accept THEN 'confirmed' ELSE 'declined' END;
  d       date;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = v_me AND v_me IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes -> 'booking', attributes -> 'rental' INTO v_cfg, v_rent
    FROM core.nodes WHERE id = b.listing_id FOR UPDATE;
  SELECT * INTO b FROM core.bookings WHERE id = p_booking FOR UPDATE;
  IF b.status <> 'pending' THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez: %', b.status USING ERRCODE = '22023';
  END IF;
  IF p_accept THEN
    IF b.kind = 'rental' THEN
      IF b.ends_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      SELECT greatest(1, least(50, coalesce((e ->> 'units')::int, 1))) INTO v_units
        FROM jsonb_array_elements(coalesce(v_rent -> 'items', '[]'::jsonb)) e
       WHERE e ->> 'name' = b.services -> 0 ->> 'name' LIMIT 1;
      v_units := coalesce(v_units, 1);
      FOR d IN SELECT generate_series((b.starts_at AT TIME ZONE 'Europe/Istanbul')::date,
                                      ((b.ends_at AT TIME ZONE 'Europe/Istanbul')::date - 1), interval '1 day')::date LOOP
        SELECT count(*) INTO v_busy FROM core.bookings x
         WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.kind = 'rental' AND x.status = 'confirmed'
           AND x.services -> 0 ->> 'name' = b.services -> 0 ->> 'name'
           AND x.starts_at < (d + 1)::timestamp AT TIME ZONE 'Europe/Istanbul'
           AND x.ends_at > d::timestamp AT TIME ZONE 'Europe/Istanbul';
        IF v_busy >= v_units THEN
          RAISE EXCEPTION 'bu tarih dolu' USING ERRCODE = '23P01';
        END IF;
      END LOOP;
    ELSE
      IF b.starts_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      IF b.resource IS NOT NULL THEN
        IF EXISTS (SELECT 1 FROM core.bookings x
                    WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.kind = 'slot' AND x.status = 'confirmed'
                      AND x.resource ->> 'key' = b.resource ->> 'key'
                      AND x.starts_at < b.ends_at AND x.ends_at > b.starts_at) THEN
          RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
        END IF;
      ELSE
        SELECT count(*) INTO v_busy FROM core.bookings x
         WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.kind = 'slot' AND x.status = 'confirmed'
           AND x.starts_at < b.ends_at AND x.ends_at > b.starts_at;
        IF v_busy >= greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1))) THEN
          RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
        END IF;
      END IF;
    END IF;
  END IF;
  UPDATE core.bookings SET status = v_new, decided_at = now() WHERE id = b.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (b.customer_id,
          (SELECT id FROM core.intents WHERE id = b.customer_intent_id AND owner_id = b.customer_id),
          'user', v_me, 'platform', 'inbound', 'booking_' || v_new,
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (b.customer_id, 'notify_owner', jsonb_build_object('booking_id', b.id));
  RETURN v_new;
END $$;

-- Herkese açık kiralama doluluğu: hangi şey hangi günlerde tutuluyor (kim kiraladı görünmez).
CREATE OR REPLACE FUNCTION core.rental_busy(p_listing uuid, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (starts_at timestamptz, ends_at timestamptz, item text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT b.starts_at, b.ends_at, b.services -> 0 ->> 'name' FROM core.bookings b
    JOIN core.nodes l ON l.id = b.listing_id
   WHERE b.listing_id = p_listing AND l.visibility = 'public' AND l.status = 'active'
     AND core.rental_holds(b) AND b.starts_at < p_to AND b.ends_at > p_from
     AND p_to - p_from <= interval '124 days'
$$;

REVOKE ALL ON FUNCTION core.request_rental(uuid, text, date, date, jsonb, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.decide_booking(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.rental_busy(uuid, timestamptz, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.request_rental(uuid, text, date, date, jsonb, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.decide_booking(uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.rental_busy(uuid, timestamptz, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.rental_holds(core.bookings) TO n3_app, n3_worker;

COMMIT;
