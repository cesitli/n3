-- =============================================================================
-- N3 005: İşletme randevu sayfası ve randevu istekleri (Sözleşmeler 8: create_hold, confirm_booking)
--
-- Randevu sayfası yeni tablo değildir: işletme sahibinin yayındaki 'listing' düğümüdür
-- (visibility='public'); attributes.booking içinde sahibinin onayladığı hizmetler, çalışma
-- günleri/saatleri, aynı anda kaç müşteri (kapasite) ve kaç gün ilerisine randevu alınacağı durur.
--
-- core.bookings: müşterinin bir saate randevu isteği. owner_id = işletme sahibi, customer_id = isteyen.
--   - pending  : işletmenin cevabını bekler; hold_until'e kadar o saati tutar (en çok 24 saat)
--   - confirmed: işletme onayladı (son karar insanda; otomatik onay yok)
--   - declined / cancelled
-- Çifte randevuyu çekirdek engeller: istek ve onay, sayfa düğümü kilitlenerek (FOR UPDATE) sırayla
-- işlenir; aynı saatte kapasite dolmuşsa 23P01 (exclusion_violation) döner. Saat, gün ve hizmet süresi
-- istemciden değil sayfanın kendi ayarından hesaplanır.
--
-- Okuma: iki taraf da kendi kaydını görür (RLS). Yazma yalnız aşağıdaki fonksiyonlarla.
-- Herkese açık müsaitlik (core.booking_busy) yalnız dolu saat aralıklarını verir; kim olduğu görünmez.
--
-- Çalıştırma (süper kullanıcıyla, 001-003'ten sonra, bir kez):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/005_bookings.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE core.bookings (
  id                 uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id           uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id         uuid NOT NULL,
  customer_id        uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  customer_intent_id uuid,
  services           jsonb NOT NULL CHECK (jsonb_typeof(services) = 'array'
                                           AND jsonb_array_length(services) BETWEEN 1 AND 5),
  starts_at          timestamptz NOT NULL,
  ends_at            timestamptz NOT NULL,
  status             text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','confirmed','declined','cancelled')),
  hold_until         timestamptz NOT NULL,
  contact            jsonb NOT NULL CHECK (jsonb_typeof(contact) = 'object' AND pg_column_size(contact) < 2048),
  decided_at         timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at > starts_at AND ends_at - starts_at <= interval '8 hours'),
  CHECK (customer_id <> owner_id),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX bookings_listing_time_idx ON core.bookings (listing_id, starts_at)
  WHERE status IN ('pending','confirmed');
CREATE INDEX bookings_owner_idx    ON core.bookings (owner_id, starts_at DESC);
CREATE INDEX bookings_customer_idx ON core.bookings (customer_id, starts_at DESC);
CREATE TRIGGER bookings_touch BEFORE UPDATE ON core.bookings
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

ALTER TABLE core.bookings ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.bookings FORCE ROW LEVEL SECURITY;
CREATE POLICY bookings_select ON core.bookings FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR customer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.bookings TO n3_app, n3_worker;

-- Saati tutan (kapasiteden düşen) kayıtlar: onaylı ya da süresi dolmamış bekleyen.
CREATE FUNCTION core.booking_holds(b core.bookings) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT b.status = 'confirmed' OR (b.status = 'pending' AND b.hold_until > now())
$$;

-- Sayfanın ayarına göre bu saat randevuya açık mı (gün, açılış-kapanış, ara, adım, ileri/geri sınır).
CREATE FUNCTION core.booking_slot_ok(p_cfg jsonb, p_starts timestamptz, p_minutes integer) RETURNS boolean
LANGUAGE plpgsql STABLE AS $$
DECLARE
  t      timestamp := p_starts AT TIME ZONE 'Europe/Istanbul';
  m0     integer := extract(hour FROM t)::int * 60 + extract(minute FROM t)::int;
  m1     integer := m0 + p_minutes;
  v_open integer := split_part(p_cfg ->> 'open', ':', 1)::int * 60 + split_part(p_cfg ->> 'open', ':', 2)::int;
  v_close integer := split_part(p_cfg ->> 'close', ':', 1)::int * 60 + split_part(p_cfg ->> 'close', ':', 2)::int;
  v_step integer := coalesce((p_cfg ->> 'step')::int, 30);
  b0 integer; b1 integer;
