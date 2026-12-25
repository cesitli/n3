-- 076 ucretli adimi dogrudan odeme testi: 076 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/076_pay_and_publish_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000076a1', 'Satan'), ('00000000-0000-0000-0000-0000000076a2', 'Yabanci')) x(id, name);
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"version": 1, "rules": {"packages_kurus":[10000],
  "max_topup_kurus":500000,"daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":3,"lot_valid_days":null,"vat_rate":0.20,"terms_version":"deneme-1","payment_ttl_minutes":30,"hold_default_hours":720}}'
 WHERE owner_id IS NULL AND kind = 'credit_policy';
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"version": 1, "rule": {"kind": "fixed", "amount_kurus": 3000}}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
RESET ROLE;
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
SELECT ('00000000-0000-0000-0000-0000000076a' || i)::uuid, 'phone', sha256(('076a' || i)::bytea), now() FROM generate_series(1, 2) i;
-- b1 yayinlanabilir, b2 kapali, b3 onaysiz (on_payment yok), b4 ozel nitelikli, b5 bozuk anlik goruntu
INSERT INTO core.intents (id, owner_id, kind, state, goal_summary, constraints, ttl_expires_at)
SELECT ('00000000-0000-0000-0000-0000000076b' || x.n)::uuid, '00000000-0000-0000-0000-0000000076a1', 'service_request', x.st, 'Evimi satmak istiyorum',
       x.c::jsonb, now() + interval '2 days' FROM (VALUES
 (1, 'draft', '{"k": 1, "on_payment": {"name": "Ev", "days": 14, "attributes": {"type": "konut"}}}'),
 (2, 'cancelled', '{"on_payment": {"name": "Ev", "days": 14, "attributes": {}}}'), (3, 'draft', '{}'),
 (4, 'draft', '{"sensitive_flag": true, "on_payment": {"name": "Ev", "days": 14, "attributes": {}}}'),
 (5, 'draft', '{"on_payment": {"name": "Ev", "days": "x", "attributes": {}}}')) x(n, st, c);

CREATE FUNCTION pg_temp.price(p_kurus integer) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('role', 'n3_admin', true);
  UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rule,amount_kurus}', to_jsonb(p_kurus)) WHERE owner_id IS NULL AND kind = 'price' AND name = 'listing_fee';
  PERFORM set_config('role', 'none', true);
END $$;
-- Siparisi acar ve sonuclandirir; spend_result doner
CREATE FUNCTION pg_temp.pay(p_oid text, p_intent uuid, p_key text, p_ok boolean DEFAULT true, p_new_price integer DEFAULT NULL) RETURNS text
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM core.payment_start('fake', p_oid, 3000, '{"kind": "person", "name": "Ali Veli", "email": "a@example.com", "address": "Deneme Sk. 1", "city": "Ankara"}',
    jsonb_build_object('price_key', 'listing_fee', 'expected_kurus', 3000, 'ref_kind', 'intent', 'ref_id', p_intent, 'basis', NULL, 'publish', true, 'key', p_key));
  IF p_new_price IS NOT NULL THEN PERFORM pg_temp.price(p_new_price); END IF;      -- odeme beklerken fiyat degisti
  PERFORM core.payment_settle(p_oid, p_ok, 3000, 'ref-' || p_oid, NULL);
  RETURN (SELECT spend_result FROM core.payments WHERE merchant_oid = p_oid);
END $$;
CREATE FUNCTION pg_temp.balance() RETURNS bigint LANGUAGE sql AS
$$ SELECT coalesce(sum(amount_kurus), 0) FROM core.credit_ledger WHERE owner_id = '00000000-0000-0000-0000-0000000076a1' $$;
CREATE FUNCTION pg_temp.listings() RETURNS bigint LANGUAGE sql AS
$$ SELECT count(*) FROM core.nodes WHERE owner_id = '00000000-0000-0000-0000-0000000076a1' AND kind = 'listing' $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000076a1', true) \g /dev/null

