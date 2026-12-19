-- 022 gelir-gider defteri testi: bos (deneme) veritabaninda, 012, 016, 020 ve 022 kurulduktan sonra:
--   psql -f db/tests/022_cashbook_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
-- Basarisiz bir denetim 'FAIL' ile durur (ON_ERROR_STOP).
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.cashbook_entries WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.stock_moves WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.shop_orders WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.bookings WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.members WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000b','00000000-0000-0000-0000-00000000000b','person','Muhasebeci','private','active','user'),
 ('00000000-0000-0000-0000-00000000000e','00000000-0000-0000-0000-00000000000e','person','Yonetici','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Yabanci','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000a','listing','Bal Evi','public','active','user',
  '{"capabilities":["order","booking"],"order":{"items":[{"name":"Bal · 1 kg","price_try":450,"stock":10}],"delivery":[{"kind":"pickup"}]}}');
-- teslim edilmis siparis (900 TL), teslim edilmemis siparis, gecmis onayli randevu (fiyatli 300 TL), fiyatsiz randevu
INSERT INTO core.shop_orders (owner_id, listing_id, customer_id, items, delivery, total_try, hold_until, contact, status, decided_at) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000c',
  '[{"name":"Bal · 1 kg","qty":2}]','{"kind":"pickup"}',900, now()+interval '1 day','{"name":"M","phone":"5"}','fulfilled', now()),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000c',
  '[{"name":"Bal · 1 kg","qty":1}]','{"kind":"pickup"}',450, now()+interval '1 day','{"name":"M","phone":"5"}','accepted', now());
INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status, kind) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000c',
  '[{"name":"Tadım","minutes":30,"price_try":300}]', now()-interval '2 hours', now()-interval '90 min', now()-interval '3 hours','{"name":"M","phone":"5"}','confirmed','slot'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000c',
  '[{"name":"Gezi","minutes":30}]', now()-interval '5 hours', now()-interval '270 min', now()-interval '6 hours','{"name":"M","phone":"5"}','confirmed','slot');
-- uyeler: muhasebeci yalniz gorur; yonetici yazar
INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, status, invite_expires, accepted_at, access_until) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000b','Mali müşavir','accountant','{cashbook.read,order.read}','active', now(), now(), now()+interval '30 days'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000e','Yönetici','manager','{cashbook.read,cashbook.write}','active', now(), now(), NULL);
RESET ROLE;

