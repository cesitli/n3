-- 091 paketin icerigi testi: 091 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/091_package_contents_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, x.kind, x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000091a1', 'person', 'Bir'), ('00000000-0000-0000-0000-0000000091a2', 'person', 'Iki'),
 ('00000000-0000-0000-0000-0000000091a3', 'org', 'Kurum')) x(id, kind, name);
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
VALUES ('00000000-0000-0000-0000-0000000091a1', 'phone', decode(repeat('91', 32), 'hex'), now()),
       ('00000000-0000-0000-0000-0000000091a2', 'phone', decode(repeat('92', 32), 'hex'), now());
UPDATE core.nodes SET status = 'active', attributes = (attributes - 'pending') || jsonb_build_object('version', 1, 'rules', '{
  "packages_kurus":[50000,10000,20000,30000,40000,60000],
  "packages":[{"amount_kurus":50000,"bonus_kurus":5000,"open":true,"notes":[],"name":"Esnaf","highlight":true,
               "rights":[{"price_key":"listing_fee","count":2},{"price_key":"sponsored_slot_day","count":3}],"rights_days":90},
              {"amount_kurus":10000,"open":true,"notes":[],"for":["org"]},
              {"amount_kurus":20000,"open":true,"notes":[],"until":"2020-01-01"},
              {"amount_kurus":30000,"open":true,"notes":[],"limit":1},
              {"amount_kurus":40000,"open":true,"notes":[],"stock":1},
              {"amount_kurus":60000,"open":true,"notes":[],"first":true,"hidden":true}],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":9,"lot_valid_days":365,"vat_rate":0.2,"terms_version":"deneme","payment_ttl_minutes":30,"hold_default_hours":720}'::jsonb)
 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"rule": {"kind": "fixed", "amount_kurus": 3000}, "version": 1}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"rule": {"kind": "fixed", "amount_kurus": 4000}, "version": 1}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day';

-- 1. Bicim
DO $$
DECLARE r jsonb := (SELECT attributes -> 'rules' FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default');
        b text;
BEGIN
  IF NOT core.credit_rules_valid(r) THEN RAISE EXCEPTION 'FAIL: gecerli kural'; END IF;
  FOREACH b IN ARRAY ARRAY['{"name":"x"}', '{"name":5}', '{"intro":""}', '{"highlight":false}', '{"hidden":"evet"}', '{"from":"2026-13-01"}', '{"from":"01.02.2026"}',
      '{"from":"2026-05-02","until":"2026-05-01"}', '{"for":[]}', '{"for":["person","org"]}', '{"for":"org"}', '{"limit":0}', '{"limit":1.5}', '{"stock":"5"}',
      '{"rights":[]}', '{"rights":[{"price_key":"listing_fee"}]}', '{"rights":[{"price_key":"listing_fee","count":0}]}', '{"rights":[{"price_key":"listing_fee","count":1,"x":1}]}',
      '{"rights":[{"price_key":"listing_fee","count":1},{"price_key":"listing_fee","count":2}]}', '{"baska":1}'] LOOP
    IF coalesce(core.credit_packages_valid(jsonb_build_array('{"amount_kurus":50000,"open":true,"notes":[]}'::jsonb || b::jsonb)), false) THEN
      RAISE EXCEPTION 'FAIL: gecersiz alan kabul edildi %', b; END IF;
  END LOOP;
  IF core.credit_packages_valid('[{"amount_kurus":50000,"open":true,"notes":[],"rights_days":5}]') THEN RAISE EXCEPTION 'FAIL: haksiz sure'; END IF;
  IF NOT core.fee_right_units() ?& ARRAY['listing_fee', 'page_publish', 'booking_form', 'sponsored_slot_day'] OR core.fee_right_units() ? 'match_fee' THEN
    RAISE EXCEPTION 'FAIL: hak kalemleri %', core.fee_right_units(); END IF;
  RAISE NOTICE 'ok: bicim';
END $$;

-- 2. Satis kosullari
CREATE FUNCTION pg_temp.dene(p_oid text, p_kurus int) RETURNS text LANGUAGE plpgsql AS $$
BEGIN
  PERFORM core.payment_start('paytr', p_oid, p_kurus, '{"kind": "person", "name": "Bir"}', NULL); RETURN 'ok';
EXCEPTION WHEN SQLSTATE 'N3K08' THEN RETURN SQLERRM; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000091a1', true) \g /dev/null
DO $$
DECLARE o jsonb := core.credit_offer();
BEGIN
  IF pg_temp.dene('n3t91kurum1', 10000) NOT LIKE '%turune kapali' THEN RAISE EXCEPTION 'FAIL: hesap turu'; END IF;
  IF pg_temp.dene('n3t91gecmis', 20000) NOT LIKE '%satista degil' OR o -> 'packages_kurus' @> '20000' OR o -> 'packages' @> '[{"amount_kurus":20000}]' THEN
    RAISE EXCEPTION 'FAIL: tarih'; END IF;
  IF pg_temp.dene('n3t91sinir1', 30000) <> 'ok' OR pg_temp.dene('n3t91sinir2', 30000) NOT LIKE '%bekleyen odeme%' THEN RAISE EXCEPTION 'FAIL: bekleyen'; END IF;
  IF pg_temp.dene('n3t91ilk1111', 60000) NOT LIKE '%ilk yuklemede%' THEN RAISE EXCEPTION 'FAIL: ilk yukleme'; END IF;
  PERFORM core.payment_settle('n3t91sinir1', true, 30000, 'r1');
END $$;
DO $$
DECLARE o jsonb := core.credit_offer();
BEGIN
  IF pg_temp.dene('n3t91sinir3', 30000) NOT LIKE '%siniri doldu' THEN RAISE EXCEPTION 'FAIL: hesap siniri'; END IF;
  IF (SELECT (e ->> 'left')::int FROM jsonb_array_elements(o -> 'packages') e WHERE e ->> 'amount_kurus' = '40000') <> 1 THEN RAISE EXCEPTION 'FAIL: kalan adet'; END IF;
  IF pg_temp.dene('n3t91adet11', 40000) <> 'ok' THEN RAISE EXCEPTION 'FAIL: adet'; END IF;
END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000091a2', true) \g /dev/null
DO $$ BEGIN
  IF pg_temp.dene('n3t91adet22', 40000) NOT LIKE '%tukendi' OR core.credit_package_blocks() ->> '40000' NOT LIKE '%tukendi' THEN RAISE EXCEPTION 'FAIL: tukendi'; END IF;
  IF core.credit_package_blocks() ? '60000' OR core.credit_package_blocks() ? '30000' THEN RAISE EXCEPTION 'FAIL: engel baska hesaptan'; END IF;
  PERFORM core.payment_settle('n3t91adet11', false, NULL, NULL, 'red');
END $$;
DO $$ BEGIN
  IF core.credit_package_blocks() ? '40000' THEN RAISE EXCEPTION 'FAIL: basarisiz odeme adedi tuttu'; END IF;
  RAISE NOTICE 'ok: satis kosullari';
END $$;

-- 3. Hak: siparisteki soz tutulur, bildirim tekrari ikinci hak yazmaz, yayinda kullanilir; sponsorlu gunde once hak, sonra kredi
INSERT INTO core.intents (id, owner_id, kind, state, goal_summary, ttl_expires_at)
SELECT ('00000000-0000-0000-0000-0000000091b' || i)::uuid, '00000000-0000-0000-0000-0000000091a2', 'service', 'active', 'is ' || i, now() + interval '30 days' FROM generate_series(1, 4) i;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes)
VALUES ('00000000-0000-0000-0000-0000000091c1', '00000000-0000-0000-0000-0000000091a2', 'listing', 'Kayit', 'public', 'active', 'user',
        jsonb_build_object('expires_at', now() + interval '30 days'));
