-- 053 kredi defteri testi: 053 kurulduktan sonra, bos (deneme) veritabaninda:
--   psql -f db/tests/053_credit_test.sql
-- Tamami tek islemde calisir ve ROLLBACK ile biter: veri birakmaz (defter yalniz eklenir, silinemez).
-- Basarisiz bir denetim 'FAIL' ile durur (ON_ERROR_STOP).
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
-- ---------------------------------------------------------------------------------------------------------
-- Kurulum (super kullanici): A isletme sahibi (dogrulanmis), B dogrulanmamis, C yabanci (dogrulanmis),
-- G misafir, F1/F2 finans yoneticileri, O kurum.
-- ---------------------------------------------------------------------------------------------------------
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000053a1','00000000-0000-0000-0000-0000000053a1','person','Sahip A','private','active','user','{}'),
 ('00000000-0000-0000-0000-0000000053b1','00000000-0000-0000-0000-0000000053b1','person','Dogrulanmamis B','private','active','user','{}'),
 ('00000000-0000-0000-0000-0000000053c1','00000000-0000-0000-0000-0000000053c1','person','Yabanci C','private','active','user','{}'),
 ('00000000-0000-0000-0000-0000000053d1','00000000-0000-0000-0000-0000000053d1','person','Misafir','private','active','system','{"guest":true}'),
 ('00000000-0000-0000-0000-0000000053f1','00000000-0000-0000-0000-0000000053f1','person','Finans 1','private','active','user','{}'),
 ('00000000-0000-0000-0000-0000000053f2','00000000-0000-0000-0000-0000000053f2','person','Finans 2','private','active','user','{}'),
 ('00000000-0000-0000-0000-0000000053e1','00000000-0000-0000-0000-0000000053e1','org','Kurum O','private','active','user','{}');
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES
 ('00000000-0000-0000-0000-0000000053a1','phone', sha256('053a'), now()),
 ('00000000-0000-0000-0000-0000000053c1','phone', sha256('053c'), now()),
 ('00000000-0000-0000-0000-0000000053d1','phone', sha256('053d'), now()),
 ('00000000-0000-0000-0000-0000000053b1','phone', sha256('053b'), NULL);
SELECT core.admin_grant('00000000-0000-0000-0000-0000000053f1', '{finance}') \g /dev/null
SELECT core.admin_grant('00000000-0000-0000-0000-0000000053f2', '{finance}') \g /dev/null
-- Veritabaninda daha once acilmis fiyat/politika varsa (ornegin uctan uca testlerden) bu islemde kapali baslar.
SET ROLE n3_admin;
UPDATE core.nodes SET status = 'proposed',
       attributes = (attributes - 'rule' - 'pending' - 'approved_by' - 'approved_at') || '{"version": 0}'
 WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------------
