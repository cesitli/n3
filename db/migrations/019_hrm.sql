-- =============================================================================
-- 019 — İK: ekibin izinleri ve işletmenin kapalı günleri; çalışma planı.
--
-- Çalışma planı (vardiya) ayrı bir tablo değildir: ekipteki her kişinin günleri ve saatleri zaten sayfanın
-- randevu ayarındadır (011 resources[].days/open/close). Bu migration yalnız istisnayı ekler: izin ve tatil.
--
-- core.staff_leaves: bir kişinin (resource_key) ya da bütün işletmenin (resource_key NULL, "kapalı") gün
-- aralığı. Sahip doğrudan ekler (onaylı); ekibe bağlı çalışan (016 members.resource_key) ister, sahip ya da
-- "hrm.write" izinli üye onaylar/reddeder. Kendi isteğini kimse onaylayamaz. Sebep metni tutulmaz: yalnız tür
-- (yıllık, mazeret, diğer, kapalı). Sağlık bilgisi (rapor) istenmez ve yazılmaz (KVKK özel nitelikli veri).
--
-- Onaylı izinler sayfanın randevu ayarına günler olarak işlenir (attributes.booking.off ve
-- resources[].off; core.leave_sync). core.booking_slot_ok bu günleri kapatır; böylece müşteri o gün o kişiyi
-- (ya da işletmeyi) seçemez ve core.request_booking aynı kuralla reddeder. Sayfa yeniden kaydedilince ayar
-- yeniden yazıldığı için uygulama kayıttan sonra core.leave_apply çağırır.
--
-- Mevcut randevular kendiliğinden iptal edilmez: izin onaylanırken o günlerdeki randevu sayısı döner,
-- sahip müşteriyle kendisi konuşur.
--
-- Çalıştırma (018'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/019_hrm.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.staff_leaves (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme sahibi
  listing_id   uuid NOT NULL,
  resource_key text CHECK (resource_key IS NULL OR resource_key ~ '^[a-z0-9_]{1,40}$'),   -- NULL: işletme kapalı
  starts_on    date NOT NULL,
  ends_on      date NOT NULL,
  kind         text NOT NULL CHECK (kind IN ('annual', 'excuse', 'other', 'closed')),
  status       text NOT NULL DEFAULT 'requested' CHECK (status IN ('requested', 'approved', 'rejected', 'cancelled')),
  member_ref   uuid REFERENCES core.members(id) ON DELETE SET NULL,          -- isteyen üyelik (sahip eklediyse NULL)
  decided_by   uuid,
  decided_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_on >= starts_on AND ends_on - starts_on <= 60),
  CHECK ((resource_key IS NULL) = (kind = 'closed')),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS staff_leaves_listing_idx ON core.staff_leaves (listing_id, ends_on)
  WHERE status IN ('requested', 'approved');
ALTER TABLE core.staff_leaves ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.staff_leaves FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS staff_leaves_select ON core.staff_leaves;
CREATE POLICY staff_leaves_select ON core.staff_leaves FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.staff_leaves TO n3_app, n3_worker;

