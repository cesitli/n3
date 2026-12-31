-- =============================================================================
-- 138 — Meslek belgesi: her meslekten kişi ve kurum belgesini kontrol ettirir (onay ücretsiz).
--
-- core.licenses     kişinin yazdığı belge: adı, numarası, veren kurum, varsa son günü. Güven yöneticisi veren kurumun kaydına
--                   bakar, gerekçeyle onaylar ya da reddeder. Süresi geçen belge kendiliğinden görünmez olur.
--                   Kişi de kurum da ekler (042'deki kurum rozetleri yalnız kuruma açıktır ve olduğu gibi durur).
-- type.license      107'deki alan genişler: {"label", "hint", "by", "url", "check"}. check=true: kanun, belge doğrulanmadan yayını
--                   yasaklıyor (ör. taşınmaz ticareti); sayfa belge onaylanınca yayına girer. Bugün yayında olan sayfa kapanmaz.
-- core.license_hints  meslekte hangi belge olur: bir kez vekilden öğrenilir, yalnız öneridir, yayını hiçbir zaman engellemez.
-- Kredi paketi      "for": ["licensed"]: yalnız belgesi onaylı hesabın alabildiği paket (ücretli üyelik); tutar ve haklar
--                   yönetim ekranındaki paket formundan verilir.
--
-- T.C. kimlik numarası alınmaz (11 haneli geçerli kimlik numarası reddedilir). Yapay zekâ belge onaylayamaz.
--
-- Çalıştırma (depo kökünden, 137'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/138_licenses.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.licenses (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  type_key    text CHECK (type_key ~ '^[a-z][a-z0-9_]{1,63}$'),              -- meslek; katalogda yoksa boş
  trade       text NOT NULL CHECK (length(trade) BETWEEN 2 AND 60),          -- kişinin yazdığı ya da seçtiği meslek
  label       text NOT NULL CHECK (length(label) BETWEEN 2 AND 80),          -- belgenin adı
  number      text NOT NULL CHECK (length(number) BETWEEN 2 AND 60),
  issuer      text NOT NULL CHECK (length(issuer) BETWEEN 2 AND 100),        -- veren kurum
  valid_until date,                                                          -- yoksa süresiz
  status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'rejected', 'revoked', 'withdrawn')),
  reason      text CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 300),
  decided_at  timestamptz,
  decided_by  uuid,                                                          -- denetim izi: bilerek FK yok
  seen_at     timestamptz,                                                   -- kişi kararı gördü
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS licenses_one_open ON core.licenses (owner_id, trade, lower(label)) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS licenses_pending_idx ON core.licenses (created_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS licenses_owner_idx ON core.licenses (owner_id);
CREATE INDEX IF NOT EXISTS licenses_number_idx ON core.licenses (upper(number));
ALTER TABLE core.licenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.licenses FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS licenses_own ON core.licenses;
CREATE POLICY licenses_own ON core.licenses FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.licenses FROM PUBLIC;
GRANT SELECT ON core.licenses TO n3_app, n3_worker;      -- yazma yalnız aşağıdaki işlevlerle

CREATE TABLE IF NOT EXISTS core.license_hints (
  type_key   text PRIMARY KEY CHECK (type_key ~ '^[a-z][a-z0-9_]{1,63}$'),
  hint       jsonb NOT NULL CHECK (jsonb_typeof(hint) = 'object'),           -- {"label", "by"}; {}: bu meslekte belge aranmıyor
  created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON core.license_hints FROM PUBLIC;
GRANT SELECT ON core.license_hints TO n3_app, n3_worker;

-- T.C. kimlik numarasının iki denetim hanesi tutuyor mu
CREATE OR REPLACE FUNCTION core.tckn_like(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT CASE WHEN p ~ '^[1-9][0-9]{10}$' THEN (
    SELECT ((7 * (d[1] + d[3] + d[5] + d[7] + d[9]) - (d[2] + d[4] + d[6] + d[8])) % 10 + 10) % 10 = d[10]
       AND (d[1] + d[2] + d[3] + d[4] + d[5] + d[6] + d[7] + d[8] + d[9] + d[10]) % 10 = d[11]
      FROM (SELECT string_to_array(regexp_replace(p, '(.)(?=.)', '\1,', 'g'), ',')::int[] AS d) x) ELSE false END
$$;

CREATE OR REPLACE FUNCTION core.license_claim(p_type text, p_trade text, p_label text, p_number text, p_issuer text, p_until date) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_id uuid;
  v_no text := btrim(coalesce(p_number, ''));
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF core.has_hidden_chars(concat_ws(' ', p_trade, p_label, p_number, p_issuer)) OR v_no !~ '[0-9]' OR core.tckn_like(regexp_replace(v_no, '\D', '', 'g'))
     OR (p_type IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_type)) THEN
    RAISE EXCEPTION 'gecersiz belge bilgisi' USING ERRCODE = '22023';
  END IF;
  IF p_until < (now() AT TIME ZONE 'Europe/Istanbul')::date THEN
    RAISE EXCEPTION 'belgenin suresi gecmis' USING ERRCODE = '22008';
  END IF;
  IF (SELECT count(*) FROM core.licenses WHERE owner_id = v_me AND created_at > now() - interval '1 day') >= 20 THEN
    RAISE EXCEPTION 'cok fazla istek' USING ERRCODE = '54000';
  END IF;
  -- Aynı belgenin bekleyen isteği varsa yenisi onun yerine geçer; onaylısı yenisi onaylanana kadar durur
  UPDATE core.licenses SET status = 'withdrawn', updated_at = now()
   WHERE owner_id = v_me AND status = 'pending' AND trade = btrim(p_trade) AND lower(label) = lower(btrim(p_label));
  INSERT INTO core.licenses (owner_id, type_key, trade, label, number, issuer, valid_until)
  VALUES (v_me, p_type, btrim(p_trade), btrim(p_label), v_no, btrim(p_issuer), p_until) RETURNING id INTO v_id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, 'user', coalesce(core.current_actor(), v_me), 'app', 'inbound', 'license_requested', jsonb_build_object('request', v_id));
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION core.license_withdraw(p_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  UPDATE core.licenses SET status = 'withdrawn', updated_at = now() WHERE id = p_id AND owner_id = v_me AND status <> 'withdrawn';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'belge bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, 'user', coalesce(core.current_actor(), v_me), 'app', 'inbound', 'license_withdrawn', jsonb_build_object('request', p_id));
END $$;

-- Kişi sonucu gördü: ana ekrandaki haber bir daha çıkmaz
CREATE OR REPLACE FUNCTION core.license_seen() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.licenses SET seen_at = now() WHERE owner_id = core.current_owner() AND decided_at IS NOT NULL AND seen_at IS NULL
$$;

-- Herkese açık yüz: onaylı ve süresi geçmemiş belgeler. Numara dönmez (sayfada yalnız sahibinin yazdığı numara görünür).
CREATE OR REPLACE FUNCTION core.licenses_public(p_owners uuid[])
RETURNS TABLE (owner_id uuid, type_key text, trade text, label text, issuer text, valid_until date, checked_on date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT l.owner_id, l.type_key, l.trade, l.label, l.issuer, l.valid_until, (l.decided_at AT TIME ZONE 'Europe/Istanbul')::date
    FROM core.licenses l
   WHERE l.owner_id = ANY (p_owners[1:200]) AND l.status = 'active'
     AND (l.valid_until IS NULL OR l.valid_until >= (now() AT TIME ZONE 'Europe/Istanbul')::date)
   ORDER BY l.decided_at
$$;

CREATE OR REPLACE FUNCTION core.licensed(p_owner uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM core.licenses_public(ARRAY[p_owner]))
$$;

-- Yönetim: bekleyenler önce. same: aynı numarayı yazan başka hesap sayısı.
CREATE OR REPLACE FUNCTION core.admin_licenses(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, owner_name text, owner_kind text, type_key text, trade text, label text, number text, issuer text, valid_until date,
               status text, reason text, created_at timestamptz, decided_at timestamptz, same bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT l.id, o.name, o.kind, l.type_key, l.trade, l.label, l.number, l.issuer, l.valid_until, l.status, l.reason, l.created_at, l.decided_at,
         (SELECT count(DISTINCT x.owner_id) FROM core.licenses x WHERE upper(x.number) = upper(l.number) AND x.owner_id <> l.owner_id AND x.status IN ('pending', 'active'))
    FROM core.licenses l JOIN core.nodes o ON o.id = l.owner_id
   WHERE l.status IN ('pending', 'active')
   ORDER BY (l.status = 'pending') DESC, CASE WHEN l.status = 'pending' THEN l.created_at END, l.decided_at DESC
   LIMIT least(greatest(p_limit, 1), 200);
END $$;

-- Kontrol bekleyen belge sayısı; yetkisi olmayana 0 (ana ekrandaki haber için)
CREATE OR REPLACE FUNCTION core.admin_licenses_pending() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'trust' = ANY (core.admin_me()) THEN (SELECT count(*) FROM core.licenses WHERE status = 'pending') ELSE 0 END
$$;

-- accept: onaylanır (yönetici belgenin son gününü kayıttan yazabilir); reject: reddedilir; revoke: onay geri alınır.
CREATE OR REPLACE FUNCTION core.admin_license_decide(p_id uuid, p_action text, p_reason text, p_until date DEFAULT NULL) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  l    core.licenses%ROWTYPE;
  v_st text;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO l FROM core.licenses WHERE id = p_id FOR UPDATE;
  IF NOT FOUND OR NOT ((p_action IN ('accept', 'reject') AND l.status = 'pending') OR (p_action = 'revoke' AND l.status = 'active')) THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_st := CASE p_action WHEN 'accept' THEN 'active' WHEN 'reject' THEN 'rejected' ELSE 'revoked' END;
  IF v_st = 'active' THEN
    IF coalesce(p_until, l.valid_until) < (now() AT TIME ZONE 'Europe/Istanbul')::date THEN
      RAISE EXCEPTION 'belgenin suresi gecmis' USING ERRCODE = '22023';
    END IF;
    -- Yenilenen belge eskisinin yerine geçer
    UPDATE core.licenses SET status = 'withdrawn', updated_at = now()
     WHERE owner_id = l.owner_id AND status = 'active' AND trade = l.trade AND lower(label) = lower(l.label) AND id <> l.id;
  END IF;
  UPDATE core.licenses SET status = v_st, reason = btrim(p_reason), decided_at = now(), decided_by = v_me, seen_at = NULL, updated_at = now(),
         valid_until = CASE WHEN v_st = 'active' THEN coalesce(p_until, valid_until) ELSE valid_until END WHERE id = l.id;
  -- Kayda belge numarası yazılmaz: kim, ne karar verdi, neden
  PERFORM core.admin_write_log(v_me, 'license.' || p_action, 'license', l.id, btrim(p_reason), jsonb_build_object('label', l.label, 'trade', l.trade));
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (l.owner_id, 'system', 'app', 'internal', 'license_' || v_st, jsonb_build_object('request', l.id, 'reason', btrim(p_reason)));
  RETURN v_st;
END $$;

CREATE OR REPLACE FUNCTION core.license_hint_save(p_type text, p_hint jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF jsonb_typeof(p_hint) IS DISTINCT FROM 'object' OR p_hint - ARRAY['label', 'by'] <> '{}'::jsonb OR core.has_hidden_chars(p_hint::text)
     OR length(coalesce(p_hint ->> 'label', '')) > 80 OR length(coalesce(p_hint ->> 'by', '')) > 100
     OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_type) THEN
    RAISE EXCEPTION 'gecersiz belge onerisi' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.license_hints (type_key, hint) VALUES (p_type, p_hint) ON CONFLICT (type_key) DO NOTHING;
END $$;

-- ---------------------------------------------------------------------------
-- Kredi paketi: yalnız belgesi onaylı hesabın alabildiği paket (091 ve 092'deki işlevler, yalnız "licensed" eklendi)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_package_extra_valid(e jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  k   text;
  mx  integer;
  r   jsonb;
BEGIN
  FOR k, mx IN VALUES ('name', 40), ('intro', 120), ('badge', 24) LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'string' OR length(btrim(e ->> k)) NOT BETWEEN 2 AND mx OR core.has_hidden_chars(e ->> k)) THEN
      RETURN false;
    END IF;
  END LOOP;
  FOREACH k IN ARRAY ARRAY['highlight', 'hidden', 'first'] LOOP
    IF e ? k AND e -> k <> 'true'::jsonb THEN
      RETURN false;
    END IF;
  END LOOP;
  FOREACH k IN ARRAY ARRAY['from', 'until'] LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'string' OR e ->> k !~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}$') THEN
      RETURN false;
    END IF;
    PERFORM (e ->> k)::date;
  END LOOP;
  IF (e ->> 'until')::date < (e ->> 'from')::date THEN
    RETURN false;
  END IF;
  IF e ? 'for' AND e -> 'for' NOT IN ('["person"]', '["org"]', '["licensed"]') THEN
    RETURN false;
  END IF;
  FOR k, mx IN VALUES ('limit', 100), ('stock', 100000), ('rights_days', 3650) LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'number' OR (e ->> k)::numeric NOT BETWEEN 1 AND mx OR (e ->> k)::numeric % 1 <> 0) THEN
      RETURN false;
    END IF;
  END LOOP;
  IF NOT e ? 'rights' THEN
    RETURN NOT e ? 'rights_days';
  END IF;
  IF jsonb_typeof(e -> 'rights') <> 'array' OR jsonb_array_length(e -> 'rights') NOT BETWEEN 1 AND 12 THEN
    RETURN false;
  END IF;
  FOR r IN SELECT value FROM jsonb_array_elements(e -> 'rights') LOOP
    IF jsonb_typeof(r) <> 'object' OR r - ARRAY['price_key', 'count', 'max_kurus'] <> '{}'::jsonb
       OR coalesce(r ->> 'price_key', '') !~ '^[a-z][a-z0-9_]{1,39}$' OR jsonb_typeof(r -> 'count') IS DISTINCT FROM 'number' THEN
      RETURN false;
    END IF;
    IF (r ->> 'count')::numeric NOT BETWEEN 1 AND 1000 OR (r ->> 'count')::numeric % 1 <> 0 THEN
      RETURN false;
    END IF;
    IF r ? 'max_kurus' AND (jsonb_typeof(r -> 'max_kurus') <> 'number' OR (r ->> 'max_kurus')::numeric NOT BETWEEN 1 AND 10000000
                            OR (r ->> 'max_kurus')::numeric % 1 <> 0) THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN (SELECT count(*) = count(DISTINCT (x ->> 'price_key', x ->> 'max_kurus')) FROM jsonb_array_elements(e -> 'rights') x);
EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
  RETURN false;
END $$;

CREATE OR REPLACE FUNCTION core.credit_package_block(p_owner uuid, e jsonb) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n    integer;
  v_open integer;
BEGIN
  IF e IS NULL THEN
    RETURN NULL;                       -- "packages" yazılmamış politika (075 öncesi)
  END IF;
  IF NOT core.credit_package_in_dates(e) THEN
    RETURN 'paket su an satista degil';
  END IF;
  IF e -> 'for' ? 'licensed' THEN      -- belgesi onaylı hesap (138): kişi ya da kurum
    IF NOT core.licensed(p_owner) THEN
      RETURN 'paket belgesi onayli hesaplara acik';
    END IF;
  ELSIF e ? 'for' AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_owner AND e -> 'for' ? kind) THEN
    RETURN 'paket bu hesap turune kapali';
  END IF;
  IF e ? 'first' AND EXISTS (SELECT 1 FROM core.payments WHERE owner_id = p_owner AND purpose = 'topup'
                                AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now()))) THEN
    RETURN 'paket yalniz ilk yuklemede alinir';
  END IF;
  IF e ? 'stock' AND core.credit_package_left(e) = 0 THEN
    RETURN 'paket tukendi';
  END IF;
  IF e ? 'limit' THEN
    -- İade edilen alım da sayılır: hakları kullanıp iade alarak sınır aşılmaz
    SELECT count(*) FILTER (WHERE status IN ('succeeded', 'review')), count(*) FILTER (WHERE status = 'created' AND expires_at > now())
      INTO v_n, v_open FROM core.payments
     WHERE owner_id = p_owner AND purpose = 'topup' AND amount_kurus = (e ->> 'amount_kurus')::int
       AND created_at >= coalesce((e ->> 'from')::date::timestamp AT TIME ZONE 'Europe/Istanbul', '-infinity');
    IF v_n >= (e ->> 'limit')::int THEN
      RETURN 'paket alim siniri doldu';
    ELSIF v_n + v_open >= (e ->> 'limit')::int THEN
      RETURN 'paket icin bekleyen odeme var';
    END IF;
  END IF;
  RETURN NULL;
