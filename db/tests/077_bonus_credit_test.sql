-- 077 hediye kredi testi: 077 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/077_bonus_credit_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000077a1', 'Bir'), ('00000000-0000-0000-0000-0000000077a2', 'Iki')) x(id, name);
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
VALUES ('00000000-0000-0000-0000-0000000077a1', 'phone', decode(repeat('71', 32), 'hex'), now()),
       ('00000000-0000-0000-0000-0000000077a2', 'phone', decode(repeat('72', 32), 'hex'), now());
UPDATE core.nodes SET status = 'active', attributes = (attributes - 'pending') || '{"version": 1, "rules": {"packages_kurus":[50000,10000],
  "packages":[{"amount_kurus":50000,"bonus_kurus":5000,"open":true,"notes":[]},{"amount_kurus":10000,"open":true,"notes":[]},
              {"amount_kurus":20000,"bonus_kurus":2000,"open":false,"notes":[]}],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":500000,"refund_window_days":14,
  "refunds_per_month":9,"lot_valid_days":365,"vat_rate":0.2,"terms_version":"deneme","payment_ttl_minutes":30,"hold_default_hours":720}}'
 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"rule": {"kind": "fixed", "amount_kurus": 4000}, "version": 1}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day';

-- 1. Bicim
DO $$
DECLARE r jsonb := (SELECT attributes -> 'rules' FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default');
        b jsonb;
BEGIN
  IF NOT core.credit_rules_valid(r) THEN RAISE EXCEPTION 'FAIL: gecerli kural'; END IF;
  FOREACH b IN ARRAY ARRAY['50001', '-1', '10.5', '"5000"', 'null']::jsonb[] LOOP
    IF coalesce(core.credit_packages_valid(jsonb_set(r -> 'packages', '{0,bonus_kurus}', b)), false) THEN RAISE EXCEPTION 'FAIL: gecersiz hediye %', b; END IF;
  END LOOP;
  RAISE NOTICE 'ok: bicim';
END $$;

-- 2. Yukleme: fatura odenen tutardan, hediye ayri parti; tekrar gelen bildirim ikinci hediye yazmaz; paket degisse de soz tutulur
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000077a1', true) \g /dev/null
DO $$
DECLARE v_bill jsonb := '{"kind": "person", "name": "Bir"}'; p core.payments%ROWTYPE; v_me uuid := core.current_owner();
BEGIN
  PERFORM core.payment_start('paytr', 'n3t77birinci', 50000, v_bill, NULL);
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rules,packages,0,bonus_kurus}', '1000') WHERE owner_id IS NULL AND kind = 'credit_policy';
  -- (yazan cagri ile okuma ayri deyimdedir: ayni deyim eski goruntuyu okur)
  IF core.payment_settle('n3t77birinci', true, 50000, 'r1') <> 'succeeded' OR core.payment_settle('n3t77birinci', true, 50000, 'r1') NOT LIKE 'duplicate%' THEN
    RAISE EXCEPTION 'FAIL: odeme'; END IF;
  SELECT * INTO p FROM core.payments WHERE merchant_oid = 'n3t77birinci';
  IF p.net_kurus + p.vat_kurus <> 50000 OR p.bonus_kurus <> 5000 OR core.credit_available(v_me) <> 55000
     OR (SELECT count(*) FROM core.credit_ledger WHERE payment_id = p.id AND entry_kind = 'bonus') <> 1
     OR (SELECT count(DISTINCT lot_expires_at) FROM core.credit_ledger WHERE payment_id = p.id) <> 1 THEN RAISE EXCEPTION 'FAIL: hediye %', p; END IF;
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rules,packages,0,bonus_kurus}', '5000') WHERE owner_id IS NULL AND kind = 'credit_policy';
  RAISE NOTICE 'ok: odeme ve hediye';
END $$;

-- 3. Once odenen kredi harcanir; iade yalniz odenenden kalan, hediye iptal; iade yapilamazsa ikisi de geri gelir
DO $$
DECLARE v_me uuid := core.current_owner(); v_lot uuid := (SELECT lot_id FROM core.payments WHERE merchant_oid = 'n3t77birinci');
        v_bonus uuid := (SELECT lot_id FROM core.credit_ledger WHERE owner_id = core.current_owner() AND entry_kind = 'bonus'); v_op uuid;