-- Kapalı günler: sayfa (off) ve kişi (resources[].off). Kişinin ayarı sayfanınkinin üstüne yazılırken
-- kapalı günler birleşir.
CREATE OR REPLACE FUNCTION core.booking_res_cfg(p_cfg jsonb, p_res jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_cfg || jsonb_strip_nulls(jsonb_build_object(
    'days',  CASE WHEN jsonb_typeof(p_res -> 'days') = 'array' AND jsonb_array_length(p_res -> 'days') > 0
                  THEN p_res -> 'days' END,
    'open',  CASE WHEN coalesce(p_res ->> 'open', '')  ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN p_res -> 'open' END,
    'close', CASE WHEN coalesce(p_res ->> 'close', '') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN p_res -> 'close' END,
    'off',   CASE WHEN jsonb_typeof(p_res -> 'off') = 'array'
                  THEN CASE WHEN jsonb_typeof(p_cfg -> 'off') = 'array' THEN (p_cfg -> 'off') || (p_res -> 'off')
                            ELSE p_res -> 'off' END END))
$$;

-- 005'teki kural + kapalı günler (off: "YYYY-MM-DD" listesi, İstanbul saatine göre gün).
CREATE OR REPLACE FUNCTION core.booking_slot_ok(p_cfg jsonb, p_starts timestamptz, p_minutes integer) RETURNS boolean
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
  IF jsonb_typeof(p_cfg -> 'off') = 'array' AND (p_cfg -> 'off') ? to_char(t, 'YYYY-MM-DD') THEN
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

-- Bir kişinin (ya da p_res NULL: işletmenin) bugünden itibaren onaylı izin günleri (en çok 90 gün ileri).
CREATE OR REPLACE FUNCTION core.leave_days(p_listing uuid, p_res text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH today AS (SELECT (now() AT TIME ZONE 'Europe/Istanbul')::date AS d)
  SELECT coalesce(jsonb_agg(x.d ORDER BY x.d), '[]'::jsonb) FROM (
    SELECT DISTINCT to_char(g, 'YYYY-MM-DD') AS d
      FROM core.staff_leaves l, today,
           generate_series(greatest(l.starts_on, today.d)::timestamp, least(l.ends_on, today.d + 90)::timestamp,
                           interval '1 day') g
     WHERE l.listing_id = p_listing AND l.status = 'approved' AND l.ends_on >= today.d
       AND l.resource_key IS NOT DISTINCT FROM p_res
     ORDER BY 1 LIMIT 120) x
$$;

-- Onaylı izinleri sayfanın randevu ayarına işler. Dışarı açılmaz (core.leave_apply sahibi denetler).
CREATE OR REPLACE FUNCTION core.leave_sync(p_listing uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_attrs jsonb;
  v_b     jsonb;
  v_page  jsonb;
  v_res   jsonb;
BEGIN
  SELECT attributes INTO v_attrs FROM core.nodes WHERE id = p_listing AND kind = 'listing' FOR UPDATE;
  IF v_attrs IS NULL OR jsonb_typeof(v_attrs -> 'booking') IS DISTINCT FROM 'object' THEN
    RETURN;
  END IF;
  v_b := v_attrs -> 'booking';
  v_page := core.leave_days(p_listing, NULL);
  v_b := CASE WHEN v_page = '[]'::jsonb THEN v_b - 'off' ELSE jsonb_set(v_b, '{off}', v_page) END;
  IF jsonb_typeof(v_b -> 'resources') = 'array' THEN
    SELECT coalesce(jsonb_agg(CASE WHEN z.dd = '[]'::jsonb OR x.r ->> 'key' IS NULL THEN x.r - 'off'
                                   ELSE jsonb_set(x.r, '{off}', z.dd) END ORDER BY x.i), '[]'::jsonb)
      INTO v_res
      FROM jsonb_array_elements(v_b -> 'resources') WITH ORDINALITY x(r, i),
           LATERAL (SELECT core.leave_days(p_listing, x.r ->> 'key') AS dd) z;
    v_b := jsonb_set(v_b, '{resources}', v_res);
  END IF;
  IF v_b IS DISTINCT FROM v_attrs -> 'booking' THEN
    UPDATE core.nodes SET attributes = jsonb_set(attributes, '{booking}', v_b) WHERE id = p_listing;
  END IF;
END $$;

-- Sahip: sayfayı kaydettikten sonra izinleri yeniden işler (sayfa ayarı yeniden yazılmıştır).
CREATE OR REPLACE FUNCTION core.leave_apply(p_listing uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = core.current_owner() AND kind = 'listing') THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.leave_sync(p_listing);
END $$;

-- Aralık denetimi (ekleme ve istek ortak): kişi sayfada var mı, tarih makul mü, çakışan izin var mı.
CREATE OR REPLACE FUNCTION core.leave_check(p_listing uuid, p_res text, p_from date, p_to date) RETURNS void
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
BEGIN
  IF p_from IS NULL OR p_to IS NULL OR p_to < p_from OR p_to - p_from > 60
     OR p_from < v_today OR p_from > v_today + 366 THEN
    RAISE EXCEPTION 'tarih gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_res IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM core.nodes n, jsonb_array_elements(coalesce(n.attributes #> '{booking,resources}', '[]')) r
        WHERE n.id = p_listing AND r ->> 'key' = p_res) THEN
    RAISE EXCEPTION 'ekipte bu kisi yok' USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM core.staff_leaves l
              WHERE l.listing_id = p_listing AND l.status IN ('requested', 'approved')
                AND l.resource_key IS NOT DISTINCT FROM p_res AND l.starts_on <= p_to AND l.ends_on >= p_from) THEN
    RAISE EXCEPTION 'bu gunlerde zaten izin var' USING ERRCODE = '23P01';
  END IF;
END $$;

-- O günlerde onaylı/bekleyen randevu sayısı (kişinin ya da kapalıysa bütün işletmenin).
CREATE OR REPLACE FUNCTION core.leave_conflicts(p_listing uuid, p_res text, p_from date, p_to date) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT count(*)::int FROM core.bookings b
   WHERE b.listing_id = p_listing AND core.booking_holds(b)
     AND (p_res IS NULL OR b.resource ->> 'key' = p_res)
     AND (b.starts_at AT TIME ZONE 'Europe/Istanbul')::date BETWEEN p_from AND p_to
$$;

-- Sahip: izin ya da kapalı gün ekler (onaylı). Dönüş: id ve o günlerdeki randevu sayısı.
CREATE OR REPLACE FUNCTION core.leave_add(p_listing uuid, p_res text, p_from date, p_to date, p_kind text,
                                          OUT id uuid, OUT conflicts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = p_listing AND n.owner_id = v_me AND n.kind = 'listing') THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.nodes n WHERE n.id = p_listing FOR UPDATE;
  IF (SELECT count(*) FROM core.staff_leaves l WHERE l.listing_id = p_listing AND l.status IN ('requested', 'approved')
        AND l.ends_on >= (now() AT TIME ZONE 'Europe/Istanbul')::date) >= 100 THEN
    RAISE EXCEPTION 'izin siniri' USING ERRCODE = '54000';
  END IF;
  PERFORM core.leave_check(p_listing, p_res, p_from, p_to);
  INSERT INTO core.staff_leaves (owner_id, listing_id, resource_key, starts_on, ends_on, kind, status, decided_by, decided_at)
  VALUES (v_me, p_listing, p_res, p_from, p_to, CASE WHEN p_res IS NULL THEN 'closed' ELSE p_kind END,
          'approved', v_me, now())
  RETURNING staff_leaves.id INTO id;
  PERFORM core.leave_sync(p_listing);
  conflicts := core.leave_conflicts(p_listing, p_res, p_from, p_to);
END $$;

-- Karar tek yerde: sahip ve "hrm.write" izinli üye aynı kuralı kullanır. Dışarı açılmaz.
CREATE OR REPLACE FUNCTION core.leave_decide_as(p_business uuid, p_actor uuid, p_leave uuid, p_approve boolean,
                                                OUT status text, OUT conflicts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE l core.staff_leaves%ROWTYPE;
BEGIN
  SELECT * INTO l FROM core.staff_leaves s WHERE s.id = p_leave AND s.owner_id = p_business FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'izin bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF l.status <> 'requested' THEN
    RAISE EXCEPTION 'izin zaten yanitlandi' USING ERRCODE = '55000';
  END IF;
  IF l.member_ref IS NOT NULL AND EXISTS (SELECT 1 FROM core.members m WHERE m.id = l.member_ref AND m.member_id = p_actor) THEN
    RAISE EXCEPTION 'kendi istegini onaylayamazsin' USING ERRCODE = '42501';
  END IF;
  UPDATE core.staff_leaves s SET status = CASE WHEN p_approve THEN 'approved' ELSE 'rejected' END,
         decided_by = p_actor, decided_at = now()
   WHERE s.id = p_leave RETURNING s.status INTO status;
  IF p_approve THEN
    PERFORM core.leave_sync(l.listing_id);
  END IF;
  conflicts := CASE WHEN p_approve THEN core.leave_conflicts(l.listing_id, l.resource_key, l.starts_on, l.ends_on) ELSE 0 END;
END $$;

CREATE OR REPLACE FUNCTION core.leave_decide(p_leave uuid, p_approve boolean, OUT status text, OUT conflicts integer)
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT * FROM core.leave_decide_as(core.current_owner(), core.current_owner(), p_leave, p_approve)
$$;

-- Sahip ya da isteyen üye: izni geri çeker (bitmemişse). Onaylıysa günler sayfadan kalkar.
CREATE OR REPLACE FUNCTION core.leave_cancel(p_leave uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  l    core.staff_leaves%ROWTYPE;
BEGIN
  SELECT * INTO l FROM core.staff_leaves s WHERE s.id = p_leave FOR UPDATE;
  IF NOT FOUND OR NOT (l.owner_id = v_me OR EXISTS (SELECT 1 FROM core.members m WHERE m.id = l.member_ref
                                                      AND m.member_id = v_me AND m.status = 'active')) THEN
    RAISE EXCEPTION 'izin bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF l.status NOT IN ('requested', 'approved') OR l.ends_on < (now() AT TIME ZONE 'Europe/Istanbul')::date THEN
    RAISE EXCEPTION 'bu izin artik degistirilemez' USING ERRCODE = '55000';
  END IF;
  UPDATE core.staff_leaves s SET status = 'cancelled', decided_by = v_me, decided_at = now() WHERE s.id = p_leave;
  IF l.status = 'approved' THEN
    PERFORM core.leave_sync(l.listing_id);
  END IF;
END $$;

-- Üye (ekipte bir kişiye bağlı çalışan): izin ister. En çok 5 açık istek.
CREATE OR REPLACE FUNCTION core.member_leave_request(p_member uuid, p_from date, p_to date, p_kind text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  m    core.members%ROWTYPE;
  v_id uuid;
BEGIN
  SELECT * INTO m FROM core.members x WHERE x.id = p_member AND x.member_id = core.current_owner() AND x.status = 'active'
     AND (x.access_until IS NULL OR x.access_until > now()) AND x.resource_key IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
  END IF;
  IF p_kind NOT IN ('annual', 'excuse', 'other') THEN
    RAISE EXCEPTION 'tur gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM 1 FROM core.nodes n WHERE n.id = m.listing_id FOR UPDATE;
  IF (SELECT count(*) FROM core.staff_leaves l WHERE l.member_ref = p_member AND l.status = 'requested') >= 5 THEN
    RAISE EXCEPTION 'izin siniri' USING ERRCODE = '54000';
  END IF;
  PERFORM core.leave_check(m.listing_id, m.resource_key, p_from, p_to);
  INSERT INTO core.staff_leaves (owner_id, listing_id, resource_key, starts_on, ends_on, kind, member_ref)
  VALUES (m.owner_id, m.listing_id, m.resource_key, p_from, p_to, p_kind, p_member)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Üye: izinler. "hrm.read"/"hrm.write" izinliyse işletmenin hepsi, değilse yalnız kendi kişisininkiler.
CREATE OR REPLACE FUNCTION core.member_leaves(p_member uuid)
RETURNS TABLE (id uuid, resource_key text, starts_on date, ends_on date, kind text, status text, mine boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  m   core.members%ROWTYPE;
  all_ boolean;
BEGIN
  SELECT * INTO m FROM core.members x WHERE x.id = p_member AND x.member_id = core.current_owner() AND x.status = 'active'
     AND (x.access_until IS NULL OR x.access_until > now());
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
  END IF;
  all_ := m.perms && ARRAY['hrm.read', 'hrm.write'];
  IF NOT all_ AND m.resource_key IS NULL THEN
    RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
  END IF;
  RETURN QUERY SELECT l.id, l.resource_key, l.starts_on, l.ends_on, l.kind, l.status, l.member_ref = p_member
    FROM core.staff_leaves l
   WHERE l.listing_id = m.listing_id AND l.owner_id = m.owner_id
     AND l.ends_on >= (now() AT TIME ZONE 'Europe/Istanbul')::date - 30
     AND l.status IN ('requested', 'approved', 'rejected')
     AND (all_ OR l.resource_key = m.resource_key OR l.resource_key IS NULL)
   ORDER BY l.status = 'requested' DESC, l.starts_on
   LIMIT 100;
END $$;

-- Üye ("hrm.write"): izin isteğini onaylar/reddeder.
CREATE OR REPLACE FUNCTION core.member_leave_decide(p_member uuid, p_leave uuid, p_approve boolean,
                                                    OUT status text, OUT conflicts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE m core.members%ROWTYPE := core.member_row(p_member, 'hrm.write');
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.staff_leaves l WHERE l.id = p_leave AND l.listing_id = m.listing_id) THEN
    RAISE EXCEPTION 'izin bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT d.status, d.conflicts INTO status, conflicts
    FROM core.leave_decide_as(m.owner_id, core.current_owner(), p_leave, p_approve) d;
END $$;

REVOKE ALL ON FUNCTION core.leave_days(uuid, text), core.leave_sync(uuid), core.leave_check(uuid, text, date, date),
  core.leave_conflicts(uuid, text, date, date), core.leave_decide_as(uuid, uuid, uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.leave_apply(uuid), core.leave_add(uuid, text, date, date, text),
  core.leave_decide(uuid, boolean), core.leave_cancel(uuid), core.member_leave_request(uuid, date, date, text),
  core.member_leaves(uuid), core.member_leave_decide(uuid, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.leave_apply(uuid), core.leave_add(uuid, text, date, date, text),
  core.leave_decide(uuid, boolean), core.leave_cancel(uuid), core.member_leave_request(uuid, date, date, text),
  core.member_leaves(uuid), core.member_leave_decide(uuid, uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.booking_res_cfg(jsonb, jsonb), core.booking_slot_ok(jsonb, timestamptz, integer) TO n3_app;

COMMIT;
