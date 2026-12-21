-- 073 odeme kurulusu ayari testi: 073 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/073_payment_settings_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000073a1', 'Finans Bir'), ('00000000-0000-0000-0000-0000000073a2', 'Finans Iki'),
 ('00000000-0000-0000-0000-0000000073a3', 'Uye')) x(id, name);
UPDATE core.nodes SET status = 'proposed', attributes = (attributes - 'rules' - 'pending') || '{"version": 0}'
 WHERE owner_id IS NULL AND kind = 'payment_policy';
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000073a1', '{finance}') \g /dev/null
SELECT core.admin_grant('00000000-0000-0000-0000-0000000073a2', '{finance}') \g /dev/null
SELECT set_config('t.ok', '{"primary": "paytr", "backup": "iyzico", "providers": {"paytr": {"enabled": true, "test_mode": false, "methods": ["card", "eft"]}, "iyzico": {"enabled": true, "test_mode": true, "methods": ["card"]}}}', true) \g /dev/null

-- 1. Kural denetimi
DO $$
DECLARE
  c   jsonb := (SELECT attributes -> 'catalog' FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy');
  ok  jsonb := current_setting('t.ok')::jsonb;
  bad jsonb;
BEGIN
  IF NOT core.payment_rules_valid(ok, c) OR NOT core.payment_rules_valid(jsonb_set(jsonb_set(ok, '{backup}', 'null'), '{providers,iyzico,enabled}', 'false'), c) THEN
    RAISE EXCEPTION 'FAIL: gecerli kural'; END IF;
  FOREACH bad IN ARRAY ARRAY[NULL, '{}', '[]', ok - 'backup', ok || '{"secret": "x"}', jsonb_set(ok, '{backup}', '"paytr"'), jsonb_set(ok, '{primary}', '"yok"'),
      jsonb_set(ok, '{backup}', 'null'), jsonb_set(ok, '{primary}', 'null'),
      jsonb_set(ok, '{providers,yok}', '{"enabled": false, "test_mode": false, "methods": []}'), jsonb_set(ok, '{providers,paytr,key}', '"gizli"'),
      jsonb_set(ok, '{providers,paytr,enabled}', '"true"'), jsonb_set(ok, '{providers,paytr,methods}', '[]'), jsonb_set(ok, '{providers,paytr,methods}', '["card", "card"]'),
      jsonb_set(ok, '{providers,iyzico,methods}', '["eft"]'), ok #- '{providers,paytr,test_mode}'] LOOP
    IF coalesce(core.payment_rules_valid(bad, c), false) THEN RAISE EXCEPTION 'FAIL: gecersiz kural gecti: %', bad; END IF;
  END LOOP;
  RAISE NOTICE 'ok: kural denetimi';
END $$;

-- 2. Yetkisiz kisi goremez, oneremez; dogrudan yazilamaz
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000073a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_payment_settings(); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye yonetim gorunumunu goremez'; END $$;
DO $$ BEGIN PERFORM core.admin_payment_propose(current_setting('t.ok')::jsonb, 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye oneremez'; END $$;
DO $$ BEGIN PERFORM core.admin_payment_close('paytr', 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye kapatamaz'; END $$;
DO $$ BEGIN
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source) VALUES
    ('00000000-0000-0000-0000-0000000073a3', 'payment_policy', 'default', 'private', 'active', 'user'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: ayar dugumu dogrudan yazilamaz'; END $$;

-- 3. Iki kisi: oneren onaylayamaz, gorulmeyen oneri onaylanamaz, onaydan once ayar yok
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000073a1', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_payment_propose(current_setting('t.ok')::jsonb, ' '); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gerekce zorunlu'; END $$;
SELECT core.admin_payment_propose(current_setting('t.ok')::jsonb, 'acilis') \g /dev/null
DO $$ BEGIN
  IF core.payment_settings() IS NOT NULL THEN RAISE EXCEPTION 'FAIL: onaysiz ayar okundu'; END IF;
  IF core.admin_settings_waiting() <> 0 THEN RAISE EXCEPTION 'FAIL: kendi onerim sayildi'; END IF;
  BEGIN PERFORM core.admin_payment_decide(core.admin_payment_settings() #>> '{pending,at}', true, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: oneren onaylayamaz'; END;
END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000073a2', true) \g /dev/null
DO $$ BEGIN
  IF core.admin_settings_waiting() < 1 THEN RAISE EXCEPTION 'FAIL: bekleyen sayaci'; END IF;
  BEGIN PERFORM core.admin_payment_decide('eski', true, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN SQLSTATE 'N3A01' THEN RAISE NOTICE 'ok: gorulmeyen oneri onaylanamaz'; END;
  BEGIN PERFORM core.admin_payment_decide(core.admin_payment_settings() #>> '{pending,at}', false, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: red gerekce ister'; END;
  IF core.admin_payment_decide(core.admin_payment_settings() #>> '{pending,at}', true, NULL) <> 'active' THEN RAISE EXCEPTION 'FAIL: onay'; END IF;
END $$;

-- 4. Okuma: yonetici icin tester, uye ve bildirim baglantisi icin degil
DO $$ BEGIN
  IF core.payment_settings() IS DISTINCT FROM current_setting('t.ok')::jsonb || '{"tester": true}' THEN RAISE EXCEPTION 'FAIL: okuma'; END IF; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000073a3', true) \g /dev/null
DO $$ BEGIN
  IF (core.payment_settings() ->> 'tester')::boolean THEN RAISE EXCEPTION 'FAIL: uye tester'; END IF; END $$;
RESET ROLE; SET ROLE n3_payments;
SELECT set_config('app.owner_id', '', true) \g /dev/null
DO $$ BEGIN
  IF core.payment_settings() #>> '{providers,iyzico,test_mode}' <> 'true' OR (core.payment_settings() ->> 'tester')::boolean THEN RAISE EXCEPTION 'FAIL: bildirim baglantisi'; END IF;
  RAISE NOTICE 'ok: okuma ve tester'; END $$;
RESET ROLE; SET ROLE n3_app;

-- 5. Kapatma tek kisiyle; ikinci kez kapanmaz; ayar dugumu acik kalir (.env'ye donmez)
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000073a1', true) \g /dev/null
SELECT core.admin_payment_close('paytr', 'kurulusta kesinti') \g /dev/null
DO $$ BEGIN
  IF core.payment_settings() #>> '{providers,paytr,enabled}' <> 'false' OR core.payment_settings() #>> '{providers,iyzico,enabled}' <> 'true' THEN
    RAISE EXCEPTION 'FAIL: kapatma'; END IF;
  BEGIN PERFORM core.admin_payment_close('paytr', 'yeniden'); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: kapatma'; END;
END $$;

-- 6. Denetim izi kuralin eskisini ve yenisini tasir
RESET ROLE;
DO $$ BEGIN
  IF (SELECT array_agg(action ORDER BY action) FROM core.admin_log WHERE target_kind = 'payment_policy'
        AND admin_id::text LIKE '00000000-0000-0000-0000-0000000073a%') <> ARRAY['payment_policy.activate', 'payment_policy.close', 'payment_policy.propose']
     OR NOT EXISTS (SELECT 1 FROM core.admin_log WHERE action = 'payment_policy.activate' AND payload ? 'before'
                       AND payload -> 'rules' = current_setting('t.ok')::jsonb) THEN RAISE EXCEPTION 'FAIL: denetim izi'; END IF;
  RAISE NOTICE 'ok: denetim izi'; END $$;
\echo '073 odeme kurulusu ayari testi: tum denetimler gecti'
ROLLBACK;
