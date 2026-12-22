-- 075 kredi paketleri testi: 075 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/075_credit_packages_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000075a1', 'Finans Bir'), ('00000000-0000-0000-0000-0000000075a2', 'Finans Iki'),
 ('00000000-0000-0000-0000-0000000075a3', 'Uye')) x(id, name);
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
VALUES ('00000000-0000-0000-0000-0000000075a2', 'phone', decode(repeat('75', 32), 'hex'), now());
UPDATE core.nodes SET status = 'active', attributes = (attributes - 'pending') || '{"version": 1, "rules": {"packages_kurus":[10000,25000],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":3,"lot_valid_days":null,"vat_rate":0.2,"terms_version":"deneme","payment_ttl_minutes":30,"hold_default_hours":720}}'
 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000075a1', '{finance}') \g /dev/null
SELECT core.admin_grant('00000000-0000-0000-0000-0000000075a2', '{finance}') \g /dev/null
SELECT set_config('t.ok', '{"packages": [{"amount_kurus": 50000, "open": true, "notes": ["En cok secilen"]},
  {"amount_kurus": 10000, "open": false, "notes": []}, {"amount_kurus": 20000, "open": true, "notes": ["Aninda", "Faturali"]}]}', true) \g /dev/null

-- 1. Bicim ve kural
DO $$
DECLARE
  ok  jsonb := current_setting('t.ok')::jsonb -> 'packages';
  r   jsonb := (SELECT attributes -> 'rules' FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default');
  bad jsonb;
BEGIN
  IF NOT core.credit_packages_valid(ok) OR core.credit_packages_open(ok) <> '[50000, 20000]' THEN RAISE EXCEPTION 'FAIL: gecerli paket'; END IF;
  FOREACH bad IN ARRAY ARRAY[NULL, '{}', '[]', '[1]', ok || ok, jsonb_set(ok, '{0,kredi}', '1'), ok #- '{0,notes}', jsonb_set(ok, '{0,open}', '"true"'),
      jsonb_set(ok, '{0,amount_kurus}', '99'), jsonb_set(ok, '{0,amount_kurus}', '100.5'), jsonb_set(ok, '{0,amount_kurus}', '20000'),
      jsonb_set(ok, '{0,notes}', '["x"]'), jsonb_set(ok, '{0,notes}', to_jsonb(ARRAY[repeat('a', 81)])), jsonb_set(ok, '{0,notes}', '[5]'),
      jsonb_set(ok, '{0,notes}', '["aa","aa","aa","aa","aa","aa","aa"]'), jsonb_set(ok, '{0,notes}', to_jsonb(ARRAY['gizli' || chr(8203) || 'harf']))] LOOP
    IF coalesce(core.credit_packages_valid(bad), false) THEN RAISE EXCEPTION 'FAIL: gecersiz paket gecti: %', bad; END IF;
  END LOOP;
  IF NOT core.credit_rules_valid(r) OR NOT core.credit_rules_valid(r || jsonb_build_object('packages', ok, 'packages_kurus', '[50000, 20000]'::jsonb))
     OR core.credit_rules_valid(r || jsonb_build_object('packages', ok)) THEN RAISE EXCEPTION 'FAIL: paket ve tutar listesi ayni olmali'; END IF;
  RAISE NOTICE 'ok: bicim';
END $$;

-- 2. Yetkisiz oneremez; paket yazilmadan once teklif eskisi gibi
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000075a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_credit_policy_part(current_setting('t.ok')::jsonb, 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye oneremez'; END $$;
DO $$ BEGIN
  IF core.credit_offer() -> 'packages' <> 'null' OR core.credit_offer() -> 'packages_kurus' <> '[10000, 25000]' THEN RAISE EXCEPTION 'FAIL: eski bicim'; END IF;
  RAISE NOTICE 'ok: eski bicim okunur';
END $$;

-- 3. Oneri: yalniz bir parca, gecersizler reddedilir
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000075a1', true) \g /dev/null
DO $$
DECLARE bad jsonb;
BEGIN
  FOREACH bad IN ARRAY ARRAY[NULL, '{}', '[]', current_setting('t.ok')::jsonb || '{"vat_rate": 0}', '{"packages_kurus": [100]}', '{"bilinmeyen": 1}',
      '{"packages": [{"amount_kurus": 10000, "open": false, "notes": []}]}', '{"packages": [{"amount_kurus": 600000, "open": true, "notes": []}]}',
      '{"max_topup_kurus": 20000}'] LOOP
    BEGIN
      PERFORM core.admin_credit_policy_part(bad, 'deneme');
      RAISE EXCEPTION 'FAIL: gecersiz oneri gecti: %', bad;
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  END LOOP;
  RAISE NOTICE 'ok: gecersiz oneriler';
END $$;
SELECT core.admin_credit_policy_part(current_setting('t.ok')::jsonb, 'yeni paketler') \g /dev/null
DO $$ DECLARE v_at text := core.admin_settings() #>> '{policy,pending,at}';
BEGIN
  IF core.credit_offer() -> 'packages_kurus' <> '[10000, 25000]' THEN RAISE EXCEPTION 'FAIL: onaysiz paket gorundu'; END IF;
  BEGIN PERFORM core.admin_setting_decide('credit_policy', 'default', v_at, true, NULL); RAISE EXCEPTION 'FAIL: kendi onayi';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: oneren onaylayamaz'; END;
END $$;

-- 4. Baskasinin bekleyen paket onerisi kosul degisikligiyle silinmez; kendi onerimin oteki parcasi kalir
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000075a2', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_credit_policy_part('{"refund_window_days": 30}', 'iade'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3A03' THEN RAISE NOTICE 'ok: baskasinin onerisi ezilmez'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000075a1', true) \g /dev/null
SELECT core.admin_credit_policy_part('{"refund_window_days": 30}', 'iade') \g /dev/null

-- 5. Ikinci kisi onaylar: teklif, bakiye ekrani ve kapali paket
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000075a2', true) \g /dev/null
DO $$
DECLARE o jsonb;
BEGIN
  IF core.admin_setting_decide('credit_policy', 'default', core.admin_settings() #>> '{policy,pending,at}', true, NULL) <> 'active' THEN RAISE EXCEPTION 'FAIL: onay'; END IF;
  o := core.credit_offer();
  IF o -> 'packages' <> '[{"amount_kurus": 50000, "notes": ["En cok secilen"]}, {"amount_kurus": 20000, "notes": ["Aninda", "Faturali"]}]'
     OR o -> 'packages_kurus' <> '[50000, 20000]' OR (o ->> 'refund_window_days')::int <> 30
     OR core.credit_balance() -> 'packages_kurus' <> '[50000, 20000]' THEN RAISE EXCEPTION 'FAIL: teklif %', o; END IF;
  RAISE NOTICE 'ok: onaylanan sira ve maddeler yayinda, kapali paket yok';
END $$;
DO $$
DECLARE v_bill jsonb := '{"kind": "person", "name": "Finans Iki"}';
BEGIN
  PERFORM core.payment_start('paytr', 'n3t75acik', 20000, v_bill, NULL);
  PERFORM core.payment_start('paytr', 'n3t75kapali', 10000, v_bill, NULL);
  RAISE EXCEPTION 'FAIL: kapali paket satildi';
EXCEPTION WHEN invalid_parameter_value THEN
  IF SQLERRM <> 'gecersiz paket' THEN RAISE; END IF;
  RAISE NOTICE 'ok: acik paket satilir, kapali paket satilmaz';
END $$;

-- 6. Denetim izi: uzun aciklamalar ozetle yazilir, satir siniri asilmaz
SELECT core.admin_credit_policy_part(jsonb_build_object('packages', (SELECT jsonb_agg(jsonb_build_object('amount_kurus', i * 1000, 'open', true,
  'notes', (SELECT jsonb_agg(repeat('ş', 80)) FROM generate_series(1, 6)))) FROM generate_series(1, 8) i)), 'uzun') \g /dev/null
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.admin_log WHERE action = 'credit_packages.propose' AND admin_id::text LIKE '%75a_') <> 2
     OR (SELECT payload #>> '{packages,0,notes}' FROM core.admin_log WHERE action = 'credit_packages.propose' AND reason = 'uzun') NOT LIKE 'md5:%'
     OR (SELECT payload #>> '{packages,0,notes,0}' FROM core.admin_log WHERE action = 'credit_packages.propose' AND reason = 'yeni paketler') <> 'En cok secilen'
  THEN RAISE EXCEPTION 'FAIL: denetim izi'; END IF;
  RAISE NOTICE 'ok: denetim izi';
END $$;
ROLLBACK;
\echo '075: hepsi gecti'
