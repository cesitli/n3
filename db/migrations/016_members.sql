-- =============================================================================
-- 016 — İşletme alanı: üyelik ve izinler (sahip, yönetici, çalışan, muhasebeci).
--
-- İşletme alanı = işletmenin yayındaki sayfası (listing). Sahip, sayfasına kişi davet eder; davet
-- bağlantısı (ham token saklanmaz, SHA-256) davet edilen kişinin hesabıyla kabul edilir.
-- Üyenin izinleri açık listedir (perms: "booking.read", "booking.write", "order.read" ...); hangi izinlerin
-- olduğu modül kaydından gelir (app/modules), veritabanı yalnız biçimi denetler. Rol (yönetici, çalışan,
-- muhasebeci) yalnız hazır izin setinin adıdır; karar izinle verilir.
--
-- RLS varsayılan-red kalır: üye işletme verisini tablodan okuyamaz; yalnız aşağıdaki SECURITY DEFINER
-- fonksiyonlarla, verilmiş izinle ve süre içinde (access_until) erişir. Çalışan bir ekip üyesine
-- (011 resources.key) bağlıysa yalnız kendi randevularını görür ve yanıtlar. Model izin veremez.
--
-- Çalıştırma (015'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/016_members.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.members (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id       uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme sahibi
  listing_id     uuid NOT NULL,                                               -- işletme alanı (sayfa)
  member_id      uuid REFERENCES core.nodes(id) ON DELETE CASCADE,            -- kabul edince
  label          text NOT NULL CHECK (length(label) BETWEEN 1 AND 40),        -- sahibin verdiği ad
  role           text NOT NULL CHECK (role IN ('manager', 'staff', 'accountant')),
  perms          text[] NOT NULL DEFAULT '{}' CHECK (cardinality(perms) <= 20
                   AND array_to_string(perms, ',') ~ '^([a-z_]{1,20}\.(read|write)(,|$))*$'),
  resource_key   text CHECK (resource_key IS NULL OR resource_key ~ '^[a-z0-9_]{1,40}$'),
  status         text NOT NULL DEFAULT 'invited' CHECK (status IN ('invited', 'active', 'revoked')),
  token_hash     bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),
  invite_expires timestamptz NOT NULL,
  access_until   timestamptz,                                                 -- süreli erişim (muhasebeci)
  created_at     timestamptz NOT NULL DEFAULT now(),
  accepted_at    timestamptz,
  revoked_at     timestamptz,
  CHECK (member_id IS NULL OR member_id <> owner_id),
  CHECK (status = 'invited' OR token_hash IS NULL),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS members_listing_idx ON core.members (listing_id) WHERE status <> 'revoked';
CREATE INDEX IF NOT EXISTS members_member_idx ON core.members (member_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS members_one_active ON core.members (listing_id, member_id) WHERE status = 'active';
ALTER TABLE core.members ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.members FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS members_select ON core.members;
CREATE POLICY members_select ON core.members FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR member_id = (SELECT core.current_owner()));
GRANT SELECT ON core.members TO n3_app, n3_worker;

-- Sahip: davet. Sayfa sahibin olmalı; bir sayfada en çok 30 açık üyelik/davet.
CREATE OR REPLACE FUNCTION core.member_invite(p_listing uuid, p_label text, p_role text, p_perms text[],
                                              p_resource text, p_token_hash bytea, p_access_until timestamptz)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_id uuid;
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = v_me AND kind = 'listing') THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.nodes WHERE id = p_listing FOR UPDATE;
  IF (SELECT count(*) FROM core.members WHERE listing_id = p_listing AND status <> 'revoked'
        AND (status = 'active' OR invite_expires > now())) >= 30 THEN
    RAISE EXCEPTION 'uye siniri' USING ERRCODE = '54000';
  END IF;
  IF p_access_until IS NOT NULL AND (p_access_until <= now() OR p_access_until > now() + interval '366 days') THEN
    RAISE EXCEPTION 'erisim suresi gecersiz' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.members (owner_id, listing_id, label, role, perms, resource_key, token_hash, invite_expires, access_until)
  VALUES (v_me, p_listing, p_label, p_role, p_perms, p_resource, p_token_hash, now() + interval '7 days', p_access_until)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Davet edilen: kabul. Kendi sayfasına üye olamaz; aynı sayfada tek etkin üyelik.
