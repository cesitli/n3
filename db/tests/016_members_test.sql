-- 016 uyelik testi: bos (deneme) veritabaninda, 016 kurulduktan sonra: psql -f db/tests/016_members_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
-- kisiler
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000b','00000000-0000-0000-0000-00000000000b','person','Ayse','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Yabanci','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-00000000000a','listing','Selin','public','active','user','{"booking":{"capacity":1}}')
ON CONFLICT DO NOTHING;
INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, resource, kind) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-00000000000c','[{"name":"Kesim","minutes":30}]', now()+interval '1 day', now()+interval '1 day 30 min', now()+interval '1 hour','{"name":"M","phone":"5"}','{"key":"ayse","name":"Ayşe"}','slot'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-00000000000c','[{"name":"Fon","minutes":30}]', now()+interval '2 day', now()+interval '2 day 30 min', now()+interval '1 hour','{"name":"M","phone":"5"}','{"key":"ece","name":"Ece"}','slot');
RESET ROLE;
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.member_invite('00000000-0000-0000-0000-0000000000f1','Ayşe','staff','{booking.read,booking.write}','ayse', sha256('tok1'), NULL) AS inv \gset
SELECT set_config('t.inv', :'inv', false) \g /dev/null
COMMIT;
-- yabanci sahibin sayfasina davet edemez
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
DO $$ BEGIN PERFORM core.member_invite('00000000-0000-0000-0000-0000000000f1','x','staff','{}',NULL, sha256('tokx'), NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci davet edemez'; END $$;
-- uye degilken okuyamaz
DO $$ BEGIN PERFORM core.member_bookings(current_setting('t.inv')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: kabul etmeden okuyamaz'; END $$;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
SELECT core.member_accept(sha256('tok1')) = :'inv'::uuid AS accepted;
SELECT count(*) AS my_bookings_rls FROM core.bookings;  -- RLS: 0
SELECT services->0->>'name' AS gorunen FROM core.member_bookings(:'inv'::uuid);
COMMIT;
SET ROLE n3_admin;
SELECT id AS ece FROM core.bookings WHERE resource->>'key'='ece' \gset
SELECT set_config('t.ece', :'ece', false) \g /dev/null
SELECT id AS ays FROM core.bookings WHERE resource->>'key'='ayse' \gset
SELECT set_config('t.ays', :'ays', false) \g /dev/null
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
DO $$ BEGIN PERFORM core.member_decide_booking(current_setting('t.inv')::uuid, current_setting('t.ece')::uuid, true); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baskasinin randevusunu yanitlayamaz'; END $$;
SELECT core.member_decide_booking(:'inv'::uuid, :'ays'::uuid, true) AS karar;
DO $$ BEGIN PERFORM core.member_orders(current_setting('t.inv')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: siparis izni yok'; END $$;
COMMIT;
-- ikinci kabul olmaz (token silindi)
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
DO $$ BEGIN PERFORM core.member_accept(sha256('tok1')); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: davet tek kullanimlik'; END $$;
COMMIT;
-- sahip cikarir, uye artik okuyamaz; sahip kendi karari hala calisir
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.member_revoke(:'inv'::uuid);
SELECT core.decide_booking(:'ece'::uuid, false) AS sahip_karar;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
DO $$ BEGIN PERFORM core.member_bookings(current_setting('t.inv')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: cikarilan okuyamaz'; END $$;
COMMIT;
RESET ROLE;
SELECT kind, actor_node_id FROM core.events WHERE kind IN ('member_joined','booking_confirmed','booking_declined') ORDER BY created_at DESC LIMIT 3;