DO $$ BEGIN
  IF pg_temp.dene('n3t91haklar1', 50000) <> 'ok' THEN RAISE EXCEPTION 'FAIL: siparis'; END IF;
  UPDATE core.nodes SET attributes = attributes #- '{rules,packages,0,rights}' #- '{rules,packages,0,rights_days}' WHERE owner_id IS NULL AND kind = 'credit_policy';
  IF EXISTS (SELECT 1 FROM core.fee_rights()) THEN RAISE EXCEPTION 'FAIL: odenmeden hak'; END IF;
  PERFORM core.payment_settle('n3t91haklar1', true, 50000, 'r5');
  PERFORM core.payment_settle('n3t91haklar1', true, 50000, 'r5');
END $$;
DO $$ BEGIN
  IF (SELECT string_agg(price_key || ':' || kalan, ',' ORDER BY price_key) FROM core.fee_rights()) <> 'listing_fee:2,sponsored_slot_day:3'
     OR EXISTS (SELECT 1 FROM core.fee_rights() WHERE expires_at IS NULL OR package <> 'Esnaf') THEN RAISE EXCEPTION 'FAIL: hak'; END IF;
  IF core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000091b1', 30) IS NULL THEN RAISE EXCEPTION 'FAIL: hak kullanilmadi'; END IF;
END $$;
DO $$
DECLARE v_lots jsonb;
BEGIN
  IF (SELECT kalan FROM core.fee_rights() WHERE price_key = 'listing_fee') <> 1 THEN RAISE EXCEPTION 'FAIL: kalan'; END IF;
  -- ekranda gosterilenden farkli hak: alinmaz
  BEGIN PERFORM core.sponsor_buy('00000000-0000-0000-0000-0000000091c1', 4, 4000, 'n3t91sponsor0'); RAISE EXCEPTION 'FAIL: habersiz hak';
  EXCEPTION WHEN SQLSTATE 'N3K04' THEN NULL; END;
  PERFORM core.sponsor_buy('00000000-0000-0000-0000-0000000091c1', 4, 4000, 'n3t91sponsor1', 3);
  PERFORM core.sponsor_buy('00000000-0000-0000-0000-0000000091c1', 4, 4000, 'n3t91sponsor1', 3);
