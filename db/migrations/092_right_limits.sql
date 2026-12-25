-- =============================================================================
-- 092 — Paket hakkının fiyat üst sınırı (091'in devamı; Anayasa 7.17).
--
-- Fiyat türe göre değişiyorsa "5 ilan" en ucuz türü de en pahalısını da kapsıyordu. Pakette hakka isteğe bağlı
-- "max_kurus" yazılır: hak yalnız ücreti bu tutara kadar olan yayında (ilan, sayfa, form, sponsorlu gün) kullanılır.
--   * Aynı kalem farklı sınırlarla birkaç kez yazılabilir (5 ilan 25 TL'ye kadar + 1 ilan 100 TL'ye kadar).
--   * Sınırı aşan yayında hak kullanılmaz, ücret her zamanki gibi krediden ya da ödemeyle alınır; fark hesabı yapılmaz.
--   * Siparişte o günkü fiyat kuralı da saklanır: fiyat sonradan artsa bile satın alındığında kapsanan tür kapsanır.
--   * Sınırsız hak (091'de satılanlar dahil) eskisi gibi her türde geçer.
--
-- Çalıştırma (depo klasöründen, 091'den sonra; tekrar çalıştırılabilir). 091 yeniden çalıştırılırsa bu da çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/092_right_limits.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.fee_grants ADD COLUMN IF NOT EXISTS max_kurus integer CHECK (max_kurus > 0);   -- boş: sınırsız
ALTER TABLE core.fee_grants ADD COLUMN IF NOT EXISTS rule jsonb;                                -- sınır varsa siparişteki fiyat kuralı
DROP INDEX IF EXISTS core.fee_grants_once;
CREATE UNIQUE INDEX fee_grants_once ON core.fee_grants (payment_id, price_key, coalesce(max_kurus, 0)) WHERE ref_id IS NULL;

-- 091'deki denetim; farkı "max_kurus"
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
  IF e ? 'for' AND e -> 'for' NOT IN ('["person"]', '["org"]') THEN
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

-- Bir fiyat kuralının bu temeldeki tutarı (sabit ve anahtara göre; yüzdeli kuralda NULL)
CREATE OR REPLACE FUNCTION core.fee_rule_amount(p_rule jsonb, p_basis jsonb) RETURNS integer
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE p_rule ->> 'kind'
    WHEN 'fixed' THEN (p_rule ->> 'amount_kurus')::int
    WHEN 'by_key' THEN coalesce(
      CASE WHEN p_rule ->> 'field' = 'type_key' THEN core.credit_type_amount(p_basis ->> 'type_key', p_rule -> 'amounts')
           ELSE (p_rule -> 'amounts' ->> (p_basis ->> (p_rule ->> 'field')))::int END, (p_rule ->> 'default_kurus')::int) END
$$;

-- Sipariş: sınırlı hakkın yanına o günkü kural yazılır (payments_bonus_set'ten sonra çalışır: tetikleyiciler ad sırasıyladır)
CREATE OR REPLACE FUNCTION core.payments_rights_rule() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.package ? 'rights' THEN
    NEW.package := jsonb_set(NEW.package, '{rights}', (
      SELECT jsonb_agg(CASE WHEN r ? 'max_kurus' AND n.attributes ? 'rule' THEN r || jsonb_build_object('rule', n.attributes -> 'rule') ELSE r END ORDER BY i)
        FROM jsonb_array_elements(NEW.package -> 'rights') WITH ORDINALITY x(r, i)
        LEFT JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'price' AND n.status = 'active' AND n.name = r ->> 'price_key'));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS payments_rights_rule ON core.payments;
CREATE TRIGGER payments_rights_rule BEFORE INSERT ON core.payments
  FOR EACH ROW EXECUTE FUNCTION core.payments_rights_rule();

CREATE OR REPLACE FUNCTION core.payments_rights_give() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  INSERT INTO core.fee_grants (owner_id, payment_id, price_key, qty, expires_at, max_kurus, rule)
  SELECT NEW.owner_id, NEW.id, r ->> 'price_key', (r ->> 'count')::int, now() + make_interval(days => (NEW.package ->> 'rights_days')::int),
         (r ->> 'max_kurus')::int, r -> 'rule'
    FROM jsonb_array_elements(NEW.package -> 'rights') r;
  RETURN NULL;
END $$;

-- İç: bu ücrette kullanılabilecek haklar, kullanım sırasıyla: süresi en yakın, sonra sınırı en düşük (geniş hak boşa gitmesin)
CREATE OR REPLACE FUNCTION core.fee_grants_for(p_owner uuid, p_key text, p_basis jsonb, p_amount integer)
RETURNS TABLE (grant_id uuid, total integer, kalan integer, ord bigint)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT l.grant_id, l.total, l.kalan, row_number() OVER (ORDER BY l.expires_at NULLS LAST, g.max_kurus NULLS LAST, l.created_at, l.grant_id)
    FROM core.fee_grants_left(p_owner) l JOIN core.fee_grants g ON g.id = l.grant_id
   WHERE l.price_key = p_key AND l.kalan > 0 AND (l.expires_at IS NULL OR l.expires_at > now())
     AND (g.max_kurus IS NULL OR p_amount <= g.max_kurus OR coalesce(core.fee_rule_amount(g.rule, p_basis) <= g.max_kurus, false))
$$;

-- Bu yayında kaç paket hakkım kullanılabilir; kullanılamıyorsa kalan hakların en yüksek sınırı (nedenini yazmak için)
CREATE OR REPLACE FUNCTION core.fee_rights_for(p_key text, p_basis jsonb DEFAULT NULL)
RETURNS TABLE (kalan integer, limit_kurus integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT sum(g.kalan) FROM core.credit_price_calc(p_key, p_basis) p,
                          LATERAL core.fee_grants_for(core.current_owner(), p_key, p_basis, p.amount_kurus) g), 0)::int,
         (SELECT max(g.max_kurus) FROM core.fee_grants_left(core.current_owner()) l JOIN core.fee_grants g ON g.id = l.grant_id
           WHERE l.price_key = p_key AND l.kalan > 0 AND (l.expires_at IS NULL OR l.expires_at > now()))
$$;

-- Kendi kaydımın sponsorlu gün hakkı (fiyat bu tür için kapalıysa 0)
CREATE OR REPLACE FUNCTION core.sponsor_free_days(p_listing uuid) RETURNS integer
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = p_listing AND n.kind = 'listing' AND n.owner_id = core.current_owner()) THEN
    RETURN 0;
  END IF;
  RETURN (SELECT r.kalan FROM core.fee_rights_for('sponsored_slot_day', core.sponsor_basis(p_listing)) r);
EXCEPTION WHEN SQLSTATE 'N3K03' THEN
  RETURN 0;
END $$;

-- Kendi kullanılabilir paket haklarım, sınırıyla (Kredim; 091'deki core.fee_rights'ın yerine)
CREATE OR REPLACE FUNCTION core.fee_rights_list()
RETURNS TABLE (price_key text, unit text, package text, total integer, kalan integer, max_kurus integer, expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT l.price_key, coalesce(core.fee_right_units() ->> l.price_key, l.price_key), p.package ->> 'name', l.total, l.kalan, g.max_kurus, l.expires_at
    FROM core.fee_grants_left(core.current_owner()) l JOIN core.fee_grants g ON g.id = l.grant_id JOIN core.payments p ON p.id = l.payment_id
   WHERE l.kalan > 0 AND (l.expires_at IS NULL OR l.expires_at > now())
   ORDER BY l.expires_at NULLS LAST, g.max_kurus NULLS LAST, l.created_at, l.grant_id
$$;

-- 091'deki işlevler; farkları: yalnız bu ücreti kapsayan hak kullanılır
CREATE OR REPLACE FUNCTION core.fee_waive(p_key text, p_intent uuid, p_days integer, p_basis jsonb DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_free integer;
  v_used integer;
  v_grant uuid;
  p      record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 0 AND 3650 THEN
    RAISE EXCEPTION 'gecersiz sure' USING ERRCODE = '22023';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'ucretsiz hak icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT * INTO p FROM core.credit_price_calc(p_key, p_basis);
  SELECT (attributes #>> '{rule,free_first}')::int INTO v_free
    FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status = 'active';
  SELECT count(*) INTO v_used FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key AND grant_id IS NULL;
  IF EXISTS (SELECT 1 FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key AND intent_id = p_intent
                AND created_at + make_interval(days => p_days) > now()) THEN
    RETURN v_used;
  END IF;
  IF v_used >= coalesce(v_free, 0) THEN
    -- Herkese verilen ücretsiz hak bitti: satın alınan paketlerdeki hak (bu ücreti kapsayanlardan ilki)
    SELECT g.grant_id, g.total - g.kalan INTO v_grant, v_used FROM core.fee_grants_for(v_me, p_key, p_basis, p.amount_kurus) g
     ORDER BY g.ord LIMIT 1;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
  END IF;
  INSERT INTO core.fee_waivers (owner_id, actor_id, price_key, price_version, amount_kurus, intent_id, grant_id)
  VALUES (v_me, coalesce(core.current_actor(), v_me), p_key, p.version, p.amount_kurus, p_intent, v_grant);
  RETURN v_used + 1;
END $$;

CREATE OR REPLACE FUNCTION core.sponsor_buy(p_listing uuid, p_days integer, p_expected_day_kurus integer, p_key text,
                                            p_expected_free integer DEFAULT 0)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_id    uuid;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_start date;
  v_free  integer;
  v_grant uuid;
  d       integer;
  p       record;
BEGIN
  IF v_me IS NULL THEN RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000'; END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 1 AND 30 OR p_key IS NULL OR length(p_key) NOT BETWEEN 8 AND 100 THEN
    RAISE EXCEPTION 'gecersiz satin alma' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT s.id INTO v_id FROM core.sponsorships s WHERE s.owner_id = v_me AND s.idem_key = p_key;
  IF FOUND THEN RETURN v_id; END IF;
  PERFORM 1 FROM core.nodes n
   WHERE n.id = p_listing AND n.owner_id = v_me AND n.kind = 'listing' AND n.visibility = 'public'
     AND n.status = 'active' AND NOT n.attributes ? 'unlisted'
     AND (n.attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'yalniz yayindaki kendi kaydin icin alinir' USING ERRCODE = '22023';
  END IF;
  SELECT greatest(v_today, coalesce(max(s.ends_on) + 1, v_today)) INTO v_start
    FROM core.sponsorships s WHERE s.listing_id = p_listing AND s.ends_on >= v_today;
  IF v_start > v_today + 60 THEN
    RAISE EXCEPTION 'en fazla iki ay ilerisi alinir' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO p FROM core.credit_price_calc('sponsored_slot_day', core.sponsor_basis(p_listing));
  SELECT least(p_days, coalesce(sum(g.kalan), 0))::int INTO v_free
    FROM core.fee_grants_for(v_me, 'sponsored_slot_day', core.sponsor_basis(p_listing), p.amount_kurus) g;
  IF v_free > 0 THEN
    IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
      RAISE EXCEPTION 'hak icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
    END IF;
    IF p.amount_kurus IS DISTINCT FROM p_expected_day_kurus THEN
      RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
    END IF;
  END IF;
  IF v_free <> coalesce(p_expected_free, 0) THEN
    RAISE EXCEPTION 'kalan hak degisti' USING ERRCODE = 'N3K04';
  END IF;
  INSERT INTO core.sponsorships (owner_id, listing_id, starts_on, ends_on, days, day_kurus, idem_key, free_days)
  VALUES (v_me, p_listing, v_start, v_start + p_days - 1, p_days, p_expected_day_kurus, p_key, v_free)
  RETURNING id INTO v_id;
  FOR d IN 1 .. p_days LOOP
    IF d <= v_free THEN
      SELECT g.grant_id INTO v_grant 
        FROM core.fee_grants_for(v_me, 'sponsored_slot_day', core.sponsor_basis(p_listing), p.amount_kurus) g ORDER BY g.ord LIMIT 1;
      INSERT INTO core.fee_waivers (owner_id, actor_id, price_key, price_version, amount_kurus, intent_id, grant_id)
      VALUES (v_me, coalesce(core.current_actor(), v_me), 'sponsored_slot_day', p.version, p.amount_kurus, v_id, v_grant);
    ELSE
      PERFORM core.credit_charge('sponsored_slot_day', p_expected_day_kurus, 'sponsorship', v_id,
                                 'sponsor:' || p_key || ':' || d, 'spend', NULL, core.sponsor_basis(p_listing));
    END IF;
  END LOOP;
  RETURN v_id;
END $$;

REVOKE ALL ON FUNCTION core.fee_rule_amount(jsonb, jsonb), core.payments_rights_rule(), core.fee_grants_for(uuid, text, jsonb, integer),
  core.fee_rights_for(text, jsonb), core.sponsor_free_days(uuid), core.fee_rights_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.fee_rights_for(text, jsonb), core.sponsor_free_days(uuid), core.fee_rights_list() TO n3_app;

RESET ROLE;
COMMIT;