BEGIN
  IF extract(second FROM t) <> 0 OR NOT (p_cfg -> 'days') @> to_jsonb(extract(isodow FROM t)::int) THEN
    RETURN false;
  END IF;
  IF m0 < v_open OR m1 > v_close OR (m0 - v_open) % v_step <> 0 THEN
    RETURN false;
  END IF;
  IF p_cfg ? 'break' AND jsonb_typeof(p_cfg -> 'break') = 'object' THEN
    b0 := split_part(p_cfg #>> '{break,from}', ':', 1)::int * 60 + split_part(p_cfg #>> '{break,from}', ':', 2)::int;
    b1 := split_part(p_cfg #>> '{break,to}', ':', 1)::int * 60 + split_part(p_cfg #>> '{break,to}', ':', 2)::int;
    IF m0 < b1 AND m1 > b0 THEN
      RETURN false;
    END IF;
  END IF;
  IF p_starts < now() + make_interval(mins => coalesce((p_cfg ->> 'min_notice')::int, 60))
     OR p_starts > now() + make_interval(days => coalesce((p_cfg ->> 'horizon_days')::int, 14)) THEN
    RETURN false;
  END IF;
  RETURN true;
END $$;

-- Müşteri: randevu isteği (create_hold). Dönüş: randevu id'si.
CREATE FUNCTION core.request_booking(p_listing uuid, p_services jsonb, p_starts timestamptz,
                                     p_contact jsonb, p_intent uuid DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me      uuid := core.current_owner();
  l         core.nodes%ROWTYPE;
  v_cfg     jsonb;
  v_names   text[];
  v_svc     jsonb := '[]'::jsonb;
  v_minutes integer := 0;
  v_ends    timestamptz;
  v_cap     integer;
  v_busy    integer;
  v_id      uuid;
  v_intent  uuid;
  s         jsonb;
  n         text;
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
  IF jsonb_typeof(p_services) IS DISTINCT FROM 'array' OR jsonb_array_length(p_services) NOT BETWEEN 1 AND 5 THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;

  -- Sayfa kilitlenir: aynı sayfaya gelen istek/onaylar sırayla işlenir (çifte randevu olmaz).
  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND jsonb_typeof(attributes -> 'booking') = 'object'
     AND (attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'randevu sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'booking';

  -- Hizmetler ve süreleri sayfanın kendi listesinden (istemciden gelen süre kullanılmaz)
  SELECT array_agg(DISTINCT x) INTO v_names FROM jsonb_array_elements_text(p_services) x;
  IF coalesce(array_length(v_names, 1), 0) <> jsonb_array_length(p_services) THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  FOREACH n IN ARRAY v_names LOOP
    SELECT e INTO s FROM jsonb_array_elements(v_cfg -> 'services') e WHERE e ->> 'name' = n LIMIT 1;
    IF s IS NULL THEN
      RAISE EXCEPTION 'hizmet bulunamadi: %', n USING ERRCODE = '22023';
    END IF;
    v_minutes := v_minutes + (s ->> 'minutes')::int;
    v_svc := v_svc || jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
               'name', s ->> 'name', 'minutes', (s ->> 'minutes')::int, 'price_try', s -> 'price_try')));
    s := NULL;
  END LOOP;
  IF v_minutes > 480 OR NOT core.booking_slot_ok(v_cfg, p_starts, v_minutes) THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  v_ends := p_starts + make_interval(mins => v_minutes);

  -- Aynı kişi aynı sayfada en çok 2 bekleyen istek tutabilir (saat kapatma kötüye kullanımı)
  IF (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me
        AND b.status = 'pending' AND b.hold_until > now()) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  v_cap := greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1)));
  SELECT count(*) INTO v_busy FROM core.bookings b
   WHERE b.listing_id = l.id AND core.booking_holds(b) AND b.starts_at < v_ends AND b.ends_at > p_starts;
  IF v_busy >= v_cap THEN
    RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
  END IF;

  INSERT INTO core.bookings (owner_id, listing_id, customer_id, customer_intent_id, services, starts_at, ends_at,
                             hold_until, contact)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_svc, p_starts, v_ends,
          least(p_starts, now() + interval '24 hours'),
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', '')))
  RETURNING id INTO v_id;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'booking_requested',
          jsonb_build_object('booking_id', v_id, 'listing_id', l.id, 'starts_at', p_starts,
                             'services', v_svc), false);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('booking_id', v_id));
  RETURN v_id;