-- 1. Basarisiz odeme hicbir sey yapmaz; basarili odeme krediyi yazar, ucreti duser, ilani yayinlar, fatura isini acar
DO $$
DECLARE n core.nodes%ROWTYPE; i core.intents%ROWTYPE; v text;
BEGIN
  v := pg_temp.pay('TEST076A0001', '00000000-0000-0000-0000-0000000076b1', 'k1', false);
  IF v IS NOT NULL OR pg_temp.balance() <> 0 OR pg_temp.listings() <> 0 THEN RAISE EXCEPTION 'FAIL: basarisiz odeme'; END IF;
  v := pg_temp.pay('TEST076A0002', '00000000-0000-0000-0000-0000000076b1', 'k1');
  IF v <> 'spent' OR pg_temp.balance() <> 0 OR pg_temp.listings() <> 1 THEN RAISE EXCEPTION 'FAIL: odeme ve yayin: %, %', v, pg_temp.balance(); END IF;
  SELECT * INTO i FROM core.intents WHERE id = '00000000-0000-0000-0000-0000000076b1';
  SELECT * INTO n FROM core.nodes WHERE id = (i.constraints ->> 'listing_id')::uuid;
  IF n.visibility <> 'public' OR n.status <> 'active' OR n.name <> 'Ev' OR n.attributes ->> 'type' <> 'konut' OR i.constraints ? 'on_payment'
     OR i.constraints ->> 'k' <> '1' OR (n.attributes ->> 'expires_at')::timestamptz <> now() + interval '14 days'
     OR i.ttl_expires_at <> now() + interval '14 days' THEN RAISE EXCEPTION 'FAIL: ilan'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.jobs j JOIN core.payments p ON j.payload ->> 'payment_id' = p.id::text WHERE p.merchant_oid = 'TEST076A0002' AND j.job_type = 'invoice_issue')
     OR NOT EXISTS (SELECT 1 FROM core.credit_ledger WHERE entry_kind = 'spend' AND intent_id = i.id AND idem_key LIKE 'charge:k1%')
     OR NOT EXISTS (SELECT 1 FROM core.events WHERE intent_id = i.id AND kind = 'visibility_on') THEN RAISE EXCEPTION 'FAIL: fatura, defter ya da olay'; END IF;
  RAISE NOTICE 'ok: odeme, yayin ve fatura birlikte';
END $$;

-- 2. Yayinlanamayan ya da fiyati degisen is: ucret dusmez, para kredi olarak kalir, odeme basarili sayilir
DO $$
DECLARE r record; v text; b bigint := 0;
BEGIN
  FOR r IN SELECT * FROM (VALUES ('TEST076A0011', 1, 'k1', 'not_published'), ('TEST076A0012', 2, 'k2', 'not_published'),
      ('TEST076A0013', 3, 'k3', 'not_published'), ('TEST076A0014', 4, 'k4', 'not_published'), ('TEST076A0015', 5, 'k5', 'not_spent:%')) x(oid, n, k, want) LOOP
    v := pg_temp.pay(r.oid, ('00000000-0000-0000-0000-0000000076b' || r.n)::uuid, r.k);
    b := b + 3000;
    IF v NOT LIKE r.want OR pg_temp.balance() <> b OR pg_temp.listings() <> 1
       OR (SELECT status FROM core.payments WHERE merchant_oid = r.oid) <> 'succeeded' THEN RAISE EXCEPTION 'FAIL: %, %, %', r.oid, v, pg_temp.balance(); END IF;
  END LOOP;
  UPDATE core.intents SET constraints = '{"on_payment": {"name": "Ev", "days": 14, "attributes": {}}}' WHERE id = '00000000-0000-0000-0000-0000000076b3';
  v := pg_temp.pay('TEST076A0016', '00000000-0000-0000-0000-0000000076b3', 'k3', true, 2900);
  IF v <> 'price_changed_or_done' OR pg_temp.balance() <> b + 3000 OR pg_temp.listings() <> 1 THEN RAISE EXCEPTION 'FAIL: fiyat degisti: %', v; END IF;
  RAISE NOTICE 'ok: yayinlanamayanda para kredi olarak kalir';
END $$;

-- 3. Baskasinin isi yayinlanmaz; uygulama rolu yayin islevlerini cagiramaz
SELECT pg_temp.price(3000) \g /dev/null
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000076a2', true) \g /dev/null
DO $$ BEGIN
  IF pg_temp.pay('TEST076A0021', '00000000-0000-0000-0000-0000000076b3', 'k9') <> 'not_published' OR pg_temp.listings() <> 1 THEN RAISE EXCEPTION 'FAIL: baskasinin isi'; END IF;
  RAISE NOTICE 'ok: baskasinin isi yayinlanmaz';
END $$;
SET ROLE n3_app;
DO $$ BEGIN PERFORM core.paid_publish('00000000-0000-0000-0000-0000000076a1', '00000000-0000-0000-0000-0000000076b3'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yayini yalniz odeme sonucu yapar'; END $$;
RESET ROLE;
ROLLBACK;
