-- 070 ture gore fiyat testi: 070 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/070_price_by_type_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000070a1', 'Isletme'), ('00000000-0000-0000-0000-0000000070a2', 'Finans')) x(id, name);
INSERT INTO core.nodes (kind, name, visibility, status, source, attributes) VALUES
 ('type', 't70_ust', 'public', 'active', 'system', '{"label": "Ust", "parents": []}'),
 ('type', 't70_orta', 'public', 'active', 'system', '{"label": "Orta", "parents": ["t70_ust"]}'),
 ('type', 't70_alt', 'public', 'active', 'system', '{"label": "Alt", "parents": ["t70_orta"]}'),
 ('type', 't70_dongu', 'public', 'active', 'system', '{"label": "Dongu", "parents": ["t70_dongu"]}');
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000070b1', '00000000-0000-0000-0000-0000000070a1', 'listing', 'Alt kayit', 'private', 'active', 'user', '{"type": "t70_alt"}'),
 ('00000000-0000-0000-0000-0000000070b2', '00000000-0000-0000-0000-0000000070a1', 'listing', 'Baska kayit', 'private', 'active', 'user', '{"trade": "t70_dongu"}');
UPDATE core.nodes SET status = 'active', attributes = attributes || '{"version": 1, "rule": {"kind": "by_key", "field": "type_key",
       "amounts": {"t70_ust": 5000}, "default_kurus": null}}'
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day';
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000070a2', '{finance}') \g /dev/null

-- 1. Ust turun fiyati iki basamak alttaki ture gecer; ture yazilmamis kayit kapali; baskasinin kaydi gorunmez
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000070a1', true) \g /dev/null
DO $$ BEGIN
  IF (SELECT amount_kurus FROM core.sponsor_quote('00000000-0000-0000-0000-0000000070b1')) IS DISTINCT FROM 5000 THEN RAISE EXCEPTION 'FAIL: ust tur'; END IF;
  IF EXISTS (SELECT 1 FROM core.sponsor_quote('00000000-0000-0000-0000-0000000070b2')) THEN RAISE EXCEPTION 'FAIL: kapali tur'; END IF;
  RAISE NOTICE 'ok: ust turun fiyati alta gecer, fiyatsiz tur kapali'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000070a2', true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.sponsor_quote('00000000-0000-0000-0000-0000000070b1')) THEN RAISE EXCEPTION 'FAIL: baskasinin kaydi'; END IF;
  RAISE NOTICE 'ok: yalniz kendi kaydi'; END $$;

-- 2. En yakin tur kazanir; hicbiri yoksa "listede olmayanlar"
RESET ROLE; SET ROLE n3_admin;
UPDATE core.nodes SET attributes = jsonb_set(attributes, '{rule}', '{"kind": "by_key", "field": "type_key",
       "amounts": {"t70_ust": 5000, "t70_orta": 7000}, "default_kurus": 1000}')
 WHERE owner_id IS NULL AND kind = 'price' AND name = 'sponsored_slot_day';
DO $$ BEGIN
  IF (SELECT amount_kurus FROM core.credit_price_calc('sponsored_slot_day', '{"type_key": "t70_alt"}')) <> 7000
     OR (SELECT amount_kurus FROM core.credit_price_calc('sponsored_slot_day', '{"type_key": "t70_ust"}')) <> 5000
     OR (SELECT amount_kurus FROM core.credit_price_calc('sponsored_slot_day', '{"type_key": "t70_dongu"}')) <> 1000
     OR (SELECT amount_kurus FROM core.credit_price_calc('sponsored_slot_day', NULL)) <> 1000 THEN RAISE EXCEPTION 'FAIL: en yakin tur'; END IF;
  RAISE NOTICE 'ok: en yakin tur kazanir, dongu durur'; END $$;
RESET ROLE;

-- 3. Kalemin temelinde olmayan kural onerilemez
SET ROLE n3_app;
DO $$ BEGIN PERFORM core.admin_price_propose('sponsored_slot_day', '{"kind": "percent", "bps": 500, "min_kurus": 100, "max_kurus": 900}', 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gun fiyati yuzde olamaz'; END $$;
DO $$ BEGIN PERFORM core.admin_price_propose('sponsored_slot_day', '{"kind": "by_key", "field": "source", "amounts": {"booking": 100}, "default_kurus": null}', 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gun fiyati isleme gore olamaz'; END $$;
DO $$ BEGIN
  PERFORM core.admin_price_propose('sponsored_slot_day', '{"kind": "by_key", "field": "type_key", "amounts": {"t70_ust": 100}, "default_kurus": null}', 'deneme');
  PERFORM core.admin_price_propose('promo_result', '{"kind": "percent", "bps": 500, "min_kurus": 100, "max_kurus": 900}', 'deneme');
  RAISE NOTICE 'ok: uygun kural onerilir'; END $$;
DO $$ BEGIN PERFORM core.sponsor_basis('00000000-0000-0000-0000-0000000070b1'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: ic fonksiyonlar uygulamaya kapali'; END $$;
RESET ROLE;
\echo '070 ture gore fiyat testi: tum denetimler gecti'
ROLLBACK;