CREATE OR REPLACE FUNCTION core.member_accept(p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me uuid := core.current_owner();
  m    core.members%ROWTYPE;
BEGIN
  SELECT * INTO m FROM core.members WHERE token_hash = p_token_hash AND status = 'invited' FOR UPDATE;
  IF v_me IS NULL OR NOT FOUND OR m.invite_expires <= now() THEN
    RAISE EXCEPTION 'davet bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF m.owner_id = v_me THEN
    RAISE EXCEPTION 'kendi isletmene uye olamazsin' USING ERRCODE = '22023';
  END IF;
  UPDATE core.members SET status = 'revoked', revoked_at = now()
   WHERE listing_id = m.listing_id AND member_id = v_me AND status = 'active';
  UPDATE core.members SET member_id = v_me, status = 'active', accepted_at = now(), token_hash = NULL
   WHERE id = m.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (m.owner_id, 'user', v_me, 'platform', 'inbound', 'member_joined',
          jsonb_build_object('member', m.id, 'role', m.role));
  RETURN m.id;
END $$;

-- Davet bağlantısı açılınca: hangi işletme, hangi rol (kabul etmeden; token tüketilmez).
CREATE OR REPLACE FUNCTION core.member_peek(p_token_hash bytea)
RETURNS TABLE (business text, label text, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT n.name, m.label, m.role FROM core.members m JOIN core.nodes n ON n.id = m.listing_id
   WHERE m.token_hash = p_token_hash AND m.status = 'invited' AND m.invite_expires > now()
$$;

-- Sahip: rol/izin/süre değiştir.
CREATE OR REPLACE FUNCTION core.member_update(p_id uuid, p_role text, p_perms text[], p_resource text,
                                              p_access_until timestamptz) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
BEGIN
  IF p_access_until IS NOT NULL AND (p_access_until <= now() OR p_access_until > now() + interval '366 days') THEN
    RAISE EXCEPTION 'erisim suresi gecersiz' USING ERRCODE = '22023';
  END IF;
  UPDATE core.members SET role = p_role, perms = p_perms, resource_key = p_resource, access_until = p_access_until
   WHERE id = p_id AND owner_id = core.current_owner() AND status <> 'revoked';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'uye bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Sahip çıkarır ya da üye kendisi ayrılır.
CREATE OR REPLACE FUNCTION core.member_revoke(p_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  UPDATE core.members SET status = 'revoked', revoked_at = now(), token_hash = NULL
   WHERE id = p_id AND status <> 'revoked' AND v_me IS NOT NULL AND (owner_id = v_me OR member_id = v_me);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'uye bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Üyenin bu üyelikte bu izni var mı (etkin, süresi geçmemiş). Sahibin kendi işi için kullanılmaz.
CREATE OR REPLACE FUNCTION core.member_row(p_member uuid, p_perm text) RETURNS core.members
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE m core.members%ROWTYPE;
BEGIN
  SELECT * INTO m FROM core.members
   WHERE id = p_member AND member_id = core.current_owner() AND status = 'active'
     AND (access_until IS NULL OR access_until > now()) AND p_perm = ANY (perms);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
  END IF;
  RETURN m;
END $$;

-- Üye: işletmenin randevuları (çalışan bir ekip üyesine bağlıysa yalnız kendisininkiler).
CREATE OR REPLACE FUNCTION core.member_bookings(p_member uuid, p_limit integer DEFAULT 50)
RETURNS SETOF core.bookings
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE m core.members%ROWTYPE := core.member_row(p_member, 'booking.read');
BEGIN
  RETURN QUERY SELECT b.* FROM core.bookings b
   WHERE b.listing_id = m.listing_id AND b.owner_id = m.owner_id
     AND (m.resource_key IS NULL OR b.resource ->> 'key' = m.resource_key)
     AND b.starts_at > now() - interval '1 day'
   ORDER BY (b.status = 'pending' AND b.hold_until > now()) DESC, b.starts_at
   LIMIT greatest(1, least(p_limit, 100));
END $$;

-- Üye: randevuyu onayla/reddet (booking.write). Kural ve çakışma denetimi sahibinkiyle aynı.
CREATE OR REPLACE FUNCTION core.member_decide_booking(p_member uuid, p_booking uuid, p_accept boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE m core.members%ROWTYPE := core.member_row(p_member, 'booking.write');
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.bookings b WHERE b.id = p_booking AND b.listing_id = m.listing_id
                   AND (m.resource_key IS NULL OR b.resource ->> 'key' = m.resource_key)) THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  RETURN core.decide_booking_as(m.owner_id, core.current_owner(), p_booking, p_accept);
END $$;

-- Üye: işletmenin siparişleri (order.read).
CREATE OR REPLACE FUNCTION core.member_orders(p_member uuid, p_limit integer DEFAULT 50)
RETURNS SETOF core.shop_orders
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE m core.members%ROWTYPE := core.member_row(p_member, 'order.read');
BEGIN
  RETURN QUERY SELECT o.* FROM core.shop_orders o
   WHERE o.listing_id = m.listing_id AND o.owner_id = m.owner_id AND o.created_at > now() - interval '30 days'
   ORDER BY (o.status = 'pending' AND o.hold_until > now()) DESC, o.created_at DESC
   LIMIT greatest(1, least(p_limit, 100));
END $$;

-- Randevu kararı tek yerde: sahip (decide_booking) ve izinli üye (member_decide_booking) aynı kuralı kullanır.
-- Bu fonksiyon dışarı açılmaz.
CREATE OR REPLACE FUNCTION core.decide_booking_as(p_business uuid, p_actor uuid, p_booking uuid, p_accept boolean)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  b       core.bookings%ROWTYPE;
  v_cfg   jsonb;
  v_rent  jsonb;
  v_busy  integer;
  v_units integer;
  v_new   text := CASE WHEN p_accept THEN 'confirmed' ELSE 'declined' END;
  d       date;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = p_business AND p_business IS NOT NULL;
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
          'user', p_actor, 'platform', 'inbound', 'booking_' || v_new,
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (b.customer_id, 'notify_owner', jsonb_build_object('booking_id', b.id));
  RETURN v_new;
END $$;

CREATE OR REPLACE FUNCTION core.decide_booking(p_booking uuid, p_accept boolean) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$ SELECT core.decide_booking_as(core.current_owner(), core.current_owner(), p_booking, p_accept) $$;

REVOKE ALL ON FUNCTION core.decide_booking_as(uuid, uuid, uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_row(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_invite(uuid, text, text, text[], text, bytea, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_accept(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_peek(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_update(uuid, text, text[], text, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_revoke(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_bookings(uuid, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_decide_booking(uuid, uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.member_orders(uuid, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.decide_booking(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.member_invite(uuid, text, text, text[], text, bytea, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_accept(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_peek(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_update(uuid, text, text[], text, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_revoke(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_bookings(uuid, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_decide_booking(uuid, uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.member_orders(uuid, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.decide_booking(uuid, boolean) TO n3_app;

COMMIT;
