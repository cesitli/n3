-- 024 is emri testi: bos (deneme) veritabaninda, 016, 022, 023 ve 024 kurulduktan sonra:
--   psql -f db/tests/024_work_orders_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000fb';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000b','00000000-0000-0000-0000-00000000000b','person','Usta Ali','private','active','user'),
 ('00000000-0000-0000-0000-00000000000e','00000000-0000-0000-0000-00000000000e','person','Muhasebeci','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Yabanci','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000fb','00000000-0000-0000-0000-00000000000a','listing','Usta Servis','public','active','user',
  '{"capabilities":["quote"],"booking":{"resources":[{"key":"ali","name":"Ali"},{"key":"veli","name":"Veli"}]}}');
INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, resource_key, status, invite_expires, accepted_at) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fb','00000000-0000-0000-0000-00000000000b','Ali','staff','{workorder.read,workorder.write}','ali','active', now(), now()),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fb','00000000-0000-0000-0000-00000000000e','Müşavir','accountant','{workorder.read,cashbook.read}',NULL,'active', now(), now());
RESET ROLE;

SET ROLE n3_app;
-- sahip -------------------------------------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT id AS w1, no FROM core.wo_create('00000000-0000-0000-0000-0000000000fb','Kombi bakımı','Ayşe Y.','+905551112233','ali',
  '[{"name":"İşçilik","qty":1,"unit_kurus":150000},{"name":"Conta","qty":2,"unit_kurus":12550}]', current_date + 2, 'arka kapı') \gset
SELECT set_config('t.w1', :'w1', false) \g /dev/null
SELECT id AS w2 FROM core.wo_create('00000000-0000-0000-0000-0000000000fb','Petek temizliği',NULL,NULL,'veli','[]',NULL,NULL) \gset
SELECT set_config('t.w2', :'w2', false) \g /dev/null
DO $$ BEGIN
  IF (SELECT total_kurus FROM core.work_orders WHERE id = current_setting('t.w1')::uuid) <> 175100 THEN RAISE EXCEPTION 'FAIL: toplam 1751 TL'; END IF;
  IF (SELECT array_agg(no ORDER BY no) FROM core.work_orders WHERE listing_id = '00000000-0000-0000-0000-0000000000fb') <> '{1,2}' THEN RAISE EXCEPTION 'FAIL: sira no'; END IF;
