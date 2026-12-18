-- =============================================================================
-- 011 — Ekip ve kaynaklar: randevuda kişi/kaynak seçimi (usta, uzman, saha, oda, araç...).
--
-- Sayfanın randevu ayarına (listing attributes.booking) isteğe bağlı "resources" listesi eklenir:
--   [{"key": "ayse", "name": "Ayşe", "title": "Usta", "skills": ["Saç kesimi", ...],
--     "days": [1,2,3], "open": "10:00", "close": "18:00"}, ...]   (en çok 20)
--   - skills boşsa kaynak sayfanın bütün hizmetlerini verir. Seçenekli hizmette ("Saç kesimi · Uzun")
--     ana ad ("Saç kesimi") yeterlidir.
--   - days/open/close verilmezse sayfanın günleri ve saatleri geçerlidir.
--   - Kaynak varsa her kaynak aynı anda tek randevu alır (sayfanın "capacity" ayarı kullanılmaz).
-- Müşteri kaynak seçebilir ya da "Farketmez" der; o zaman o saatte boş ve o işi yapan ilk kaynak atanır.
-- Çakışma veritabanında denetlenir (sayfa kilitlenir; aynı kaynağa aynı saatte iki randevu olmaz).
--
-- Çalıştırma (005'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/011_booking_resources.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Randevunun kaynağı: anahtar + o anki görünen ad (sonradan adı değişse de kayıtta kalır).
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS resource jsonb;
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_resource_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_resource_chk CHECK (
  resource IS NULL OR (jsonb_typeof(resource) = 'object' AND coalesce(resource ->> 'key', '') ~ '^[a-z0-9_]{1,40}$'
                       AND length(coalesce(resource ->> 'name', '')) BETWEEN 1 AND 40));
CREATE INDEX IF NOT EXISTS bookings_listing_res_idx ON core.bookings (listing_id, (resource ->> 'key'), starts_at)
  WHERE status IN ('pending','confirmed') AND resource IS NOT NULL;

-- Kaynağın kendi günleri/saatleri sayfanın ayarının üstüne yazılır.
CREATE OR REPLACE FUNCTION core.booking_res_cfg(p_cfg jsonb, p_res jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_cfg || jsonb_strip_nulls(jsonb_build_object(
    'days',  CASE WHEN jsonb_typeof(p_res -> 'days') = 'array' AND jsonb_array_length(p_res -> 'days') > 0
                  THEN p_res -> 'days' END,
    'open',  CASE WHEN coalesce(p_res ->> 'open', '')  ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN p_res -> 'open' END,
    'close', CASE WHEN coalesce(p_res ->> 'close', '') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN p_res -> 'close' END))
$$;

-- Kaynak bu hizmetlerin hepsini veriyor mu? (skills boşsa hepsini verir)
CREATE OR REPLACE FUNCTION core.booking_res_can(p_res jsonb, p_names text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(jsonb_array_length(p_res -> 'skills'), 0) = 0
      OR NOT EXISTS (SELECT 1 FROM unnest(p_names) n
                      WHERE NOT (p_res -> 'skills') ? n AND NOT (p_res -> 'skills') ? split_part(n, ' · ', 1))
$$;

DROP FUNCTION IF EXISTS core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid);
-- Müşteri: randevu isteği (create_hold). p_resource: seçilen kaynağın anahtarı; NULL = farketmez.
CREATE OR REPLACE FUNCTION core.request_booking(p_listing uuid, p_services jsonb, p_starts timestamptz,
                                                p_contact jsonb, p_intent uuid DEFAULT NULL,
                                                p_resource text DEFAULT NULL)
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
  v_res     jsonb;
  v_pick    jsonb;
  v_any_ok  boolean := false;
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
  IF p_resource IS NOT NULL AND p_resource !~ '^[a-z0-9_]{1,40}$' THEN
    RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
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
  IF v_minutes > 480 THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  v_ends := p_starts + make_interval(mins => v_minutes);

  -- Aynı kişi aynı sayfada en çok 2 bekleyen istek tutabilir (saat kapatma kötüye kullanımı)
  IF (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me
        AND b.status = 'pending' AND b.hold_until > now()) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  IF jsonb_typeof(v_cfg -> 'resources') = 'array' AND jsonb_array_length(v_cfg -> 'resources') > 0 THEN
    -- Kaynaklı sayfa: istenen (ya da sıradaki) kaynak bu işi yapıyor, bu saatte çalışıyor ve boş olmalı.
    FOR v_res IN SELECT r FROM jsonb_array_elements(v_cfg -> 'resources') r
                  WHERE p_resource IS NULL OR r ->> 'key' = p_resource LOOP
      CONTINUE WHEN NOT core.booking_res_can(v_res, v_names)
                 OR NOT core.booking_slot_ok(core.booking_res_cfg(v_cfg, v_res), p_starts, v_minutes);
      v_any_ok := true;
      IF NOT EXISTS (SELECT 1 FROM core.bookings b
                      WHERE b.listing_id = l.id AND core.booking_holds(b) AND b.resource ->> 'key' = v_res ->> 'key'
                        AND b.starts_at < v_ends AND b.ends_at > p_starts) THEN
        v_pick := jsonb_build_object('key', v_res ->> 'key', 'name', left(v_res ->> 'name', 40));
        EXIT;
      END IF;
    END LOOP;
    IF NOT v_any_ok THEN
      RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
    END IF;
    IF v_pick IS NULL THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
    END IF;
  ELSE
    IF NOT core.booking_slot_ok(v_cfg, p_starts, v_minutes) THEN
      RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
    END IF;
    v_cap := greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1)));
    SELECT count(*) INTO v_busy FROM core.bookings b
     WHERE b.listing_id = l.id AND core.booking_holds(b) AND b.starts_at < v_ends AND b.ends_at > p_starts;
    IF v_busy >= v_cap THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
    END IF;
  END IF;

  INSERT INTO core.bookings (owner_id, listing_id, customer_id, customer_intent_id, services, starts_at, ends_at,
                             hold_until, contact, resource)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_svc, p_starts, v_ends,
          least(p_starts, now() + interval '24 hours'),
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', '')), v_pick)
  RETURNING id INTO v_id;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'booking_requested',
          jsonb_strip_nulls(jsonb_build_object('booking_id', v_id, 'listing_id', l.id, 'starts_at', p_starts,
                                               'services', v_svc, 'resource', v_pick)), false);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('booking_id', v_id));
  RETURN v_id;