SET ROLE n3_app;
-- sahip -------------------------------------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
-- mal gelisi (birim maliyet 300 TL × 20) → gider adayi
SELECT (core.stock_move('00000000-0000-0000-0000-0000000000f9','Bal · 1 kg','restock',20, NULL, 300)).stock AS stok;
SELECT source, kind, amount_kurus, category FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9') ORDER BY source;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9')) <> 3 THEN RAISE EXCEPTION 'FAIL: 3 aday (siparis, fiyatli randevu, mal gelisi)'; END IF;
  IF (SELECT amount_kurus FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9') WHERE source = 'order') <> 90000 THEN RAISE EXCEPTION 'FAIL: siparis 900 TL'; END IF;
  IF (SELECT amount_kurus FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9') WHERE source = 'stock') <> 600000 THEN RAISE EXCEPTION 'FAIL: mal 6000 TL'; END IF;
END $$;
-- elle kayit: kira 12.500,50 TL gider; satis 1.000 TL gelir
SELECT core.cash_add('00000000-0000-0000-0000-0000000000f9','expense',1250050,'Kira',(now() AT TIME ZONE 'Europe/Istanbul')::date,'Aralık kirası','transfer') AS kira \gset
SELECT core.cash_add('00000000-0000-0000-0000-0000000000f9','income',100000,'Satış',(now() AT TIME ZONE 'Europe/Istanbul')::date) AS satis \gset
-- adaylari deftere yaz (tutar cekirdekten)
SELECT core.cash_record('00000000-0000-0000-0000-0000000000f9', source, ref_id, 'cash') FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9');
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9')) <> 0 THEN RAISE EXCEPTION 'FAIL: yazilan aday kalmaz'; END IF;
END $$;
DO $$ BEGIN PERFORM core.cash_record('00000000-0000-0000-0000-0000000000f9','order',(SELECT id FROM core.shop_orders WHERE status='fulfilled' AND listing_id='00000000-0000-0000-0000-0000000000f9')); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: ayni is iki kez yazilmaz'; END $$;
DO $$ BEGIN PERFORM core.cash_record('00000000-0000-0000-0000-0000000000f9','order',(SELECT id FROM core.shop_orders WHERE status='accepted' AND listing_id='00000000-0000-0000-0000-0000000000f9')); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: teslim edilmemis siparis yazilmaz'; END $$;
-- gecersiz girdiler
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','income',0,'Satış',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: sifir tutar olmaz'; END $$;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','income',-5,'Satış',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: eksi tutar elle yazilmaz'; END $$;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','income',100,'Satış',current_date + 30); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: ileri tarih olmaz'; END $$;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','gift',100,'Satış',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: tur gecersiz'; END $$;
-- duzeltme: ters kayit; ikinci kez olmaz; ters kayit duzeltilmez
SELECT core.cash_reverse(:'satis'::uuid) AS ters \gset
SELECT set_config('t.satis', :'satis', false) \g /dev/null
SELECT set_config('t.ters', :'ters', false) \g /dev/null
DO $$ BEGIN PERFORM core.cash_reverse(current_setting('t.satis')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: bir kez duzeltilir'; END $$;
DO $$ BEGIN PERFORM core.cash_reverse(current_setting('t.ters')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: ters kayit duzeltilmez'; END $$;
DO $$ BEGIN UPDATE core.cashbook_entries SET amount_kurus = 1; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: kayit degistirilemez'; END $$;
DO $$ BEGIN DELETE FROM core.cashbook_entries; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: kayit silinemez'; END $$;
DO $$ BEGIN INSERT INTO core.cashbook_entries (owner_id, listing_id, kind, amount_kurus, category, occurred_on) VALUES ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','income',1,'x',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: dogrudan yazilamaz'; END $$;
-- donem toplami: gelir 900 + 300 (+1000 −1000) = 1200 TL; gider 12500,50 + 6000 = 18500,50 TL
SELECT kind, category, total_kurus, entries FROM core.cash_totals('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1);
DO $$ BEGIN
  IF (SELECT sum(total_kurus) FROM core.cash_totals('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1) WHERE kind = 'income') <> 120000 THEN RAISE EXCEPTION 'FAIL: gelir 1200 TL'; END IF;
  IF (SELECT sum(total_kurus) FROM core.cash_totals('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1) WHERE kind = 'expense') <> 1850050 THEN RAISE EXCEPTION 'FAIL: gider 18500,50 TL'; END IF;
  IF EXISTS (SELECT 1 FROM core.cash_totals('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1) WHERE category = 'Satış') THEN RAISE EXCEPTION 'FAIL: duzeltilen kategori sifirlanir'; END IF;
  IF NOT (SELECT reversed FROM core.cash_entries('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1) WHERE id = current_setting('t.satis')::uuid) THEN RAISE EXCEPTION 'FAIL: duzeltildi isareti'; END IF;
END $$;
-- duzeltilen is yeniden aday olur
SELECT core.cash_reverse(id) FROM core.cashbook_entries WHERE listing_id = '00000000-0000-0000-0000-0000000000f9' AND source = 'order' AND reverses IS NULL;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000f9') WHERE source = 'order') <> 1 THEN RAISE EXCEPTION 'FAIL: duzeltilen siparis yeniden yazilabilir'; END IF;
END $$;
SELECT category, uses FROM core.cash_categories('00000000-0000-0000-0000-0000000000f9', 'expense');
COMMIT;

-- muhasebeci: gorur, yazamaz ------------------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_entries('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1)) < 6 THEN RAISE EXCEPTION 'FAIL: muhasebeci gorur'; END IF;
  IF (SELECT count(*) FROM core.cashbook_entries) <> 0 THEN RAISE EXCEPTION 'FAIL: tabloyu dogrudan goremez'; END IF;
END $$;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','income',100,'Satış',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: muhasebeci yazamaz'; END $$;
DO $$ BEGIN PERFORM core.cash_candidates('00000000-0000-0000-0000-0000000000f9'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: muhasebeci aday gormez'; END $$;
COMMIT;
-- suresi biten muhasebeci goremez
RESET ROLE; SET ROLE n3_admin;
UPDATE core.members SET access_until = now() - interval '1 minute' WHERE member_id = '00000000-0000-0000-0000-00000000000b' AND listing_id = '00000000-0000-0000-0000-0000000000f9';
RESET ROLE; SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
DO $$ BEGIN PERFORM core.cash_entries('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: suresi biten muhasebeci goremez'; END $$;
COMMIT;

-- yonetici (cashbook.write): yazar ve duzeltir; kayit sahibin defterine yazilir ---------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000e',true) \g /dev/null
SELECT core.cash_add('00000000-0000-0000-0000-0000000000f9','expense',45000,'Elektrik',current_date) AS fatura \gset
SELECT core.cash_reverse(:'fatura'::uuid) IS NOT NULL AS yonetici_duzeltti;
DO $$ BEGIN
  IF (SELECT by_owner FROM core.cash_entries('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1) WHERE category = 'Elektrik' AND reverses IS NULL) THEN RAISE EXCEPTION 'FAIL: yazan uye'; END IF;
END $$;
COMMIT;

-- yabanci: hicbir sey yapamaz -------------------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
DO $$ BEGIN PERFORM core.cash_entries('00000000-0000-0000-0000-0000000000f9', current_date - 1, current_date + 1); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci goremez'; END $$;
DO $$ BEGIN PERFORM core.cash_add('00000000-0000-0000-0000-0000000000f9','income',100,'Satış',current_date); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci yazamaz'; END $$;
DO $$ BEGIN PERFORM core.cash_reverse(current_setting('t.satis')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci duzeltemez'; END $$;
COMMIT;
RESET ROLE;
SELECT kind, count(*) AS kayit FROM core.cashbook_entries WHERE listing_id = '00000000-0000-0000-0000-0000000000f9' GROUP BY 1 ORDER BY 1;
