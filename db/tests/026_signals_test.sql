-- 026 on suzgec sinyalleri testi: deneme veritabaninda, 017 ve 026 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/026_signals_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Tekrar calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000026a1','00000000-0000-0000-0000-0000000026a1','person','Katalog Yoneticisi','private','active','user'),
 ('00000000-0000-0000-0000-0000000026c1','00000000-0000-0000-0000-0000000026c1','person','Kullanici','private','active','user')
ON CONFLICT DO NOTHING;
-- deneme sinyali her calistirmada onerilen durumdan baslar
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'signal', 'test_sinyal', 'private', 'proposed', 'seed',
        '{"label":"Deneme","dimension":"urgency","value":"high","weight":0.7,"words":["deneme acil*"]}')
ON CONFLICT DO NOTHING;
UPDATE core.nodes SET status = 'proposed', visibility = 'private' WHERE owner_id IS NULL AND kind = 'signal' AND name = 'test_sinyal';
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000026a1', '{catalog}');

-- bicim kurali
DO $$ BEGIN PERFORM core.signal_check('x', '{"label":"a","dimension":"urgency","value":"high","weight":0.5,"words":["acil"]}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kisa anahtar reddedilir'; END $$;
DO $$ BEGIN PERFORM core.signal_check('abc', '{"label":"a","dimension":"renk","value":"high","weight":0.5,"words":["acil"]}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen boyut reddedilir'; END $$;
DO $$ BEGIN PERFORM core.signal_check('abc', '{"label":"a","dimension":"time","value":"today","weight":2,"words":["bugün"]}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: agirlik 0..1'; END $$;
DO $$ BEGIN PERFORM core.signal_check('abc', '{"label":"a","dimension":"time","value":"today","weight":0.5,"words":["(a+)+$"]}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kelimede duzenli ifade karakteri olmaz'; END $$;
DO $$ BEGIN PERFORM core.signal_check('abc', '{"label":"a","dimension":"location","value":"home","weight":0.5,"words":["kapıma gel*"]}');
  RAISE NOTICE 'ok: gecerli sinyal (Turkce harf ve *)'; END $$;

SET ROLE n3_app;
-- uygulama onerilen sinyali gormez
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000026c1',true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal' AND name = 'test_sinyal') THEN RAISE EXCEPTION 'FAIL'; END IF;
  RAISE NOTICE 'ok: onerilen sinyal uygulamaya gorunmez';
  PERFORM * FROM core.admin_signals(); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yonetici olmayan sinyal listesini goremez'; END $$;
DO $$ BEGIN PERFORM core.admin_signal_decide('test_sinyal', 'activate', NULL); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yonetici olmayan onaylayamaz'; END $$;
COMMIT;

-- katalog yoneticisi onaylar
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000026a1',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT status FROM core.admin_signals() WHERE key = 'test_sinyal') <> 'proposed' THEN RAISE EXCEPTION 'FAIL liste'; END IF;
  PERFORM core.admin_signal_decide('test_sinyal', 'activate', 'deneme');
  RAISE NOTICE 'ok: yonetici onaylar';
END $$;
DO $$ BEGIN PERFORM core.admin_signal_decide('yok_boyle', 'activate', NULL); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: olmayan sinyal'; END $$;
DO $$ BEGIN PERFORM core.admin_signal_decide('test_sinyal', 'sil', NULL); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: bilinmeyen eylem'; END $$;
COMMIT;

BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000026c1',true) \g /dev/null
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal' AND name = 'test_sinyal' AND status = 'active')
  THEN RAISE EXCEPTION 'FAIL'; END IF;
  RAISE NOTICE 'ok: onaylanan sinyal uygulamaya gorunur';
END $$;
COMMIT;

-- arsiv: yeniden gizlenir
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000026a1',true) \g /dev/null
SELECT core.admin_signal_decide('test_sinyal', 'archive', NULL) \g /dev/null
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000026c1',true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal' AND name = 'test_sinyal') THEN RAISE EXCEPTION 'FAIL'; END IF;
  RAISE NOTICE 'ok: arsivlenen sinyal gizlenir';
END $$;
COMMIT;
RESET ROLE;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.admin_log WHERE action IN ('signal.activate', 'signal.archive')
        AND admin_id = '00000000-0000-0000-0000-0000000026a1') < 2 THEN RAISE EXCEPTION 'FAIL iz'; END IF;
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal' AND source = 'seed' AND name <> 'test_sinyal') < 18
  THEN RAISE EXCEPTION 'FAIL tohum'; END IF;
  RAISE NOTICE 'ok: kararlar denetim izinde; tohum yuklu';
END $$;
