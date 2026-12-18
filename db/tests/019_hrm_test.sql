-- 019 IK testi: bos (deneme) veritabaninda, 016 ve 019 kurulduktan sonra: psql -f db/tests/019_hrm_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
-- yeniden calistirilabilir: onceki denemenin kayitlari
DELETE FROM core.staff_leaves WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.members WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.bookings WHERE listing_id = '00000000-0000-0000-0000-0000000000f9';
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000b','00000000-0000-0000-0000-00000000000b','person','Ayse','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Mudur','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000a','listing','Salon','public','active','user',
  '{"booking":{"days":[1,2,3,4,5,6,7],"open":"09:00","close":"18:00","step":30,"min_notice":0,"horizon_days":30,
    "resources":[{"key":"ayse","name":"Ayşe"},{"key":"ece","name":"Ece","off":["2000-01-01"]}]}}')
ON CONFLICT DO NOTHING;
INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, resource, kind) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f9','00000000-0000-0000-0000-00000000000c','[{"name":"Kesim","minutes":30}]',
  date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul' + interval '3 day 10 hour',
  date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul' + interval '3 day 10 hour 30 min',
  now()+interval '1 hour','{"name":"M","phone":"5"}','{"key":"ayse","name":"Ayşe"}','slot');
RESET ROLE;

-- kural: kapali gun saati kapatir; kisinin gunleri sayfanin gunleriyle birlesir
SELECT core.booking_slot_ok('{"days":[1,2,3,4,5,6,7],"open":"09:00","close":"18:00","min_notice":0,"horizon_days":30,"off":["2099-01-01"]}'::jsonb,
                            date_trunc('day', now()) + interval '2 day 10 hour', 30) AS acik_gun;
SELECT NOT core.booking_slot_ok(jsonb_build_object('days','[1,2,3,4,5,6,7]'::jsonb,'open','09:00','close','18:00','min_notice',0,'horizon_days',30,
                                 'off', jsonb_build_array(to_char((now() AT TIME ZONE 'Europe/Istanbul')::date + 2, 'YYYY-MM-DD'))),
                                (((now() AT TIME ZONE 'Europe/Istanbul')::date + 2) + time '10:00') AT TIME ZONE 'Europe/Istanbul', 30) AS kapali_gun;
SELECT core.booking_res_cfg('{"off":["a"]}'::jsonb, '{"off":["b"]}'::jsonb) -> 'off' AS birlesik;

SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.member_invite('00000000-0000-0000-0000-0000000000f9','Ayşe','staff','{booking.read}','ayse', sha256('hrm1'), NULL) AS m_ayse \gset
SELECT core.member_invite('00000000-0000-0000-0000-0000000000f9','Müdür','manager','{booking.read,hrm.read,hrm.write}',NULL, sha256('hrm2'), NULL) AS m_mgr \gset
SELECT set_config('t.ayse', :'m_ayse', false), set_config('t.mgr', :'m_mgr', false) \g /dev/null
-- sahip: Ece'ye 2 gun izin (onayli) ve isletme 10 gun sonra kapali
SELECT (core.leave_add('00000000-0000-0000-0000-0000000000f9','ece', (now() AT TIME ZONE 'Europe/Istanbul')::date + 1, (now() AT TIME ZONE 'Europe/Istanbul')::date + 2, 'annual')).conflicts AS ece_cakisma;
SELECT (core.leave_add('00000000-0000-0000-0000-0000000000f9',NULL, (now() AT TIME ZONE 'Europe/Istanbul')::date + 10, (now() AT TIME ZONE 'Europe/Istanbul')::date + 10, 'annual')).id IS NOT NULL AS kapali_eklendi;
DO $$ BEGIN PERFORM core.leave_add('00000000-0000-0000-0000-0000000000f9','ece', (now() AT TIME ZONE 'Europe/Istanbul')::date + 2, (now() AT TIME ZONE 'Europe/Istanbul')::date + 3, 'other'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN exclusion_violation THEN RAISE NOTICE 'ok: cakisan izin olmaz'; END $$;
DO $$ BEGIN PERFORM core.leave_add('00000000-0000-0000-0000-0000000000f9','yok', (now() AT TIME ZONE 'Europe/Istanbul')::date + 2, (now() AT TIME ZONE 'Europe/Istanbul')::date + 3, 'other'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: ekipte olmayan kisi'; END $$;
DO $$ BEGIN PERFORM core.leave_add('00000000-0000-0000-0000-0000000000f9','ayse', (now() AT TIME ZONE 'Europe/Istanbul')::date - 1, (now() AT TIME ZONE 'Europe/Istanbul')::date, 'other'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gecmis tarih olmaz'; END $$;
COMMIT;
-- ayar: Ece'nin eski off'u silindi, yeni 2 gun yazildi; sayfada 1 kapali gun
RESET ROLE;
SELECT jsonb_array_length(attributes #> '{booking,resources,1,off}') AS ece_off, jsonb_array_length(attributes #> '{booking,off}') AS sayfa_off,
       attributes #> '{booking,resources,0}' ? 'off' AS ayse_off_var FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
SET ROLE n3_app;

-- Ayse ve mudur katilir
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
SELECT core.member_accept(sha256('hrm1')) IS NOT NULL AS ayse_katildi;
SELECT count(*) AS rls_izin FROM core.staff_leaves;   -- 0: tablodan okuyamaz
SELECT core.member_leave_request(:'m_ayse'::uuid, (now() AT TIME ZONE 'Europe/Istanbul')::date + 3, (now() AT TIME ZONE 'Europe/Istanbul')::date + 4, 'annual') AS istek \gset
SELECT set_config('t.req', :'istek', false) \g /dev/null
DO $$ BEGIN PERFORM core.member_leave_request(current_setting('t.ayse')::uuid, (now() AT TIME ZONE 'Europe/Istanbul')::date + 5, (now() AT TIME ZONE 'Europe/Istanbul')::date + 5, 'closed'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: calisan isletmeyi kapatamaz'; END $$;
DO $$ BEGIN PERFORM core.leave_decide(current_setting('t.req')::uuid, true); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: calisan kendi istegini onaylayamaz'; END $$;
SELECT count(*) AS ayse_gorur FROM core.member_leaves(:'m_ayse'::uuid);   -- kendi istegi + isletme kapali = 2
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
SELECT core.member_accept(sha256('hrm2')) IS NOT NULL AS mudur_katildi;
SELECT count(*) AS mudur_gorur FROM core.member_leaves(:'m_mgr'::uuid);   -- hepsi = 3
SELECT d.status, d.conflicts FROM core.member_leave_decide(:'m_mgr'::uuid, :'istek'::uuid, true) d;   -- 1 randevu cakisiyor
DO $$ BEGIN PERFORM core.member_leave_decide(current_setting('t.mgr')::uuid, current_setting('t.req')::uuid, false); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: ikinci karar olmaz'; END $$;
COMMIT;
-- Ayse (hrm.write yok) karar veremez; kendi iznini geri ceker
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
DO $$ BEGIN PERFORM core.member_leave_decide(current_setting('t.ayse')::uuid, current_setting('t.req')::uuid, false); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: izinsiz karar olmaz'; END $$;
COMMIT;
RESET ROLE;
SELECT jsonb_array_length(attributes #> '{booking,resources,0,off}') AS ayse_off FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
SELECT core.leave_cancel(:'istek'::uuid);
COMMIT;
RESET ROLE;
SELECT attributes #> '{booking,resources,0}' ? 'off' AS ayse_off_kalkti FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
-- yabanci gorulmeyen izni geri cekemez; sahip sayfayi yeniden yazinca leave_apply geri getirir
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000c',true) \g /dev/null
DO $$ BEGIN PERFORM core.leave_cancel(current_setting('t.req')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci geri cekemez'; END $$;
DO $$ BEGIN PERFORM core.leave_apply('00000000-0000-0000-0000-0000000000f9'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci uygulayamaz'; END $$;
COMMIT;
RESET ROLE;
UPDATE core.nodes SET attributes = jsonb_set(attributes, '{booking}', (attributes -> 'booking') - 'off' #- '{resources,1,off}')
 WHERE id = '00000000-0000-0000-0000-0000000000f9';
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.leave_apply('00000000-0000-0000-0000-0000000000f9');
COMMIT;
RESET ROLE;
SELECT jsonb_array_length(attributes #> '{booking,resources,1,off}') AS ece_off_geri, jsonb_array_length(attributes #> '{booking,off}') AS sayfa_off_geri
  FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000f9';
