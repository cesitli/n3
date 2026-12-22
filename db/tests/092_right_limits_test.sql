-- 092 hakkin fiyat siniri testi: 092 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/092_right_limits_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
VALUES ('00000000-0000-0000-0000-0000000092a1', '00000000-0000-0000-0000-0000000092a1', 'person', 'Bir', 'private', 'active', 'user');
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
VALUES ('00000000-0000-0000-0000-0000000092a1', 'phone', decode(repeat('9a', 32), 'hex'), now());
UPDATE core.nodes SET status = 'active', attributes = (attributes - 'pending') || jsonb_build_object('version', 1, 'rules', '{
  "packages_kurus":[50000,60000],
  "packages":[{"amount_kurus":50000,"open":true,"notes":[],"rights":[{"price_key":"listing_fee","count":1,"max_kurus":10000},{"price_key":"listing_fee","count":2,"max_kurus":2500},
                {"price_key":"sponsored_slot_day","count":2,"max_kurus":4000}]},
              {"amount_kurus":60000,"open":true,"notes":[],"rights":[{"price_key":"listing_fee","count":1}]}],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":9,"lot_valid_days":365,"vat_rate":0.2,"terms_version":"deneme","payment_ttl_minutes":30,"hold_default_hours":720}'::jsonb)
 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"rule": {"kind": "by_key", "field": "type_key", "amounts": {"ucuz-tur": 1000, "orta-tur": 2500, "pahali-tur": 10000, "asiri-tur": 20000}, "default_kurus": null}, "version": 1}'
 WHERE owner_id IS NULL AND kind = 'price' AND name IN ('listing_fee', 'sponsored_slot_day');
INSERT INTO core.intents (id, owner_id, kind, state, goal_summary, ttl_expires_at)
SELECT ('00000000-0000-0000-0000-0000000092b' || i)::uuid, '00000000-0000-0000-0000-0000000092a1', 'service', 'active', 'is ' || i, now() + interval '30 days' FROM generate_series(1, 6) i;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes)
SELECT ('00000000-0000-0000-0000-0000000092c' || i)::uuid, '00000000-0000-0000-0000-0000000092a1', 'listing', 'Kayit', 'public', 'active', 'user',
       jsonb_build_object('expires_at', now() + interval '30 days', 'type', t) FROM (VALUES (1, 'orta-tur'), (2, 'pahali-tur')) x(i, t);
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000092a1', true) \g /dev/null

-- 1. Bicim
DO $$
DECLARE b text;
BEGIN
  IF NOT core.credit_rules_valid(core.credit_rules()) THEN RAISE EXCEPTION 'FAIL: gecerli kural'; END IF;
  FOREACH b IN ARRAY ARRAY['[{"price_key":"listing_fee","count":1,"max_kurus":0}]', '[{"price_key":"listing_fee","count":1,"max_kurus":"2500"}]',
      '[{"price_key":"listing_fee","count":1,"max_kurus":1.5}]', '[{"price_key":"listing_fee","count":1,"max_kurus":5},{"price_key":"listing_fee","count":2,"max_kurus":5}]',
      '[{"price_key":"listing_fee","count":1},{"price_key":"listing_fee","count":2}]'] LOOP
    IF coalesce(core.credit_packages_valid(jsonb_build_array(jsonb_build_object('amount_kurus', 50000, 'open', true, 'notes', '[]'::jsonb, 'rights', b::jsonb))), false) THEN
      RAISE EXCEPTION 'FAIL: gecersiz sinir %', b; END IF;
  END LOOP;
  RAISE NOTICE 'ok: bicim';
END $$;

-- 2. Hak yalniz siniri icindeki ucrette; dar hak once; fiyat artisi satilmis hakki daraltmaz
CREATE FUNCTION pg_temp.hak(p_is int, p_tur text) RETURNS boolean LANGUAGE sql AS $$
  SELECT core.fee_waive('listing_fee', ('00000000-0000-0000-0000-0000000092b' || p_is)::uuid, 30, jsonb_build_object('type_key', p_tur)) IS NOT NULL $$;
CREATE FUNCTION pg_temp.kalan(p_tur text) RETURNS text LANGUAGE sql AS $$
  SELECT kalan || '/' || coalesce(limit_kurus, 0) FROM core.fee_rights_for('listing_fee', jsonb_build_object('type_key', p_tur)) $$;