END $$;

-- İşletme: onay (confirm_booking) ya da ret. Onayda kapasite yeniden denetlenir.
CREATE FUNCTION core.decide_booking(p_booking uuid, p_accept boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me   uuid := core.current_owner();
  b      core.bookings%ROWTYPE;
  v_cfg  jsonb;
  v_busy integer;
  v_new  text := CASE WHEN p_accept THEN 'confirmed' ELSE 'declined' END;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = v_me AND v_me IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes -> 'booking' INTO v_cfg FROM core.nodes WHERE id = b.listing_id FOR UPDATE;
  SELECT * INTO b FROM core.bookings WHERE id = p_booking FOR UPDATE;
  IF b.status <> 'pending' THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez: %', b.status USING ERRCODE = '22023';
  END IF;
  IF p_accept THEN
    IF b.starts_at <= now() THEN
      RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
    END IF;
    SELECT count(*) INTO v_busy FROM core.bookings x
     WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.status = 'confirmed'
       AND x.starts_at < b.ends_at AND x.ends_at > b.starts_at;
    IF v_busy >= greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1))) THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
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

-- İki taraf da gelecekteki randevuyu iptal edebilir.
CREATE FUNCTION core.cancel_booking(p_booking uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  b       core.bookings%ROWTYPE;
  v_other uuid;
BEGIN
  SELECT * INTO b FROM core.bookings
   WHERE id = p_booking AND v_me IS NOT NULL AND v_me IN (owner_id, customer_id) FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF b.status NOT IN ('pending','confirmed') OR b.starts_at <= now() THEN
    RAISE EXCEPTION 'randevu iptal edilemez' USING ERRCODE = '22023';
  END IF;
  UPDATE core.bookings SET status = 'cancelled', decided_at = now() WHERE id = b.id;
  v_other := CASE WHEN v_me = b.owner_id THEN b.customer_id ELSE b.owner_id END;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_other, 'user', v_me, 'platform', 'inbound', 'booking_cancelled',
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at,
                             'by', CASE WHEN v_me = b.owner_id THEN 'business' ELSE 'customer' END));
  RETURN 'cancelled';
END $$;

-- Herkese açık müsaitlik: yalnız dolu aralıklar (kim, hangi hizmet görünmez).
CREATE FUNCTION core.booking_busy(p_listing uuid, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (starts_at timestamptz, ends_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT b.starts_at, b.ends_at FROM core.bookings b
    JOIN core.nodes l ON l.id = b.listing_id
   WHERE b.listing_id = p_listing AND l.visibility = 'public' AND l.status = 'active'
     AND core.booking_holds(b) AND b.starts_at < p_to AND b.ends_at > p_from
     AND p_to - p_from <= interval '62 days'
$$;

REVOKE ALL ON FUNCTION core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.decide_booking(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.cancel_booking(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.booking_busy(uuid, timestamptz, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.decide_booking(uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.cancel_booking(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_busy(uuid, timestamptz, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_holds(core.bookings) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.booking_slot_ok(jsonb, timestamptz, integer) TO n3_app;

RESET ROLE;
COMMIT;
