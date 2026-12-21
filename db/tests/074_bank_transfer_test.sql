-- 074 dogrudan havale testi: 074 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/074_bank_transfer_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
-- IBAN ornektir (ISO 13616 saglamasi dogru, gercek bir hesap degildir).
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000074a1', 'Finans Bir'), ('00000000-0000-0000-0000-0000000074a2', 'Finans Iki'),
 ('00000000-0000-0000-0000-0000000074a3', 'Musteri'), ('00000000-0000-0000-0000-0000000074a4', 'Yabanci')) x(id, name);
UPDATE core.nodes SET status = 'proposed', attributes = (attributes - 'rules' - 'pending') || '{"version": 0}'
 WHERE owner_id IS NULL AND kind = 'payment_policy';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"version": 1, "rules": {"packages_kurus":[10000,25000],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":3,"lot_valid_days":null,"vat_rate":0.20,"terms_version":"deneme-1","payment_ttl_minutes":30,"hold_default_hours":720}}'
 WHERE owner_id IS NULL AND kind = 'credit_policy';
RESET ROLE;
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
SELECT ('00000000-0000-0000-0000-0000000074a' || i)::uuid, 'phone', sha256(('074a' || i)::bytea), now() FROM generate_series(1, 4) i;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000074a1', '{finance}') \g /dev/null
SELECT core.admin_grant('00000000-0000-0000-0000-0000000074a2', '{finance}') \g /dev/null
SELECT set_config('t.tr', '{"enabled": true, "iban": "TR330006100519786457841326", "holder": "Deneme A.Ş.", "bank": "Deneme Bankası", "wait_days": 3, "qr": "data:image/png;base64,iVBORw0KGgo="}', true) \g /dev/null
SELECT set_config('t.base', '{"primary": "paytr", "backup": null, "providers": {"paytr": {"enabled": false, "test_mode": false, "methods": ["card"]}}}', true) \g /dev/null
SELECT set_config('t.bill', '{"kind": "person", "name": "Ali Veli", "email": "a@example.com", "address": "Deneme Sk. 1", "city": "Ankara"}', true) \g /dev/null

-- 1. Hesap kurali
DO $$
DECLARE
  c   jsonb := (SELECT attributes -> 'catalog' FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy');
  b   jsonb := current_setting('t.base')::jsonb;
  t   jsonb := current_setting('t.tr')::jsonb;
  bad jsonb;
BEGIN
  IF NOT core.payment_rules_valid(b, c) OR NOT core.payment_rules_valid(b || jsonb_build_object('transfer', t), c)
     OR NOT core.payment_rules_valid(b || jsonb_build_object('transfer', t || '{"qr": null, "enabled": false}'), c) THEN RAISE EXCEPTION 'FAIL: gecerli hesap'; END IF;
  FOREACH bad IN ARRAY ARRAY['null', '1', '[]', '{}', t - 'bank', t || '{"x": 1}', t || '{"iban": "TR330006100519786457841327"}', t || '{"iban": "DE89370400440532013000"}',
      t || '{"iban": null}', t || '{"holder": " "}', t || '{"holder": 5}', t || '{"bank": ""}', t || '{"wait_days": 0}', t || '{"wait_days": 15}', t || '{"wait_days": 2.5}',
      t || '{"enabled": "true"}', t || '{"qr": "https://x/y.png"}', t || '{"qr": "data:image/svg+xml;base64,PHN2Zz4="}', t || '{"qr": 5}',
      t || jsonb_build_object('qr', 'data:image/png;base64,iVBOR' || repeat('A', 90000))] LOOP
    IF coalesce(core.payment_rules_valid(b || jsonb_build_object('transfer', bad), c), false) THEN RAISE EXCEPTION 'FAIL: gecersiz hesap gecti: %', left(bad::text, 200); END IF;
  END LOOP;
  RAISE NOTICE 'ok: hesap kurali';
END $$;

-- 2. Hesap iki kisiyle acilir; onaydan once siparis yok
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.transfer_start('TEST074A0001', 10000, current_setting('t.bill')::jsonb, 'Ali Veli'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K07' THEN RAISE NOTICE 'ok: hesap acilmadan siparis yok'; END $$;
DO $$ BEGIN PERFORM core.admin_transfers(); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye havale listesini goremez'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a1', true) \g /dev/null
SELECT core.admin_payment_propose(current_setting('t.base')::jsonb || jsonb_build_object('transfer', current_setting('t.tr')::jsonb), 'havale') \g /dev/null
DO $$ BEGIN PERFORM core.admin_payment_decide(core.admin_payment_settings() #>> '{pending,at}', true, NULL); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: oneren kendi hesabini onaylayamaz'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a2', true) \g /dev/null
SELECT core.admin_payment_decide(core.admin_payment_settings() #>> '{pending,at}', true, NULL) \g /dev/null

-- 3. Siparis: kod, sure, yineleme; baskasi goremez ve isaretleyemez; kredi yazilmaz
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a3', true) \g /dev/null
DO $$
DECLARE p core.payments%ROWTYPE; v_oid text;
BEGIN
  IF core.payment_settings() #> '{transfer,qr}' IS NOT NULL OR core.payment_settings() #>> '{transfer,iban}' IS NULL
     OR core.transfer_account() ->> 'qr' IS NULL THEN RAISE EXCEPTION 'FAIL: okuma'; END IF;
  v_oid := core.transfer_start('TEST074A0001', 10000, current_setting('t.bill')::jsonb, ' Ali Veli ');
  SELECT * INTO p FROM core.payments WHERE merchant_oid = v_oid;
  IF p.psp <> 'havale' OR p.status <> 'created' OR p.pay_code !~ '^N3[2-9A-HJ-NP-Z]{6}$' OR p.payer_name <> 'Ali Veli'
     OR p.expires_at NOT BETWEEN now() + interval '71 hours' AND now() + interval '73 hours' THEN RAISE EXCEPTION 'FAIL: siparis'; END IF;
  IF core.transfer_start('TEST074A0002', 10000, current_setting('t.bill')::jsonb, 'Ali Veli') <> 'TEST074A0001' THEN RAISE EXCEPTION 'FAIL: yineleme'; END IF;
  IF core.transfer_start('TEST074A0003', 25000, current_setting('t.bill')::jsonb, 'Ali Veli') <> 'TEST074A0003' THEN RAISE EXCEPTION 'FAIL: ikinci siparis'; END IF;
  PERFORM core.transfer_mark('TEST074A0001', true);
  IF (core.credit_balance() ->> 'available_kurus')::int <> 0 THEN RAISE EXCEPTION 'FAIL: beyanla kredi yazildi'; END IF;
  BEGIN PERFORM core.transfer_start('TEST074A0004', 10000, current_setting('t.bill')::jsonb, ' '); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  BEGIN PERFORM core.payment_settle('TEST074A0001', true, 10000, 'x'); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  -- vazgecilen siparis listede kalir, suresi biter; ayni bilgilerle yeni siparis acilabilir
  PERFORM core.transfer_mark('TEST074A0003', false);
  IF core.transfer_start('TEST074A0005', 25000, current_setting('t.bill')::jsonb, 'Ali Veli') <> 'TEST074A0005' THEN RAISE EXCEPTION 'FAIL: vazgecme'; END IF;
  RAISE NOTICE 'ok: siparis, yineleme, bildirim, vazgecme';
END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a4', true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.payments WHERE merchant_oid LIKE 'TEST074%') THEN RAISE EXCEPTION 'FAIL: baskasinin siparisi gorundu'; END IF;
  PERFORM core.transfer_mark('TEST074A0001', true); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baskasinin siparisi'; END $$;

-- 4. Onay: tutar ayni olmali, uye onaylayamaz, kendi siparisi olmaz, iki kez yazilmaz
DO $$ BEGIN PERFORM core.admin_transfer_decide(uuidv7(), true, 10000, NULL); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uye onaylayamaz'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a1', true) \g /dev/null
SELECT core.transfer_start('TEST074B0001', 10000, current_setting('t.bill')::jsonb, 'Finans Bir') \g /dev/null
DO $$
DECLARE
  l  jsonb := core.admin_transfers() -> 'waiting';
  me uuid; a uuid; c uuid;
BEGIN
  SELECT (x ->> 'id')::uuid INTO me FROM jsonb_array_elements(l) x WHERE x ->> 'payer' = 'Finans Bir' AND (x ->> 'mine')::boolean;
  a := (l #>> '{0,id}')::uuid;                                  -- "gonderdim" diyen basta
  IF me IS NULL OR l #>> '{0,sent_at}' IS NULL OR (l #>> '{0,amount_kurus}')::int <> 10000 THEN RAISE EXCEPTION 'FAIL: liste %', l; END IF;
  IF core.admin_settings_waiting() < 1 THEN RAISE EXCEPTION 'FAIL: sayac'; END IF;
  BEGIN PERFORM core.admin_transfer_decide(me, true, 10000, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN PERFORM core.admin_transfer_decide(a, true, 9999, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  BEGIN PERFORM core.admin_transfer_decide(a, false, NULL, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  IF core.admin_transfer_decide(a, true, 10000, NULL) <> 'succeeded' THEN RAISE EXCEPTION 'FAIL: onay'; END IF;
  BEGIN PERFORM core.admin_transfer_decide(a, true, 10000, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN NULL; END;
  SELECT (x ->> 'id')::uuid INTO c FROM jsonb_array_elements(l) x WHERE (x ->> 'late')::boolean AND (x ->> 'amount_kurus')::int = 25000 LIMIT 1;
  IF c IS NOT NULL AND core.admin_transfer_decide(c, false, NULL, 'hesapta yok') <> 'failed' THEN RAISE EXCEPTION 'FAIL: red'; END IF;
  RAISE NOTICE 'ok: onay ve red';
END $$;

-- 5. Kredi ve fatura isi yazildi; iade isciye gitmez, yonetici kapatir
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a3', true) \g /dev/null
DO $$ BEGIN
  IF (core.credit_balance() ->> 'available_kurus')::int <> 10000 THEN RAISE EXCEPTION 'FAIL: kredi'; END IF;
  PERFORM core.card_refund_request((core.credit_balance() #>> '{lots,0,lot_id}')::uuid);
  IF (core.credit_balance() ->> 'available_kurus')::int <> 0 THEN RAISE EXCEPTION 'FAIL: iade istegi'; END IF; END $$;
RESET ROLE; SET ROLE n3_payments;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.payments_claim_refunds('test', 100) r WHERE r.psp = 'havale') THEN RAISE EXCEPTION 'FAIL: iade isciye gitti'; END IF; END $$;
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.jobs j JOIN core.payments p ON p.id = (j.payload ->> 'payment_id')::uuid
       WHERE p.merchant_oid = 'TEST074A0001' AND j.job_type = 'invoice_issue') <> 1 THEN RAISE EXCEPTION 'FAIL: fatura isi'; END IF;
  UPDATE core.payments SET created_at = now() - interval '1 hour' WHERE merchant_oid LIKE 'TEST074%';
  IF EXISTS (SELECT 1 FROM core.payments_unsettled(500) WHERE psp = 'havale') THEN RAISE EXCEPTION 'FAIL: mutabakat havaleyi sordu'; END IF; END $$;
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000074a2', true) \g /dev/null
DO $$
DECLARE r jsonb := core.admin_transfers() #> '{refunds,0}';
BEGIN
  IF (r ->> 'amount_kurus')::int IS DISTINCT FROM 10000 THEN RAISE EXCEPTION 'FAIL: iade listesi'; END IF;
  BEGIN PERFORM core.admin_transfer_refund((r ->> 'op_id')::uuid, true, ' '); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  PERFORM core.admin_transfer_refund((r ->> 'op_id')::uuid, true, 'banka islem 123');
  IF core.admin_transfers() -> 'refunds' <> '[]' THEN RAISE EXCEPTION 'FAIL: iade kapanmadi'; END IF;
  BEGIN PERFORM core.admin_transfer_refund((r ->> 'op_id')::uuid, true, 'yeniden'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN NULL; END;
  RAISE NOTICE 'ok: kredi, fatura isi, iade';
END $$;

-- 6. Kapatma tek kisiyle; yeni siparis acilmaz, hesap gorunmez; bekleyen siparis yine onaylanabilir
SELECT core.admin_payment_close('transfer', 'hesap degisiyor') \g /dev/null
DO $$ BEGIN
  IF core.transfer_account() IS NOT NULL OR core.payment_settings() #>> '{transfer,enabled}' <> 'false' THEN RAISE EXCEPTION 'FAIL: kapatma'; END IF;
  BEGIN PERFORM core.admin_payment_close('transfer', 'yeniden'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN NULL; END;
  BEGIN PERFORM core.transfer_start('TEST074B0002', 10000, current_setting('t.bill')::jsonb, 'Finans Iki'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN SQLSTATE 'N3K07' THEN NULL; END;
  PERFORM core.admin_transfer_decide((SELECT (x ->> 'id')::uuid FROM jsonb_array_elements(core.admin_transfers() -> 'waiting') x WHERE x ->> 'payer' = 'Finans Bir'), true, 10000, NULL);
  RAISE NOTICE 'ok: kapatma';
END $$;

-- 7. Denetim izi: karekodun goruntusu degil ozeti
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.admin_log WHERE admin_id::text LIKE '00000000-0000-0000-0000-0000000074a%' AND action LIKE 'transfer.%') < 3
     OR EXISTS (SELECT 1 FROM core.admin_log WHERE admin_id::text LIKE '00000000-0000-0000-0000-0000000074a%' AND payload::text LIKE '%base64%')
     OR NOT EXISTS (SELECT 1 FROM core.admin_log WHERE action = 'payment_policy.activate' AND payload #>> '{rules,transfer,qr}' LIKE 'md5:%') THEN
    RAISE EXCEPTION 'FAIL: denetim izi'; END IF;
  RAISE NOTICE 'ok: denetim izi'; END $$;
ROLLBACK;
\echo '074 dogrudan havale testi: tum denetimler gecti'