END $$;
DO $$ BEGIN
  IF core.credit_available(core.current_owner()) <> 55000 - 4000 OR (SELECT free_days FROM core.sponsorships WHERE idem_key = 'n3t91sponsor1') <> 3
     OR EXISTS (SELECT 1 FROM core.fee_rights() WHERE price_key = 'sponsored_slot_day') THEN RAISE EXCEPTION 'FAIL: sponsorlu gun'; END IF;
  RAISE NOTICE 'ok: haklar';
END $$;

-- 4. Iade: kullanilan haklarin bedeli (3000 + 3x4000) duser, kalan hak iptal olur; iade yapilamazsa hepsi geri gelir
DO $$
DECLARE v_lot uuid := (SELECT lot_id FROM core.payments WHERE merchant_oid = 'n3t91haklar1'); v_op uuid;
BEGIN
  v_op := core.card_refund_request(v_lot);
  IF (SELECT refunded_kurus FROM core.payments WHERE lot_id = v_lot) <> 50000 - 4000 - 15000 OR core.credit_available(core.current_owner()) <> 0
     OR (SELECT (payload ->> 'amount_kurus')::int FROM core.jobs WHERE owner_id = core.current_owner() AND job_type = 'psp_refund') <> 31000 THEN
    RAISE EXCEPTION 'FAIL: iade tutari'; END IF;
  IF EXISTS (SELECT 1 FROM core.fee_rights()) THEN RAISE EXCEPTION 'FAIL: hak iptal olmadi'; END IF;
  IF core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000091b2', 30) IS NOT NULL THEN RAISE EXCEPTION 'FAIL: iptal hak kullanildi'; END IF;
  IF core.card_refund_settle(v_op, false, NULL) <> 'restored' THEN RAISE EXCEPTION 'FAIL: iade sonucu'; END IF;
END $$;
DO $$
DECLARE v_lot uuid := (SELECT lot_id FROM core.payments WHERE merchant_oid = 'n3t91haklar1'); v_op uuid; v_rows text;
BEGIN
  IF core.credit_available(core.current_owner()) <> 51000 OR (SELECT kalan FROM core.fee_rights()) <> 1 THEN RAISE EXCEPTION 'FAIL: geri yazma'; END IF;
  v_op := core.card_refund_request(v_lot);
  IF core.card_refund_settle(v_op, true, 'x') <> 'done' OR EXISTS (SELECT 1 FROM core.fee_rights()) OR core.credit_available(core.current_owner()) <> 0 THEN
    RAISE EXCEPTION 'FAIL: iade tamam'; END IF;
  SELECT string_agg(a.check_name, ',') INTO v_rows FROM core.credit_audit() a
   WHERE a.ref IN (SELECT id FROM core.payments WHERE merchant_oid LIKE 'n3t91%') OR a.ref IN (SELECT id FROM core.credit_ledger WHERE owner_id::text LIKE '%91a_');
  IF v_rows IS NOT NULL THEN RAISE EXCEPTION 'FAIL: mutabakat %', v_rows; END IF;
  RAISE NOTICE 'ok: iade ve mutabakat';
END $$;

-- 5. Kullanilan haklarin bedeli kalan krediden az degilse iade yok; baskasinin hakki gorunmez
DO $$ BEGIN
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rules,packages,0,rights}', '[{"price_key":"listing_fee","count":1}]') WHERE owner_id IS NULL AND kind = 'credit_policy';
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rule,amount_kurus}', '50000') WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
  PERFORM pg_temp.dene('n3t91haklar2', 50000);
  PERFORM core.payment_settle('n3t91haklar2', true, 50000, 'r6');
  PERFORM core.fee_waive('listing_fee', '00000000-0000-0000-0000-0000000091b3', 30);
END $$;
DO $$ BEGIN
  BEGIN PERFORM core.card_refund_request((SELECT lot_id FROM core.payments WHERE merchant_oid = 'n3t91haklar2')); RAISE EXCEPTION 'FAIL: hakki kullanip iade';
  EXCEPTION WHEN SQLSTATE 'N3K08' THEN NULL; END;
END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000091a1', true) \g /dev/null
SET ROLE n3_app;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.fee_grants) OR core.fee_rights_used((SELECT id FROM core.payments LIMIT 1)) <> 0 THEN RAISE EXCEPTION 'FAIL: izolasyon'; END IF;
  BEGIN PERFORM core.admin_package_stats(); RAISE EXCEPTION 'FAIL: yetkisiz satis sayisi';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN INSERT INTO core.fee_grants (owner_id, payment_id, price_key, qty) VALUES (core.current_owner(), gen_random_uuid(), 'listing_fee', 5); RAISE EXCEPTION 'FAIL: hak yazildi';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  RAISE NOTICE 'ok: iade siniri, izolasyon ve yetki';
END $$;
ROLLBACK;
\echo '091: hepsi gecti'