-- 1. Politika ve fiyat: dort goz; acilmadan yukleme kapali
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053X',10000,'{"kind":"person","name":"Ali Veli"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K07' THEN RAISE NOTICE 'ok: politika acilmadan yukleme kapali'; END $$;
DO $$ BEGIN PERFORM core.admin_price_propose('listing_fee','{"kind":"fixed","amount_kurus":2000}','deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yonetici olmayan fiyat oneremez'; END $$;

SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053f1',true) \g /dev/null
SELECT core.admin_credit_policy_propose('{"packages_kurus":[2000,10000,25000,1000000],"max_topup_kurus":500000,
  "daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
  "refunds_per_month":3,"lot_valid_days":null,"vat_rate":0.20,"terms_version":"deneme-1","payment_ttl_minutes":30,
  "hold_default_hours":720}', 'deneme politikasi') \g /dev/null
DO $$ BEGIN PERFORM core.admin_credit_policy_decide(true, 'kendi onayim'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: oneren yonetici kendisi acamaz'; END $$;
DO $$ BEGIN PERFORM core.admin_credit_policy_propose('{"packages_kurus":[2000],"bilinmeyen":1}', 'bozuk'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bozuk politika reddedilir'; END $$;
DO $$ BEGIN PERFORM core.admin_price_propose('listing_fee','{"kind":"fixed","amount_kurus":0}','sifir'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: sifir fiyat olmaz'; END $$;
SELECT core.admin_price_propose('listing_fee','{"kind":"fixed","amount_kurus":2000}','ilan ucreti') \g /dev/null
SELECT core.admin_price_propose('match_fee','{"kind":"percent","bps":500,"min_kurus":1000,"max_kurus":20000}','eslesme') \g /dev/null
SELECT core.admin_price_propose('promo_result','{"kind":"by_key","field":"type_key","amounts":{"berber":3000,"dis_klinigi":15000},"default_kurus":5000}','tanitim') \g /dev/null

SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053f2',true) \g /dev/null
SELECT core.admin_credit_policy_decide(true, 'onay') \g /dev/null
SELECT core.admin_price_decide('listing_fee', true, 'onay') \g /dev/null
SELECT core.admin_price_decide('match_fee', true, 'onay') \g /dev/null
SELECT core.admin_price_decide('promo_result', true, 'onay') \g /dev/null
DO $$ BEGIN
  IF (SELECT amount_kurus FROM core.credit_quote('listing_fee')) <> 2000 THEN RAISE EXCEPTION 'FAIL: sabit 20 TL'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('match_fee', '{"value_kurus":100000}')) <> 5000 THEN RAISE EXCEPTION 'FAIL: yuzde 5'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('match_fee', '{"value_kurus":10000000}')) <> 20000 THEN RAISE EXCEPTION 'FAIL: ust sinir'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('match_fee', '{"value_kurus":null}')) <> 1000 THEN RAISE EXCEPTION 'FAIL: deger yoksa alt sinir'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('promo_result', '{"type_key":"dis_klinigi"}')) <> 15000 THEN RAISE EXCEPTION 'FAIL: ture gore'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('promo_result', '{"type_key":"oto_yikama"}')) <> 5000 THEN RAISE EXCEPTION 'FAIL: varsayilan'; END IF;
  RAISE NOTICE 'ok: fiyat kurallari (sabit, yuzde alt/ust sinirli, ture gore)';
