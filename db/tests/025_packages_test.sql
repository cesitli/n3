-- 025 abonelik/paket testi: bos (deneme) veritabaninda, 016, 022, 023 ve 025 kurulduktan sonra:
--   psql -f db/tests/025_packages_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.nodes WHERE id = '00000000-0000-0000-0000-0000000000fc';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000b','00000000-0000-0000-0000-00000000000b','person','Calisan','private','active','user'),
 ('00000000-0000-0000-0000-00000000000e','00000000-0000-0000-0000-00000000000e','person','Muhasebeci','private','active','user'),
 ('00000000-0000-0000-0000-00000000000d','00000000-0000-0000-0000-00000000000d','person','Yabanci','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000000fc','00000000-0000-0000-0000-00000000000a','listing','Pilates Evi','public','active','user','{"capabilities":["booking"]}');
INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, status, invite_expires, accepted_at) VALUES
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fc','00000000-0000-0000-0000-00000000000b','Eğitmen','staff','{package.read,package.write}','active', now(), now()),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-0000000000fc','00000000-0000-0000-0000-00000000000e','Müşavir','accountant','{package.read}','active', now(), now());
RESET ROLE;

SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
-- tanimlar: 3 seans / 30 gun / 900 TL; aylik sinirsiz uyelik / 1500 TL
SELECT core.pkg_plan_put('00000000-0000-0000-0000-0000000000fc', NULL, '3 seans pilates', 3, 30, 90000) AS seans \gset
SELECT core.pkg_plan_put('00000000-0000-0000-0000-0000000000fc', NULL, 'Aylık üyelik', NULL, 30, 150000) AS aylik \gset
SELECT set_config('t.seans', :'seans', false) \g /dev/null
DO $$ BEGIN PERFORM core.pkg_plan_put('00000000-0000-0000-0000-0000000000fc', NULL, 'Bos', NULL, NULL, 100); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: sayi ya da sure gerekli'; END $$;
-- satis: tanimin kopyasi; tanim sonra degisse de satilan degismez
SELECT core.pkg_sell(:'seans', 'Ayşe K.', '+905551112233', NULL) AS p1 \gset
SELECT set_config('t.p1', :'p1', false) \g /dev/null
SELECT core.pkg_plan_put('00000000-0000-0000-0000-0000000000fc', :'seans', '3 seans pilates', 3, 30, 99000);
DO $$ BEGIN
  IF (SELECT price_kurus FROM core.packages WHERE id = current_setting('t.p1')::uuid) <> 90000 THEN RAISE EXCEPTION 'FAIL: satis kopyasi degismez'; END IF;
  IF (SELECT ends_on - starts_on FROM core.packages WHERE id = current_setting('t.p1')::uuid) <> 29 THEN RAISE EXCEPTION 'FAIL: 30 gun gecerli'; END IF;
  IF (SELECT amount_kurus FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fc') WHERE source = 'package') <> 90000 THEN RAISE EXCEPTION 'FAIL: satis deftere aday'; END IF;
END $$;
-- kullanim: 3 hak; dorduncusu olmaz; geri alinan yeniden kullanilir
SELECT (core.pkg_use(:'p1', 'Pzt')).remaining AS kalan1;
SELECT (core.pkg_use(:'p1')).use_id AS u2 \gset
SELECT set_config('t.u2', :'u2', false) \g /dev/null
SELECT (core.pkg_use(:'p1')).remaining AS kalan0;
DO $$ BEGIN PERFORM core.pkg_use(current_setting('t.p1')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: hak bitince kullanilmaz'; END $$;
SELECT core.pkg_unuse(:'u2') AS geri_alindi_kalan;
DO $$ BEGIN PERFORM core.pkg_unuse(current_setting('t.u2')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: bir kez geri alinir'; END $$;
DO $$ BEGIN UPDATE core.package_uses SET delta = 1; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: kullanim defteri degismez'; END $$;
DO $$ BEGIN
  IF (SELECT remaining FROM core.pkg_list('00000000-0000-0000-0000-0000000000fc') WHERE id = current_setting('t.p1')::uuid) <> 1 THEN RAISE EXCEPTION 'FAIL: kalan 1'; END IF;
END $$;
-- abonelik: yenileme onceki bitisin ertesinden baslar; bir kez
SELECT core.pkg_sell(:'aylik', 'Can', NULL, current_date - 25) AS p2 \gset
SELECT set_config('t.p2', :'p2', false) \g /dev/null
SELECT core.pkg_renew(:'p2') AS p3 \gset
SELECT set_config('t.p3', :'p3', false) \g /dev/null
DO $$ BEGIN
  IF (SELECT starts_on FROM core.packages WHERE id = current_setting('t.p3')::uuid) <> (SELECT ends_on + 1 FROM core.packages WHERE id = current_setting('t.p2')::uuid) THEN RAISE EXCEPTION 'FAIL: yenileme ardisik'; END IF;
  IF (SELECT state FROM core.pkg_list('00000000-0000-0000-0000-0000000000fc') WHERE id = current_setting('t.p3')::uuid) <> 'upcoming' THEN RAISE EXCEPTION 'FAIL: yenileme henuz baslamadi'; END IF;
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fc') WHERE source = 'package') <> 3 THEN RAISE EXCEPTION 'FAIL: her satis/yenileme aday'; END IF;
END $$;
DO $$ BEGIN PERFORM core.pkg_renew(current_setting('t.p2')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: bir kez yenilenir'; END $$;
-- iptal: kullanilamaz, aday duser
SELECT core.pkg_cancel(:'p3');
DO $$ BEGIN
  IF (SELECT count(*) FROM core.cash_candidates('00000000-0000-0000-0000-0000000000fc') WHERE source = 'package') <> 2 THEN RAISE EXCEPTION 'FAIL: iptal aday dusurur'; END IF;
END $$;
-- gecmis tarihli bitmis paket: kullanilamaz
SELECT core.pkg_sell(:'seans', NULL, NULL, current_date - 40) AS p4 \gset
SELECT set_config('t.p4', :'p4', false) \g /dev/null
DO $$ BEGIN PERFORM core.pkg_use(current_setting('t.p4')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: suresi gecen kullanilmaz'; END $$;
DO $$ BEGIN PERFORM core.pkg_sell(gen_random_uuid(), NULL, NULL, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: tanimsiz satis olmaz'; END $$;
DO $$ BEGIN PERFORM core.pkg_sell(current_setting('t.p1')::uuid, NULL, NULL, current_date + 90); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: paket kimligi tanim degil'; END $$;
SELECT core.pkg_link(:'p1', sha256('pk-tok-1'));
COMMIT;

-- musteri (oturumsuz): kalan hakki gorur, numarasi gorunmez -------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','',true) \g /dev/null
SELECT business, name, uses, used, remaining, state, cardinality(used_on) AS gun FROM core.pkg_peek(sha256('pk-tok-1'));
DO $$ BEGIN
  IF (SELECT remaining FROM core.pkg_peek(sha256('pk-tok-1'))) <> 1 THEN RAISE EXCEPTION 'FAIL: musteri kalan 1'; END IF;
  IF (SELECT cardinality(used_on) FROM core.pkg_peek(sha256('pk-tok-1'))) <> 2 THEN RAISE EXCEPTION 'FAIL: geri alinan gun sayilmaz'; END IF;
  IF (SELECT count(*) FROM core.packages) <> 0 THEN RAISE EXCEPTION 'FAIL: tablo oturumsuz gorunmez'; END IF;
END $$;
DO $$ BEGIN PERFORM core.pkg_use(current_setting('t.p1')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: musteri kullanim dusemez'; END $$;
COMMIT;

-- calisan (package.write): kullanim dusurur ---------------------------------------------------------------------
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000b',true) \g /dev/null
SELECT (core.pkg_use(current_setting('t.p1')::uuid, 'Çar')).remaining AS calisan_dustu;
COMMIT;
-- muhasebeci (package.read): gorur, dusuremez, satamaz
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000e',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.pkg_list('00000000-0000-0000-0000-0000000000fc')) < 3 THEN RAISE EXCEPTION 'FAIL: muhasebeci gorur'; END IF;
END $$;
DO $$ BEGIN PERFORM core.pkg_use(current_setting('t.p2')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: muhasebeci dusuremez'; END $$;
DO $$ BEGIN PERFORM core.pkg_plan_put('00000000-0000-0000-0000-0000000000fc', NULL, 'x', 1, NULL, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: muhasebeci tanim yazamaz'; END $$;
COMMIT;
-- yabanci
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000d',true) \g /dev/null
DO $$ BEGIN PERFORM core.pkg_list('00000000-0000-0000-0000-0000000000fc'); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci goremez'; END $$;
DO $$ BEGIN PERFORM core.pkg_use(current_setting('t.p2')::uuid); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: yabanci dusuremez'; END $$;
DO $$ BEGIN PERFORM core.pkg_sell(current_setting('t.seans')::uuid, NULL, NULL, NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yabanci satamaz'; END $$;
COMMIT;
RESET ROLE;
