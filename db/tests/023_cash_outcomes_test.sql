-- 023 testi: islemler sonucunu yazar, defter yalniz okur. Bos (deneme) veritabaninda, 022 ve 023 kurulduktan sonra:
--   psql -f db/tests/023_cash_outcomes_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000fa';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000fa','00000000-0000-0000-0000-00000000000a','listing','Salon','public','active','user','{"capabilities":["booking"]}');
-- gecmis onayli (aday), gelecek onayli (saati gelmedi), gecmis onayli sonra iptal (gecersiz)
INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status, kind) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fa','00000000-0000-0000-0000-00000000000c','[{"name":"Kesim","minutes":30,"price_try":400}]', now()-interval '3 hours', now()-interval '150 min', now()-interval '4 hours','{"name":"M","phone":"5"}','confirmed','slot'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fa','00000000-0000-0000-0000-00000000000c','[{"name":"Fön","minutes":30,"price_try":200}]', now()+interval '1 day', now()+interval '1 day 30 min', now()+interval '1 hour','{"name":"M","phone":"5"}','confirmed','slot'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fa','00000000-0000-0000-0000-00000000000c','[{"name":"Boya","minutes":30,"price_try":900}]', now()-interval '5 hours', now()-interval '270 min', now()-interval '6 hours','{"name":"M","phone":"5"}','confirmed','slot');
UPDATE core.bookings SET status = 'cancelled' WHERE listing_id = '00000000-0000-0000-0000-0000000000fa' AND services -> 0 ->> 'name' = 'Boya';
-- yeni bir islem turu: defter kodu degismeden aday olur
SELECT core.cash_outcome_put('ornek_tur', '00000000-0000-0000-0000-0000000000e1', '00000000-0000-0000-0000-00000000000a',
  '00000000-0000-0000-0000-0000000000fa', 'income', 12345, 'Örnek iş', 'yeni tür', current_date);
RESET ROLE;

SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT source, amount_kurus, category, note FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fa') ORDER BY source;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fa')) <> 2 THEN RAISE EXCEPTION 'FAIL: 2 aday (gecmis randevu + yeni tur)'; END IF;
  IF EXISTS (SELECT 1 FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fa') WHERE note IN ('Fön', 'Boya')) THEN RAISE EXCEPTION 'FAIL: gelecek/iptal aday olmaz'; END IF;
END $$;
SELECT core.cash_record('00000000-0000-0000-0000-0000000000fa', 'ornek_tur', '00000000-0000-0000-0000-0000000000e1') IS NOT NULL AS yeni_tur_yazildi;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000fa','income',100,'x',current_date); END $$;
DO $$ BEGIN INSERT INTO core.cash_outcomes (source, ref_id, owner_id, listing_id, kind, amount_kurus, category, occurred_on) VALUES ('x', gen_random_uuid(), '00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fa','income',1,'x',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama sonuc yazamaz'; END $$;
DO $$ BEGIN PERFORM core.cash_outcome_put('x', gen_random_uuid(), '00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fa','income',1,'x',NULL,current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: sonuc fonksiyonu disariya kapali'; END $$;
COMMIT;
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cashbook_entries WHERE listing_id = '00000000-0000-0000-0000-0000000000fa' AND source = 'ornek_tur') <> 1 THEN RAISE EXCEPTION 'FAIL: yeni tur deftere yazildi'; END IF;
  RAISE NOTICE 'ok: yeni islem turu kod degismeden deftere yazildi';
END $$;