END $$;

DO $$
DECLARE f text;
BEGIN
  REVOKE ALL ON FUNCTION core.licensed(uuid) FROM PUBLIC;
  REVOKE ALL ON FUNCTION core.tckn_like(text) FROM PUBLIC;
  FOREACH f IN ARRAY ARRAY['license_claim(text, text, text, text, text, date)', 'license_withdraw(uuid)', 'license_seen()', 'licenses_public(uuid[])',
    'admin_licenses(integer)', 'admin_licenses_pending()', 'admin_license_decide(uuid, text, text, date)', 'license_hint_save(text, jsonb)'] LOOP
    EXECUTE 'REVOKE ALL ON FUNCTION core.' || f || ' FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION core.' || f || ' TO n3_app';
  END LOOP;
  GRANT EXECUTE ON FUNCTION core.licenses_public(uuid[]) TO n3_worker;
END $$;

-- ---------------------------------------------------------------------------
-- Tohum: belgesi kanunda yazan meslekler (db/seed/catalog.json `license`)
-- ---------------------------------------------------------------------------
UPDATE core.nodes t SET attributes = t.attributes || jsonb_build_object('license', x.item -> 'license')
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE x.item ? 'license' AND t.owner_id IS NULL AND t.kind = 'type' AND t.name = x.item ->> 'key'
   AND t.attributes -> 'license' IS DISTINCT FROM x.item -> 'license';

RESET ROLE;
COMMIT;