DO $$ BEGIN
  PERFORM core.payment_start('paytr', 'n3t92birinci', 50000, '{"kind": "person", "name": "Bir"}', NULL);
  -- siparisten sonra, odemeden once zam: siparisteki fiyatla kapsanan tur kapsanir
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rule,amounts,orta-tur}', '3000') WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
  PERFORM core.payment_settle('n3t92birinci', true, 50000, 'r1');
END $$;
DO $$ BEGIN
  IF pg_temp.kalan('ucuz-tur') <> '3/10000' OR pg_temp.kalan('orta-tur') <> '3/10000' OR pg_temp.kalan('pahali-tur') <> '1/10000'
     OR pg_temp.kalan('asiri-tur') <> '0/10000' THEN RAISE EXCEPTION 'FAIL: kapsam % % %', pg_temp.kalan('ucuz-tur'), pg_temp.kalan('orta-tur'), pg_temp.kalan('asiri-tur'); END IF;
  IF pg_temp.hak(1, 'asiri-tur') THEN RAISE EXCEPTION 'FAIL: sinirin ustunde hak kullanildi'; END IF;
  IF NOT pg_temp.hak(1, 'orta-tur') THEN RAISE EXCEPTION 'FAIL: hak'; END IF;
END $$;
DO $$ BEGIN
  IF pg_temp.kalan('pahali-tur') <> '1/10000' OR pg_temp.kalan('ucuz-tur') <> '2/10000' THEN RAISE EXCEPTION 'FAIL: once dar hak'; END IF;
  IF NOT pg_temp.hak(2, 'pahali-tur') THEN RAISE EXCEPTION 'FAIL: genis hak'; END IF;
END $$;
DO $$ BEGIN
  IF pg_temp.hak(3, 'pahali-tur') OR pg_temp.kalan('pahali-tur') <> '0/2500' OR pg_temp.kalan('ucuz-tur') <> '1/2500' THEN RAISE EXCEPTION 'FAIL: genis hak bitti'; END IF;
  IF (SELECT string_agg(kalan || ':' || max_kurus, ',' ORDER BY price_key, max_kurus) FROM core.fee_rights_list()) <> '1:2500,2:4000' THEN RAISE EXCEPTION 'FAIL: liste'; END IF;
  RAISE NOTICE 'ok: kapsam ve sira';
END $$;

-- 3. Sponsorlu gun: kaydin turune gore
DO $$ BEGIN
  IF core.sponsor_free_days('00000000-0000-0000-0000-0000000092c1') <> 2 OR core.sponsor_free_days('00000000-0000-0000-0000-0000000092c2') <> 0 THEN
    RAISE EXCEPTION 'FAIL: sponsorlu gun kapsami'; END IF;
  PERFORM core.sponsor_buy('00000000-0000-0000-0000-0000000092c2', 1, 10000, 'n3t92sponsor1');
  PERFORM core.sponsor_buy('00000000-0000-0000-0000-0000000092c1', 3, 2500, 'n3t92sponsor2', 2);
END $$;
DO $$ BEGIN
  IF core.credit_available(core.current_owner()) <> 50000 - 10000 - 2500 OR core.sponsor_free_days('00000000-0000-0000-0000-0000000092c1') <> 0 THEN
    RAISE EXCEPTION 'FAIL: sponsorlu gun'; END IF;
  RAISE NOTICE 'ok: sponsorlu gun';
END $$;

-- 4. Sinirsiz hak (091'de satilan) her turde gecer
DO $$ BEGIN
  PERFORM core.payment_start('paytr', 'n3t92ikinci1', 60000, '{"kind": "person", "name": "Bir"}', NULL);
  PERFORM core.payment_settle('n3t92ikinci1', true, 60000, 'r2');
END $$;
DO $$ BEGIN
  IF pg_temp.kalan('asiri-tur') <> '1/2500' OR NOT pg_temp.hak(4, 'asiri-tur') THEN RAISE EXCEPTION 'FAIL: sinirsiz hak'; END IF;
  RAISE NOTICE 'ok: sinirsiz hak';
END $$;
ROLLBACK;
\echo '092: hepsi gecti'
