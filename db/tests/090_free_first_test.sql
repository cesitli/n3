-- 090 testi: 090 kurulduktan sonra, deneme veritabaninda, SUPERUSER ile:
--   psql -f db/tests/090_free_first_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000090a1', 'Satan'), ('00000000-0000-0000-0000-0000000090a2', 'Oteki'),
 ('00000000-0000-0000-0000-0000000090a3', 'Telefonsuz'), ('00000000-0000-0000-0000-0000000090a4', 'Finans')) x(id, name);
UPDATE core.nodes SET status = 'active', attributes = (attributes - 'pending') || '{"version": 3, "rule": {"kind": "fixed", "amount_kurus": 3000, "free_first": 2}}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
RESET ROLE;
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
SELECT ('00000000-0000-0000-0000-0000000090a' || i)::uuid, 'phone', sha256(('090a' || i)::bytea), now() FROM generate_series(1, 2) i;
INSERT INTO core.intents (id, owner_id, kind, state, goal_summary, ttl_expires_at)
SELECT ('00000000-0000-0000-0000-0000000090b' || n)::uuid, ('00000000-0000-0000-0000-0000000090a' || CASE WHEN n <= 4 THEN 1 ELSE n - 3 END)::uuid,
       'service_request', 'draft', 'Bisikletimi satmak istiyorum', now() + interval '2 days' FROM generate_series(1, 6) n;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000090a4', '{finance}') \g /dev/null

-- 1. Kural bicimi
SET ROLE n3_admin;
DO $$ DECLARE r jsonb; ok jsonb := '{"kind": "fixed", "amount_kurus": 100}'; BEGIN
  IF NOT core.credit_rule_valid(ok) OR NOT core.credit_rule_valid(ok || '{"free_first": 5}')
     OR NOT core.credit_rule_valid('{"kind":"by_key","field":"type_key","amounts":{"konut":5},"default_kurus":null,"free_first":1}') THEN RAISE EXCEPTION 'FAIL: gecerli kural'; END IF;
  FOREACH r IN ARRAY ARRAY['{"free_first": 0}', '{"free_first": 1.5}', '{"free_first": "3"}', '{"free_first": null}', '{"free_first": 1001}', '{"bedava": 1}']::jsonb[] LOOP
    IF core.credit_rule_valid(ok || r) THEN RAISE EXCEPTION 'FAIL: % gecti', r; END IF;
  END LOOP;
  RAISE NOTICE 'ok: kural bicimi'; END $$;
RESET ROLE;

-- 2. Oneri: yalniz bir islemin ucretli adimindaki kalemde
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000090a4', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_price_propose('sponsored_slot_day', '{"kind":"fixed","amount_kurus":100,"free_first":2}', 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: yayin adimi olmayan kalemde hak yok'; END $$;
SELECT core.admin_price_propose('listing_fee', '{"kind":"fixed","amount_kurus":3000,"free_first":5}', 'deneme') \g /dev/null

-- 3. Hak: iki is, ucuncude biter; ayni is ayni sure icinde ikinci hakki harcamaz; bekleyen oneri sayilmaz
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000090a1', true) \g /dev/null
DO $$ DECLARE k constant text := 'listing_fee'; b constant text := '00000000-0000-0000-0000-0000000090b'; BEGIN
  IF core.fee_waive(k, (b || 1)::uuid, 30) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'FAIL: ilk hak'; END IF;
  IF core.fee_waive(k, (b || 1)::uuid, 30) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'FAIL: ayni is'; END IF;
  IF core.fee_waive(k, (b || 2)::uuid, 30) IS DISTINCT FROM 2 THEN RAISE EXCEPTION 'FAIL: ikinci hak'; END IF;
  IF core.fee_waive(k, (b || 3)::uuid, 30) IS NOT NULL THEN RAISE EXCEPTION 'FAIL: ucuncu hak'; END IF;
  IF core.fee_waive(k, (b || 2)::uuid, 30) IS DISTINCT FROM 2 THEN RAISE EXCEPTION 'FAIL: suren hak'; END IF;
  IF core.fee_waive(k, (b || 2)::uuid, 0) IS NOT NULL THEN RAISE EXCEPTION 'FAIL: uzatma yeni hak ister'; END IF;
  RAISE NOTICE 'ok: hak sayimi'; END $$;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.fee_waivers WHERE price_version = 3 AND amount_kurus = 3000) <> 2 THEN RAISE EXCEPTION 'FAIL: kayit'; END IF;
  RAISE NOTICE 'ok: alinmayan ucret ve surum yazildi'; END $$;
DO $$ BEGIN PERFORM core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000090b5', 30); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baskasinin isi icin hak kullanilmaz'; END $$;
DO $$ BEGIN INSERT INTO core.fee_waivers (owner_id, price_key, price_version, amount_kurus, intent_id)
  VALUES ('00000000-0000-0000-0000-0000000090a1', 'listing_fee', 1, 1, '00000000-0000-0000-0000-0000000090b1'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama dogrudan yazamaz'; END $$;

-- 4. Hesap basina: oteki hesabin hakki ayri, kayitlar gorunmez; telefonsuz hesap kullanamaz
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000090a2', true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.fee_waivers) THEN RAISE EXCEPTION 'FAIL: baskasinin kaydi gorundu'; END IF;
  IF core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000090b5', 30) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'FAIL: oteki hesap'; END IF;
  RAISE NOTICE 'ok: hak hesap basina'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000090a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000090b6', 30); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K05' THEN RAISE NOTICE 'ok: once telefon'; END $$;
DO $$ BEGIN DELETE FROM core.fee_waivers; RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama kaydi silemez, hak geri gelmez'; END $$;
RESET ROLE;
\echo '090 ucretsiz hak testi: tum denetimler gecti'
ROLLBACK;