END $$;
DO $$ BEGIN PERFORM core.wo_create('00000000-0000-0000-0000-0000000000fb','x',NULL,NULL,'yok','[]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: ekipte olmayan kisi'; END $$;
DO $$ BEGIN PERFORM core.wo_create('00000000-0000-0000-0000-0000000000fb','x',NULL,NULL,NULL,'[{"name":"a","qty":-1,"unit_kurus":5}]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: eksi adet'; END $$;
DO $$ BEGIN PERFORM core.wo_create('00000000-0000-0000-0000-0000000000fb','x',NULL,NULL,NULL,'[{"name":"a","qty":1,"unit_kurus":1.5}]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kurus tam sayi'; END $$;
DO $$ BEGIN PERFORM core.wo_create('00000000-0000-0000-0000-0000000000fb','x',NULL,'0555',NULL,'[]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN check_violation THEN RAISE NOTICE 'ok: numara bicimi'; END $$;
-- durum akisi
SELECT core.wo_set_status(:'w1', 'in_progress');
DO $$ BEGIN PERFORM core.wo_set_status(current_setting('t.w1')::uuid, 'delivered'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: bitmeden teslim olmaz'; END $$;
-- musteri baglantisi ve onay
SELECT core.wo_link(:'w1', sha256('wo-tok-1'));
COMMIT;

-- musteri (oturumsuz): gorur, gordugu tutari onaylar -----------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','',true) \g /dev/null
SELECT business, no, title, status, total_kurus FROM core.wo_peek(sha256('wo-tok-1'));
DO $$ BEGIN
  IF (SELECT count(*) FROM core.wo_peek(sha256('yanlis'))) <> 0 THEN RAISE EXCEPTION 'FAIL: yanlis bagl.'; END IF;
  IF (SELECT count(*) FROM core.work_orders) <> 0 THEN RAISE EXCEPTION 'FAIL: tablo oturumsuz gorunmez'; END IF;
END $$;
DO $$ BEGIN PERFORM core.wo_approve(sha256('wo-tok-1'), 1); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN serialization_failure THEN RAISE NOTICE 'ok: gormedigi tutari onaylayamaz'; END $$;
SELECT core.wo_approve(sha256('wo-tok-1'), 175100) IS NOT NULL AS onaylandi;
COMMIT;

-- sahip: tutar degisince onay duser; teslim deftere aday olur --------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.wo_update(:'w1', 'Kombi bakımı','Ayşe Y.','+905551112233','ali','[{"name":"İşçilik","qty":1,"unit_kurus":150000},{"name":"Conta","qty":3,"unit_kurus":12550}]', current_date + 2, NULL) AS yeni_toplam;
DO $$ BEGIN
  IF (SELECT approved_at FROM core.work_orders WHERE id = current_setting('t.w1')::uuid) IS NOT NULL THEN RAISE EXCEPTION 'FAIL: onay dusmeli'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.wo_history(current_setting('t.w1')::uuid) WHERE kind = 'approval_dropped') THEN RAISE EXCEPTION 'FAIL: onay dustu olayi'; END IF;
END $$;
SELECT core.wo_set_status(:'w1', 'done'), core.wo_set_status(:'w1', 'delivered');
DO $$ BEGIN PERFORM core.wo_set_status(current_setting('t.w1')::uuid, 'in_progress'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: teslim edilen kapanir'; END $$;
DO $$ BEGIN PERFORM core.wo_update(current_setting('t.w1')::uuid, 'x',NULL,NULL,NULL,'[]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: kapanan degismez'; END $$;
SELECT source, amount_kurus, category, note FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fb');
DO $$ BEGIN
  IF (SELECT amount_kurus FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fb') WHERE source = 'work_order') <> 187650 THEN RAISE EXCEPTION 'FAIL: teslim deftere aday (1876,50 TL)'; END IF;
END $$;
-- tutarsiz is teslim edilse de aday olmaz; iptal adayi dusurur
SELECT core.wo_set_status(:'w2', 'done'), core.wo_set_status(:'w2', 'delivered');
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fb')) <> 1 THEN RAISE EXCEPTION 'FAIL: tutarsiz is aday olmaz'; END IF;
END $$;
COMMIT;

-- kisiye bagli usta: yalniz kendi isi; kendine acar -------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
SELECT no AS ali_acti FROM core.wo_create('00000000-0000-0000-0000-0000000000fb','Musluk', NULL, NULL, 'veli', '[]', NULL, NULL);
DO $$ BEGIN
  IF (SELECT resource_key FROM core.wo_list('00000000-0000-0000-0000-0000000000fb', true) LIMIT 1) <> 'ali' THEN RAISE EXCEPTION 'FAIL: usta kendine acar'; END IF;
  IF EXISTS (SELECT 1 FROM core.wo_list('00000000-0000-0000-0000-0000000000fb', false) WHERE resource_key <> 'ali') THEN RAISE EXCEPTION 'FAIL: baskasinin isi gorunmez'; END IF;
END $$;
DO $$ BEGIN PERFORM core.wo_get(current_setting('t.w2')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: usta baskasinin isini acamaz'; END $$;
COMMIT;

-- muhasebeci (workorder.read): gorur, degistiremez ----------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000e',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.wo_list('00000000-0000-0000-0000-0000000000fb', false)) <> 2 THEN RAISE EXCEPTION 'FAIL: muhasebeci kapananlari gorur'; END IF;
END $$;
DO $$ BEGIN PERFORM core.wo_create('00000000-0000-0000-0000-0000000000fb','x',NULL,NULL,NULL,'[]',NULL,NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: muhasebeci acamaz'; END $$;
DO $$ BEGIN PERFORM core.wo_set_status(current_setting('t.w2')::uuid, 'cancelled'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: muhasebeci durum degistiremez'; END $$;
COMMIT;

-- yabanci ----------------------------------------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
DO $$ BEGIN PERFORM core.wo_list('00000000-0000-0000-0000-0000000000fb', true); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci goremez'; END $$;
DO $$ BEGIN PERFORM core.wo_get(current_setting('t.w1')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci acamaz'; END $$;
DO $$ BEGIN UPDATE core.work_order_events SET kind = 'link'; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: gecmis degistirilemez'; END $$;
DO $$ BEGIN UPDATE core.work_orders SET total_kurus = 0; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: dogrudan yazilamaz'; END $$;
COMMIT;
RESET ROLE;
SELECT kind, count(*) FROM core.work_order_events e JOIN core.work_orders w ON w.id = e.order_id
 WHERE w.listing_id = '00000000-0000-0000-0000-0000000000fb' GROUP BY 1 ORDER BY 1;