BEGIN
  PERFORM core.credit_take(v_me, 'spend', 4000, v_me, 'sponsored_slot_day', 1, 'listing', gen_random_uuid(), NULL, 'n3t77-1', NULL, NULL);
  IF (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE lot_id = v_lot) <> 46000 OR (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE lot_id = v_bonus) <> 5000 THEN
    RAISE EXCEPTION 'FAIL: harcama sirasi'; END IF;
  BEGIN PERFORM core.card_refund_request(v_bonus); RAISE EXCEPTION 'FAIL: hediye iade edildi';
  EXCEPTION WHEN no_data_found THEN NULL; END;
  v_op := core.card_refund_request(v_lot);
  IF core.credit_available(v_me) <> 0 OR (SELECT refunded_kurus FROM core.payments WHERE lot_id = v_lot) <> 46000
     OR (SELECT (payload ->> 'amount_kurus')::int FROM core.jobs WHERE owner_id = v_me AND job_type = 'psp_refund') <> 46000 THEN RAISE EXCEPTION 'FAIL: iade'; END IF;
  IF core.card_refund_settle(v_op, false, NULL) <> 'restored' OR core.card_refund_settle(v_op, false, NULL) <> 'duplicate' THEN
    RAISE EXCEPTION 'FAIL: iade sonucu'; END IF;
  IF core.credit_available(v_me) <> 51000 OR (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE lot_id = v_bonus) <> 5000 THEN
    RAISE EXCEPTION 'FAIL: geri yazma %', core.credit_available(v_me); END IF;
  v_op := core.card_refund_request(v_lot);
  IF core.card_refund_settle(v_op, true, 'x') <> 'done' THEN RAISE EXCEPTION 'FAIL: iade sonucu'; END IF;
  IF core.credit_available(v_me) <> 0 THEN RAISE EXCEPTION 'FAIL: iade tamam'; END IF;
  RAISE NOTICE 'ok: harcama ve iade';
END $$;

-- 4. Hediyesiz paket, dogrudan ucret odemesi ve basarisiz odeme hediye yazmaz; en cok bakiye hediyeyi sayar; suresi dolan hediye duser
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000077a2', true) \g /dev/null
DO $$
DECLARE v_bill jsonb := '{"kind": "person", "name": "Iki"}'; v_me uuid := core.current_owner();
BEGIN
  PERFORM core.payment_start('paytr', 'n3t77kucuk1', 10000, v_bill, NULL);
  PERFORM core.payment_settle('n3t77kucuk1', true, 10000, 'r2');
  PERFORM core.payment_start('paytr', 'n3t77basarisiz', 50000, v_bill, NULL);
  PERFORM core.payment_settle('n3t77basarisiz', false, NULL, NULL, 'red');
  PERFORM core.payment_start('paytr', 'n3t77ucret1', 4000, v_bill, jsonb_build_object('price_key', 'sponsored_slot_day', 'expected_kurus', 4000,
            'ref_kind', 'listing', 'ref_id', gen_random_uuid(), 'key', 'n3t77-2'));
  PERFORM core.payment_settle('n3t77ucret1', true, 4000, 'r3');
  IF EXISTS (SELECT 1 FROM core.credit_ledger WHERE owner_id = v_me AND entry_kind = 'bonus') OR core.credit_available(v_me) <> 10000 THEN
    RAISE EXCEPTION 'FAIL: beklenmeyen hediye'; END IF;
  UPDATE core.nodes SET attributes = jsonb_set(jsonb_set(attributes, '{rules,max_topup_kurus}', '60000'), '{rules,max_balance_kurus}', '64999') WHERE owner_id IS NULL AND kind = 'credit_policy';
  BEGIN PERFORM core.payment_start('paytr', 'n3t77fazla1', 50000, v_bill, NULL); RAISE EXCEPTION 'FAIL: bakiye siniri';
  EXCEPTION WHEN SQLSTATE 'N3K06' THEN NULL; END;
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rules,max_balance_kurus}', '65000') WHERE owner_id IS NULL AND kind = 'credit_policy';
  PERFORM core.payment_start('paytr', 'n3t77buyuk1', 50000, v_bill, NULL);
  PERFORM core.payment_settle('n3t77buyuk1', true, 50000, 'r4');
  IF core.credit_available(v_me) <> 65000 THEN RAISE EXCEPTION 'FAIL: bakiye %', core.credit_available(v_me); END IF;
  RAISE NOTICE 'ok: hediyesiz yollar ve ust sinir';
END $$;
RESET ROLE;
ALTER TABLE core.credit_ledger DISABLE TRIGGER USER;
UPDATE core.credit_ledger SET lot_expires_at = now() - interval '1 day' WHERE owner_id = '00000000-0000-0000-0000-0000000077a2' AND lot_expires_at IS NOT NULL;
ALTER TABLE core.credit_ledger ENABLE TRIGGER USER;
SET ROLE n3_admin;
DO $$
DECLARE v_rows text;
BEGIN
  PERFORM core.credit_expire_due();
  IF (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE owner_id = '00000000-0000-0000-0000-0000000077a2') <> 0 THEN RAISE EXCEPTION 'FAIL: sure dolumu'; END IF;
  SELECT string_agg(a.check_name, ',') INTO v_rows FROM core.credit_audit() a
   WHERE a.ref IN (SELECT id FROM core.payments WHERE merchant_oid LIKE 'n3t77%') OR a.ref IN (SELECT id FROM core.credit_ledger WHERE owner_id::text LIKE '%77a_');
  IF v_rows IS NOT NULL THEN RAISE EXCEPTION 'FAIL: mutabakat %', v_rows; END IF;
  RAISE NOTICE 'ok: sure dolumu ve mutabakat';
END $$;
ROLLBACK;
\echo '077: hepsi gecti'