END $$;

-- İşletme: onay ya da ret. Onayda çakışma yeniden denetlenir (kaynaklıysa o kaynak için).
CREATE OR REPLACE FUNCTION core.decide_booking(p_booking uuid, p_accept boolean) RETURNS text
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
    IF b.resource IS NOT NULL THEN
      IF EXISTS (SELECT 1 FROM core.bookings x
                  WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.status = 'confirmed'
                    AND x.resource ->> 'key' = b.resource ->> 'key'
                    AND x.starts_at < b.ends_at AND x.ends_at > b.starts_at) THEN
        RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
      END IF;
    ELSE
      SELECT count(*) INTO v_busy FROM core.bookings x
       WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.status = 'confirmed'
         AND x.starts_at < b.ends_at AND x.ends_at > b.starts_at;
      IF v_busy >= greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1))) THEN
        RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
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

-- Herkese açık müsaitlik: dolu aralıklar ve hangi kaynağın dolu olduğu (müşteri, hizmet görünmez).
DROP FUNCTION IF EXISTS core.booking_busy(uuid, timestamptz, timestamptz);
CREATE FUNCTION core.booking_busy(p_listing uuid, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (starts_at timestamptz, ends_at timestamptz, resource text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT b.starts_at, b.ends_at, b.resource ->> 'key' FROM core.bookings b
    JOIN core.nodes l ON l.id = b.listing_id
   WHERE b.listing_id = p_listing AND l.visibility = 'public' AND l.status = 'active'
     AND core.booking_holds(b) AND b.starts_at < p_to AND b.ends_at > p_from
     AND p_to - p_from <= interval '62 days'
$$;

REVOKE ALL ON FUNCTION core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.decide_booking(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.booking_busy(uuid, timestamptz, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.decide_booking(uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_busy(uuid, timestamptz, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_res_cfg(jsonb, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_res_can(jsonb, text[]) TO n3_app;

COMMIT;