END $$;
DO $$ BEGIN PERFORM core.credit_quote('sponsored_slot_day'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K03' THEN RAISE NOTICE 'ok: acilmamis kalem fiyatlanmaz'; END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 2. Yukleme: yalniz dogrulanmis hesap, yalniz paket, ust sinir; bildirim tekrarinda tek parti
-- ---------------------------------------------------------------------------------------------------------
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053b1',true) \g /dev/null
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053B',10000,'{"kind":"person","name":"Ali Veli"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K05' THEN RAISE NOTICE 'ok: dogrulanmamis yukleyemez'; END $$;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053d1',true) \g /dev/null
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053G',10000,'{"kind":"person","name":"Ali Veli"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K05' THEN RAISE NOTICE 'ok: misafir yukleyemez'; END $$;

SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053Y',12345,'{"kind":"person","name":"Ali Veli"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: paket disi tutar olmaz'; END $$;
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053Z',1000000,'{"kind":"person","name":"Ali Veli"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K06' THEN RAISE NOTICE 'ok: tek yukleme ust siniri'; END $$;
DO $$ BEGIN PERFORM core.payment_start('fake','TESTOID053V',10000,'{"kind":"company","name":"Ali Ltd","tax_id":"123"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kurumsal faturada VKN ve vergi dairesi'; END $$;
SELECT core.payment_start('fake','TESTOID0531',25000,'{"kind":"person","name":"Ali Veli","email":"a@example.com"}') \g /dev/null
SELECT core.payment_start('fake','TESTOID0532',10000,'{"kind":"company","name":"Ali Ltd","tax_id":"1234567890","tax_office":"Kadikoy"}') \g /dev/null
DO $$ BEGIN INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus) VALUES
  ('00000000-0000-0000-0000-0000000053a1', uuidv7(), uuidv7(), 'adjust', 100); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama deftere yazamaz'; END $$;
DO $$ BEGIN PERFORM core.payment_settle('TESTOID0531', true, 25000, 'x'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama odemeyi sonuclandiramaz'; END $$;

SET ROLE n3_worker;
DO $$ BEGIN
  IF core.payment_settle('TESTOID0531', true, 25000, 'psp-1') <> 'succeeded' THEN RAISE EXCEPTION 'FAIL: basari'; END IF;
  IF core.payment_settle('TESTOID0531', true, 25000, 'psp-1') <> 'duplicate:succeeded' THEN RAISE EXCEPTION 'FAIL: tekrar'; END IF;
  IF core.payment_settle('TESTOID0532', true, 10000, 'psp-2') <> 'succeeded' THEN RAISE EXCEPTION 'FAIL: ikinci parti'; END IF;
  IF core.payment_settle('YOKBOYLEOID', true, 10000, 'psp-3') <> 'not_found' THEN RAISE EXCEPTION 'FAIL: bilinmeyen'; END IF;
  RAISE NOTICE 'ok: ayni bildirim iki kez kredi uretmez';
END $$;
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.credit_ledger WHERE owner_id = '00000000-0000-0000-0000-0000000053a1' AND entry_kind = 'topup') <> 2 THEN RAISE EXCEPTION 'FAIL: iki parti'; END IF;
  IF (SELECT net_kurus || '/' || vat_kurus FROM core.payments WHERE merchant_oid = 'TESTOID0531') <> '20833/4167' THEN RAISE EXCEPTION 'FAIL: KDV ayrimi'; END IF;
  IF (SELECT count(*) FROM core.jobs WHERE job_type = 'invoice_issue' AND owner_id = '00000000-0000-0000-0000-0000000053a1') <> 2 THEN RAISE EXCEPTION 'FAIL: fatura isi'; END IF;
  RAISE NOTICE 'ok: parti, KDV ayrimi (250 TL = 208,33 + 41,67) ve fatura isi';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 3. Harcama: tutar kuraldan; gorulen tutar guncel olmali; tekrar anahtari; partilere dagilim
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
DO $$ BEGIN PERFORM core.credit_charge('listing_fee', 1999, 'listing', '00000000-0000-0000-0000-00000000053f', 'k1'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K04' THEN RAISE NOTICE 'ok: gorulen tutar guncel degilse harcanmaz'; END $$;
SELECT set_config('t.s1', core.credit_charge('listing_fee', 2000, 'listing', '00000000-0000-0000-0000-00000000053f', 'k1')::text, true) \g /dev/null
DO $$ BEGIN
  IF core.credit_charge('listing_fee', 2000, 'listing', '00000000-0000-0000-0000-00000000053f', 'k1')::text <> current_setting('t.s1') THEN RAISE EXCEPTION 'FAIL: tekrar anahtari'; END IF;
  IF (core.credit_balance() ->> 'available_kurus')::int <> 33000 THEN RAISE EXCEPTION 'FAIL: bakiye 330 TL, %', core.credit_balance(); END IF;
  RAISE NOTICE 'ok: ayni anahtar ikinci kez harcamaz (bakiye 330 TL)';
END $$;
-- eslesme ucreti blokaji: deger 4000 TL x %5 = 200 TL (ust sinir); sonra 3000 TL degerli ikinci blokaj 150 TL > kalan 130 TL
SELECT set_config('t.h1', core.credit_charge('match_fee', 20000, 'intent', '00000000-0000-0000-0000-0000000053a2', 'h1', 'hold', NULL, '{"value_kurus":400000}')::text, true) \g /dev/null
DO $$ BEGIN PERFORM core.credit_charge('match_fee', 15000, 'intent', '00000000-0000-0000-0000-0000000053a3', 'h2', 'hold', NULL, '{"value_kurus":300000}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K01' THEN RAISE NOTICE 'ok: yetersiz kredi ayirt edilir'; END $$;
-- 2000 TL x %5 = 100 TL: birinci partide 30 TL kaldi, 70 TL ikinci partiden (iki satir)
SELECT set_config('t.h2', core.credit_charge('match_fee', 10000, 'intent', '00000000-0000-0000-0000-0000000053a3', 'h2', 'hold', NULL, '{"value_kurus":200000}')::text, true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.credit_ledger WHERE op_id = current_setting('t.h2')::uuid) <> 2 THEN RAISE EXCEPTION 'FAIL: iki partiye dagilim'; END IF;
  IF (core.credit_balance() ->> 'available_kurus')::int <> 3000 OR (core.credit_balance() ->> 'held_kurus')::int <> 30000 THEN
    RAISE EXCEPTION 'FAIL: kullanilabilir 30 TL, blokajda 300 TL: %', core.credit_balance(); END IF;
  RAISE NOTICE 'ok: harcama partilere sirayla dagilir';
END $$;
DO $$ BEGIN PERFORM core.credit_settle(current_setting('t.h1')::uuid, true, 'x'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama blokaji harcayamaz'; END $$;
DO $$ BEGIN PERFORM core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result',uuidv7(),NULL); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama blokaj koyamaz'; END $$;
RESET ROLE;

-- blokaj kapatma (cekirdek fonksiyon gibi, n3_admin)
SET ROLE n3_admin;
DO $$ BEGIN
  IF core.credit_settle(current_setting('t.h1')::uuid, true, 'eslesme dogrulandi') <> 'spent' THEN RAISE EXCEPTION 'FAIL: harcandi'; END IF;
  IF core.credit_settle(current_setting('t.h1')::uuid, false, 'gec') <> 'already_spent' THEN RAISE EXCEPTION 'FAIL: harcanmis cozulmez'; END IF;
  IF core.credit_settle(current_setting('t.h2')::uuid, false, 'dogrulanmadi') <> 'released' THEN RAISE EXCEPTION 'FAIL: cozuldu'; END IF;
  IF core.credit_settle(current_setting('t.h2')::uuid, true, 'gec') <> 'already_released' THEN RAISE EXCEPTION 'FAIL: cozulmus harcanmaz'; END IF;
  RAISE NOTICE 'ok: blokaj bir kez kapanir';
END $$;
RESET ROLE;

-- haklı itiraz: harcama krediye iade (finans yoneticisi)
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053f1',true) \g /dev/null
SELECT core.admin_credit_refund(current_setting('t.h1')::uuid, 'itiraz hakli') \g /dev/null
DO $$ BEGIN
  IF core.admin_credit_refund(current_setting('t.h1')::uuid, 'ikinci kez') IS NULL THEN RAISE EXCEPTION 'FAIL'; END IF;
  IF (SELECT count(DISTINCT op_id) FROM core.credit_ledger WHERE entry_kind = 'refund') IS NOT NULL THEN NULL; END IF;
END $$;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
DO $$ BEGIN
  IF (core.credit_balance() ->> 'available_kurus')::int <> 33000 THEN RAISE EXCEPTION 'FAIL: iade sonrasi 330 TL: %', core.credit_balance(); END IF;
  IF (SELECT count(*) FROM core.credit_ledger WHERE entry_kind = 'refund') <> 1 THEN RAISE EXCEPTION 'FAIL: tek iade'; END IF;
  RAISE NOTICE 'ok: harcama bir kez krediye iade edilir';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 4. Tanitim yetkisi ve ic blokaj (sonuc basina tanitim, 17.8)
-- ---------------------------------------------------------------------------------------------------------
DO $$ BEGIN PERFORM core.credit_mandate_set('promo_result', 0, 10000); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K04' THEN RAISE NOTICE 'ok: eski kural surumu onaylanamaz'; END $$;
DO $$ BEGIN PERFORM core.credit_mandate_set('listing_fee', 1, 10000); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE '22023' THEN RAISE NOTICE 'ok: kalici yetki yalniz izinli kalemde'; END $$;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.credit_prices()) <> 3 OR NOT (SELECT mandate FROM core.credit_prices() WHERE price_key = 'promo_result')
     OR (SELECT mandate FROM core.credit_prices() WHERE price_key = 'listing_fee') THEN
    RAISE EXCEPTION 'FAIL: aktif fiyat listesi'; END IF;
  RAISE NOTICE 'ok: aktif fiyatlar ve yetki isareti listelenir';
END $$;
SELECT core.credit_mandate_set('promo_result', 1, 10000) \g /dev/null
DO $$ BEGIN INSERT INTO core.nodes (owner_id, kind, name, attributes) VALUES
  ('00000000-0000-0000-0000-0000000053a1','credit_mandate','promo_result','{"monthly_budget_kurus":99999999}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yetki dugumu elle yazilamaz'; END $$;
DO $$ BEGIN UPDATE core.nodes SET attributes = attributes || '{"monthly_budget_kurus":99999999}' WHERE kind = 'credit_mandate'; RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yetki dugumu elle degistirilemez'; END $$;
RESET ROLE;

-- musterinin oturumunda (C), isletmenin (A) kredisinden; cekirdek fonksiyon gibi n3_admin
SET ROLE n3_admin;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053c1',true) \g /dev/null
SELECT set_config('t.p1', core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result','00000000-0000-0000-0000-0000000053e5',
  'reklamdan geldi', '{"type_key":"berber","source":"booking","value_kurus":40000}')::text, true) \g /dev/null
DO $$ BEGIN
  IF core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result','00000000-0000-0000-0000-0000000053e5', NULL,
       '{"type_key":"dis_klinigi"}')::text <> current_setting('t.p1') THEN RAISE EXCEPTION 'FAIL: ayni sonuc ayni blokaj'; END IF;
  IF (SELECT -sum(amount_kurus) FROM core.credit_ledger WHERE op_id = current_setting('t.p1')::uuid) <> 3000 THEN RAISE EXCEPTION 'FAIL: berber 30 TL'; END IF;
  RAISE NOTICE 'ok: ic blokaj tekil, tutar icerikten';
END $$;
DO $$ BEGIN PERFORM core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result',uuidv7(), NULL, '{"type_key":"dis_klinigi"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K02' THEN RAISE NOTICE 'ok: aylik butce asilmaz'; END $$;
DO $$ BEGIN PERFORM core.credit_hold('00000000-0000-0000-0000-0000000053c1','promo_result','result',uuidv7(), NULL, '{"type_key":"berber"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K02' THEN RAISE NOTICE 'ok: yetkisiz hesaptan blokaj olmaz'; END $$;
-- suresi gecen blokaj harcanmaz
SELECT set_config('t.p2', core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result','00000000-0000-0000-0000-0000000053e6',
  NULL, '{"type_key":"oto_yikama"}', now() + interval '1 hour')::text, true) \g /dev/null
-- islem icinde now() ilerlemez: blokajin suresini gecmise cek (yalniz test: n3_admin)
UPDATE core.credit_ledger SET hold_expires_at = now() - interval '1 second' WHERE op_id = current_setting('t.p2')::uuid;
DO $$ BEGIN
  IF core.credit_settle(current_setting('t.p2')::uuid, true, 'geldi') <> 'expired_released' THEN RAISE EXCEPTION 'FAIL: suresi gecen harcanmaz'; END IF;
  IF core.credit_settle(current_setting('t.p1')::uuid, true, 'geldi') <> 'spent' THEN RAISE EXCEPTION 'FAIL: tanitim harcandi'; END IF;
  RAISE NOTICE 'ok: suresi gecen blokaj cozulur, harcanmaz';
END $$;
RESET ROLE;

-- kural degisince eski yetki gecmez
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053f1',true) \g /dev/null
SELECT core.admin_price_propose('promo_result','{"kind":"fixed","amount_kurus":4000}','sade kural') \g /dev/null
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053f2',true) \g /dev/null
SELECT core.admin_price_decide('promo_result', true, 'onay') \g /dev/null
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
DO $$ BEGIN
  IF NOT (SELECT price_changed FROM core.credit_mandates() WHERE price_key = 'promo_result') THEN RAISE EXCEPTION 'FAIL: degisti isareti'; END IF;
  IF (SELECT used_this_month_kurus FROM core.credit_mandates() WHERE price_key = 'promo_result') <> 3000 THEN RAISE EXCEPTION 'FAIL: ay kullanimi'; END IF;
END $$;
RESET ROLE;
SET ROLE n3_admin;
DO $$ BEGIN PERFORM core.credit_hold('00000000-0000-0000-0000-0000000053a1','promo_result','result',uuidv7(), NULL, '{"type_key":"berber"}'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K02' THEN RAISE NOTICE 'ok: kural degisince yeniden onay gerekir'; END $$;
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------------
-- 5. Karta iade: yalniz partinin kullanilmamis kismi; basarisiz iade kredi geri yazar
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
SELECT set_config('t.lot2', (SELECT lot_id::text FROM core.payments WHERE merchant_oid = 'TESTOID0532'), true) \g /dev/null
SELECT set_config('t.r1', core.card_refund_request(current_setting('t.lot2')::uuid)::text, true) \g /dev/null
DO $$ BEGIN
  IF (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE lot_id = current_setting('t.lot2')::uuid) <> 0 THEN RAISE EXCEPTION 'FAIL: parti bosaldi'; END IF;
  IF (SELECT refunded_kurus FROM core.payments WHERE merchant_oid = 'TESTOID0532') <> 10000 THEN RAISE EXCEPTION 'FAIL: iade tutari %', (SELECT refunded_kurus FROM core.payments WHERE merchant_oid = 'TESTOID0532'); END IF;
END $$;
DO $$ BEGIN PERFORM core.card_refund_request(current_setting('t.lot2')::uuid); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3K01' THEN RAISE NOTICE 'ok: bos parti iade edilmez'; END $$;
SET ROLE n3_worker;
DO $$ BEGIN
  IF core.card_refund_settle(current_setting('t.r1')::uuid, false, NULL) <> 'restored' THEN RAISE EXCEPTION 'FAIL: geri yazildi'; END IF;
  IF core.card_refund_settle(current_setting('t.r1')::uuid, false, NULL) <> 'duplicate' THEN RAISE EXCEPTION 'FAIL: tekrar'; END IF;
END $$;
SET ROLE n3_app;
DO $$ BEGIN
  IF (SELECT sum(amount_kurus) FROM core.credit_ledger WHERE lot_id = current_setting('t.lot2')::uuid) <> 10000 THEN RAISE EXCEPTION 'FAIL: kredi geri geldi'; END IF;
  IF (SELECT refunded_kurus FROM core.payments WHERE merchant_oid = 'TESTOID0532') <> 0 THEN RAISE EXCEPTION 'FAIL: iade tutari geri'; END IF;
  RAISE NOTICE 'ok: basarisiz karta iade krediyi ayni partiye geri yazar';
END $$;
SELECT set_config('t.r2', core.card_refund_request(current_setting('t.lot2')::uuid)::text, true) \g /dev/null
SET ROLE n3_worker;
DO $$ BEGIN
  IF core.card_refund_settle(current_setting('t.r2')::uuid, true, 'iade-1') <> 'done' THEN RAISE EXCEPTION 'FAIL: iade'; END IF;
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 6. Yukle ve ode; tutar uyusmazligi; RLS; sure dolumu; mutabakat
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_app;
SELECT core.payment_start('fake','TESTOID0533',2000,'{"kind":"person","name":"Ali Veli"}',
  '{"price_key":"listing_fee","expected_kurus":2000,"ref_kind":"listing","ref_id":"00000000-0000-0000-0000-0000000053a9","key":"k9"}') \g /dev/null
SELECT core.payment_start('fake','TESTOID0534',10000,'{"kind":"person","name":"Ali Veli"}') \g /dev/null
SET ROLE n3_worker;
DO $$ BEGIN
  IF core.payment_settle('TESTOID0533', true, 2000, 'psp-4') <> 'succeeded' THEN RAISE EXCEPTION 'FAIL: yukle ve ode'; END IF;
  IF core.payment_settle('TESTOID0534', true, 9999, 'psp-5') <> 'review' THEN RAISE EXCEPTION 'FAIL: tutar uyusmazligi'; END IF;
END $$;
SET ROLE n3_app;
DO $$ BEGIN
  IF (SELECT spend_result FROM core.payments WHERE merchant_oid = 'TESTOID0533') <> 'spent' THEN RAISE EXCEPTION 'FAIL: harcandi'; END IF;
  IF (SELECT count(*) FROM core.credit_ledger WHERE payment_id = (SELECT id FROM core.payments WHERE merchant_oid = 'TESTOID0534')) <> 0 THEN RAISE EXCEPTION 'FAIL: uyusmazlikta kredi yok'; END IF;
  RAISE NOTICE 'ok: yukle ve ode tek islemde; tutar tutmazsa kredi yazilmaz';
END $$;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053c1',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.credit_ledger) <> 0 OR (SELECT count(*) FROM core.payments) <> 0 THEN RAISE EXCEPTION 'FAIL: yabanci gorur'; END IF;
  IF (core.credit_balance() ->> 'available_kurus')::int <> 0 THEN RAISE EXCEPTION 'FAIL: yabanci bakiye'; END IF;
  RAISE NOTICE 'ok: baskasinin defteri ve odemeleri gorunmez';
END $$;
DO $$ BEGIN PERFORM core.card_refund_request(current_setting('t.lot2')::uuid); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baskasinin partisi iade edilemez'; END $$;
RESET ROLE;
-- sure dolumu: birinci partinin gecerliligi gecmis olsun (yalniz test: n3_admin)
SET ROLE n3_admin;
UPDATE core.credit_ledger SET lot_expires_at = now() - interval '1 minute'
 WHERE payment_id = (SELECT id FROM core.payments WHERE merchant_oid = 'TESTOID0531') AND entry_kind = 'topup';
RESET ROLE;
SET ROLE n3_worker;
DO $$ BEGIN
  IF core.credit_expire_due() <> 1 THEN RAISE EXCEPTION 'FAIL: bir parti doldu'; END IF;
  IF core.credit_expire_due() <> 0 THEN RAISE EXCEPTION 'FAIL: ikinci kez yazilmaz'; END IF;
  IF (SELECT string_agg(check_name, ',' ORDER BY check_name) FROM core.credit_audit()) <> 'payment_review' THEN
    RAISE EXCEPTION 'FAIL: mutabakat: %', (SELECT string_agg(check_name || ':' || coalesce(detail, ''), ',') FROM core.credit_audit()); END IF;
  RAISE NOTICE 'ok: sure dolumu ve mutabakat (yalniz inceleme bekleyen odeme)';
END $$;
RESET ROLE;
-- defter degistirilemez (uygulama ve isci)
SET ROLE n3_worker;
DO $$ BEGIN UPDATE core.credit_ledger SET amount_kurus = 1; RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: defter degistirilemez'; END $$;
RESET ROLE;
SET ROLE n3_app;
SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000053a1',true) \g /dev/null
\echo 'Hesap dokumu (A):'
SELECT entry_kind, amount_kurus, price_key, ref_kind FROM core.credit_statement() ORDER BY created_at, entry_kind;
RESET ROLE;
\echo '053 kredi testi: tum denetimler gecti'
ROLLBACK;
