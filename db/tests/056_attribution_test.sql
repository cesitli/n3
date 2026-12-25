-- 056 kaynak takibi ve sonuc onayi testi: bos (deneme) veritabaninda, 056 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/054_attribution_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Yeniden calistirilabilir.
-- Basarisiz bir denetim 'FAIL' ile durur (ON_ERROR_STOP).
\set ON_ERROR_STOP on
\set QUIET on
SET ROLE n3_admin;
-- temizlik (sonuc ve cevaplar kayitla birlikte silinir)
DELETE FROM core.results WHERE provider_id IN ('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054a2');
DELETE FROM core.bookings WHERE owner_id IN ('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054a2');
DELETE FROM core.shop_orders WHERE owner_id = '00000000-0000-0000-0000-0000000054a1';
DELETE FROM core.work_orders WHERE owner_id = '00000000-0000-0000-0000-0000000054a1';
DELETE FROM core.members WHERE owner_id = '00000000-0000-0000-0000-0000000054a1';
DELETE FROM core.customer_notes WHERE owner_id = '00000000-0000-0000-0000-0000000054a1';
DELETE FROM core.campaigns WHERE code LIKE 'test054%';
DELETE FROM core.acquisitions WHERE person_id::text LIKE '00000000-0000-0000-0000-0000000054%';
DELETE FROM core.nodes WHERE id IN ('00000000-0000-0000-0000-0000000054f1', '00000000-0000-0000-0000-0000000054f2');
DELETE FROM core.nodes WHERE id::text LIKE '00000000-0000-0000-0000-0000000054%';
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054a1','person','Kuafor Sahibi','private','active','user'),
 ('00000000-0000-0000-0000-0000000054a2','00000000-0000-0000-0000-0000000054a2','person','Rakip Isletme','private','active','user'),
 ('00000000-0000-0000-0000-0000000054c1','00000000-0000-0000-0000-0000000054c1','person','Yeni Musteri','private','active','user'),
 ('00000000-0000-0000-0000-0000000054c2','00000000-0000-0000-0000-0000000054c2','person','Eski Musteri','private','active','user'),
 ('00000000-0000-0000-0000-0000000054c3','00000000-0000-0000-0000-0000000054c3','person','Calisan','private','active','user'),
 ('00000000-0000-0000-0000-0000000054c4','00000000-0000-0000-0000-0000000054c4','person','Misafir','private','active','user'),
 ('00000000-0000-0000-0000-0000000054c5','00000000-0000-0000-0000-0000000054c5','person','Hesap','private','active','user'),
 ('00000000-0000-0000-0000-0000000054d1','00000000-0000-0000-0000-0000000054d1','person','Yonetici','private','active','user');
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes) VALUES
 ('00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054a1','listing','Deneme Kuafor','public','active','user',
  '{"type":"kuafor","booking":{"services":[{"name":"Sac kesimi","minutes":30,"price_try":400}]}}'),
 ('00000000-0000-0000-0000-0000000054f2','00000000-0000-0000-0000-0000000054a2','listing','Rakip Kuafor','public','active','user',
  '{"type":"kuafor"}');
INSERT INTO core.members (owner_id, listing_id, member_id, label, role, perms, status, invite_expires, accepted_at) VALUES
 ('00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054c3',
  'Usta','staff','{booking.read,booking.write}','active', now(), now());
-- kampanyalar: kuaforun etkin reklami, rakibin reklami, platformun kendi kampanyasi, penceresi 1 gun olan reklam
INSERT INTO core.campaigns (code, sponsor_id, listing_id, channel, label, window_days, starts_at, status, accepted_at) VALUES
 ('test054ad', '00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054f1', 'instagram', 'Kuafor IG', 7,
  now() - interval '30 days', 'active', now() - interval '30 days'),
 ('test054rv', '00000000-0000-0000-0000-0000000054a2', NULL, 'google', 'Rakip', 7, now() - interval '30 days', 'active',
  now() - interval '30 days'),
 ('test054pl', NULL, NULL, 'instagram', 'Platform testi', 7, now() - interval '30 days', 'active', NULL),
 ('test054w1', '00000000-0000-0000-0000-0000000054a1', NULL, 'youtube', 'Kisa pencere', 1, now() - interval '30 days',
  'active', now() - interval '30 days'),
 ('test054dr', '00000000-0000-0000-0000-0000000054a1', NULL, 'tiktok', 'Onaysiz', 7, now() - interval '30 days', 'draft', NULL);
INSERT INTO core.admins (node_id, roles) VALUES ('00000000-0000-0000-0000-0000000054d1', '{trust,finance}')
ON CONFLICT (node_id) DO UPDATE SET roles = EXCLUDED.roles, revoked_at = NULL;

-- ---------------------------------------------------------------------------------------------------------
-- 1) Dokunus siniflari
-- ---------------------------------------------------------------------------------------------------------
DO $$
DECLARE
  p  uuid := '00000000-0000-0000-0000-0000000054a1';
  l  uuid := '00000000-0000-0000-0000-0000000054f1';
  t0 bigint := extract(epoch FROM now() - interval '1 day')::bigint;
  t9 bigint := extract(epoch FROM now() - interval '3 days')::bigint;
  j  jsonb;
BEGIN
  j := core.touch_resolve(jsonb_build_object('c', 'test054ad', 'a', t0, 's', 'IG', 'x', 'f'), p, l);
  IF j ->> 'cls' <> 'platform_ad' OR j ->> 'channel' <> 'instagram' OR j ->> 'click' <> 'f' THEN RAISE EXCEPTION 'FAIL: reklam %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054ad', 'a', t0), p, '00000000-0000-0000-0000-0000000054f2');
  IF j ->> 'cls' <> 'external' THEN RAISE EXCEPTION 'FAIL: baska sayfanin reklami %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054rv', 'a', t0), p, l);
  IF j ->> 'cls' <> 'external' OR j ? 'stale' THEN RAISE EXCEPTION 'FAIL: rakibin reklami ucret dogurmaz %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054w1', 'a', t9), p, l);
  IF j ->> 'cls' <> 'external' OR NOT (j ->> 'stale')::boolean THEN RAISE EXCEPTION 'FAIL: pencere disi %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054dr', 'a', t0), p, l);
  IF j ->> 'cls' <> 'external' THEN RAISE EXCEPTION 'FAIL: onaylanmamis kampanya %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054ad'), p, l);
  IF j ->> 'cls' = 'platform_ad' THEN RAISE EXCEPTION 'FAIL: tiklama ani olmadan reklam sayilmaz %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054ad', 'a', extract(epoch FROM now() + interval '1 day')::bigint), p, l);
  IF j ->> 'cls' = 'platform_ad' THEN RAISE EXCEPTION 'FAIL: gelecekteki tiklama %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('c', 'test054pl', 'a', t0), p, l);
  IF j ->> 'cls' <> 'platform_own' THEN RAISE EXCEPTION 'FAIL: platform kampanyasi %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('k', 'p', 'a', t0), p, l);
  IF j ->> 'cls' <> 'owner_link' THEN RAISE EXCEPTION 'FAIL: kendi linki %', j; END IF;
  j := core.touch_resolve(jsonb_build_object('s', 'Insta<script>', 'n', 'kis_2026', 'a', t0), p, l);
  IF j ->> 'cls' <> 'external' OR j #>> '{utm,source}' <> 'instascript' THEN RAISE EXCEPTION 'FAIL: utm temizligi %', j; END IF;
  j := core.touch_resolve(NULL, p, l, true);
  IF j ->> 'cls' <> 'internal' THEN RAISE EXCEPTION 'FAIL: platform ici %', j; END IF;
  j := core.touch_resolve(NULL, p, l);
  IF j ->> 'cls' <> 'direct' THEN RAISE EXCEPTION 'FAIL: dogrudan %', j; END IF;
  RAISE NOTICE 'ok: dokunus siniflari';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 2) Randevu istegi sonuc kaydi acar; kaynak yalniz musterinin kendi oturumundan okunur
-- ---------------------------------------------------------------------------------------------------------
BEGIN;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c1', true) \g /dev/null
SELECT set_config('app.touch', json_build_object('c', 'test054ad', 'a', extract(epoch FROM now() - interval '2 hours')::bigint)::text, true) \g /dev/null
INSERT INTO core.bookings (id, owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, resource) VALUES
 ('00000000-0000-0000-0000-0000000054b1','00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1',
  '00000000-0000-0000-0000-0000000054c1','[{"name":"Sac kesimi","minutes":30,"price_try":400}]',
  now() - interval '2 hours', now() - interval '90 minutes', now() + interval '1 hour',
  '{"name":"Yeni","phone":"+905550000001"}', '{"key":"ayse","name":"Ayse"}');
COMMIT;
DO $$
DECLARE r core.results%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.results WHERE source = 'booking' AND ref_id = '00000000-0000-0000-0000-0000000054b1';
  IF NOT FOUND THEN RAISE EXCEPTION 'FAIL: sonuc kaydi acilmadi'; END IF;
  IF r.touch ->> 'cls' <> 'platform_ad' OR NOT r.new_customer OR r.value_kurus <> 40000 THEN RAISE EXCEPTION 'FAIL: kayit %', row_to_json(r); END IF;
  IF r.content ->> 'resource' <> 'ayse' OR r.content ->> 'type_key' <> 'kuafor' OR r.content -> 'items' <> '["Sac kesimi"]' THEN
    RAISE EXCEPTION 'FAIL: icerik %', r.content; END IF;
  IF r.armed_at IS NOT NULL THEN RAISE EXCEPTION 'FAIL: onaylanmadan cevap acilmaz'; END IF;
  RAISE NOTICE 'ok: istek sonuc kaydi acar (reklam, yeni musteri, deger, icerik)';
END $$;
-- isletmenin kendi oturumunda verilen dokunus musteriye yazilmaz
BEGIN;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000054a1', true) \g /dev/null
SELECT set_config('app.touch', json_build_object('c', 'test054ad', 'a', extract(epoch FROM now())::bigint)::text, true) \g /dev/null
INSERT INTO core.bookings (id, owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact) VALUES
 ('00000000-0000-0000-0000-0000000054b9','00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1',
  '00000000-0000-0000-0000-0000000054c4','[{"name":"Fon","minutes":30}]', now() + interval '1 day', now() + interval '1 day 30 minutes',
  now() + interval '1 hour', '{"name":"Baska","phone":"+905550000009"}');
COMMIT;
DO $$ BEGIN
  IF (SELECT touch ->> 'cls' FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b9') <> 'direct'
     OR (SELECT value_kurus FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b9') IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: baskasinin oturumundaki dokunus / fiyatsiz hizmet'; END IF;
  RAISE NOTICE 'ok: dokunus yalniz musterinin oturumundan, fiyatsiz hizmette deger yok';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 3) Yeni musteri: eski sonuc (hesap ya da telefon), is emri, musteri defteri, ekip uyesi
-- ---------------------------------------------------------------------------------------------------------
INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status) VALUES
 ('00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054c2',
  '[{"name":"Sac kesimi","minutes":30}]', now() - interval '60 days', now() - interval '60 days' + interval '30 minutes',
  now() - interval '61 days', '{"name":"Eski","phone":"+905550000002"}', 'pending');
-- eski kayit: sonuc tablosundan once onaylanmis (sonuc kaydini silip eski hale getiriyoruz)
UPDATE core.bookings SET status = 'confirmed' WHERE customer_id = '00000000-0000-0000-0000-0000000054c2';
DELETE FROM core.results WHERE customer_id = '00000000-0000-0000-0000-0000000054c2';
DO $$
DECLARE p uuid := '00000000-0000-0000-0000-0000000054a1';
BEGIN
  IF NOT core.result_known(p, '00000000-0000-0000-0000-0000000054c2', NULL) THEN RAISE EXCEPTION 'FAIL: eski randevu (hesap)'; END IF;
  IF NOT core.result_known(p, '00000000-0000-0000-0000-0000000054c4', '+905550000002') THEN RAISE EXCEPTION 'FAIL: eski randevu (telefon)'; END IF;
  IF core.result_known('00000000-0000-0000-0000-0000000054a2', '00000000-0000-0000-0000-0000000054c2', '+905550000002') THEN
    RAISE EXCEPTION 'FAIL: baska isletme icin yeni'; END IF;
  IF NOT core.result_known(p, '00000000-0000-0000-0000-0000000054c3', NULL) THEN RAISE EXCEPTION 'FAIL: ekip uyesi yeni sayilmaz'; END IF;
  IF core.result_known(p, '00000000-0000-0000-0000-0000000054c5', '+905550000005') THEN RAISE EXCEPTION 'FAIL: tanimadigi kisi'; END IF;
  INSERT INTO core.work_orders (owner_id, listing_id, no, title, customer_phone) VALUES
    (p, '00000000-0000-0000-0000-0000000054f1', 1, 'Boya', '+905550000005');
  IF NOT core.result_known(p, '00000000-0000-0000-0000-0000000054c5', '+905550000005') THEN RAISE EXCEPTION 'FAIL: is emri telefonu'; END IF;
  INSERT INTO core.customer_notes (owner_id, customer_id, tags) VALUES (p, '00000000-0000-0000-0000-0000000054c5', '{vip}');
  IF NOT core.result_known(p, '00000000-0000-0000-0000-0000000054c5', NULL) THEN RAISE EXCEPTION 'FAIL: musteri defteri'; END IF;
  RAISE NOTICE 'ok: yeni musteri tanimi (hesap, telefon, is emri, defter, ekip)';
END $$;
-- iptal edilmis eski istek musteriyi eski yapmaz
DO $$ BEGIN
  INSERT INTO core.bookings (owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status) VALUES
   ('00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054c4',
    '[{"name":"Fon","minutes":30}]', now() - interval '20 days', now() - interval '20 days' + interval '30 minutes',
    now() - interval '21 days', '{"name":"M","phone":"+905550000004"}', 'cancelled');
  IF core.result_known('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054c4', '+905550000004') THEN
    RAISE EXCEPTION 'FAIL: iptal sonuc degildir'; END IF;
  RAISE NOTICE 'ok: iptal edilmis eski istek sonuc sayilmaz';
END $$;
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------------
-- 4) Onay: isletme onaylar -> cevap penceresi; iki taraf "oldu" -> confirmed (both)
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_admin;
UPDATE core.bookings SET status = 'confirmed', decided_at = now() WHERE id = '00000000-0000-0000-0000-0000000054b1';
DO $$ BEGIN
  IF (SELECT armed_at IS NULL OR due_at IS NULL OR opens_at > now() FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b1') THEN
    RAISE EXCEPTION 'FAIL: onayla pencere acilmali'; END IF;
  RAISE NOTICE 'ok: onayla cevap penceresi acilir';
END $$;
RESET ROLE;
SET ROLE n3_app;
-- musteri: gecersiz cevap, cevap, ikinci cevap yok, yalniz kendi cevabini gorur
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000054c1',true) \g /dev/null
DO $$
DECLARE r uuid := (SELECT id FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b1');
BEGIN
  IF r IS NULL THEN RAISE EXCEPTION 'FAIL: musteri kendi kaydini gorur'; END IF;
  BEGIN PERFORM core.result_attest(r, 'done_known'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  IF core.result_attest(r, 'done') ->> 'state' <> 'open' THEN RAISE EXCEPTION 'FAIL: tek cevapla acik kalir'; END IF;
  BEGIN PERFORM core.result_attest(r, 'not_done'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN object_not_in_prerequisite_state THEN NULL; END;
  IF (SELECT count(*) FROM core.result_attest) <> 1 THEN RAISE EXCEPTION 'FAIL: musteri kendi cevabini gorur'; END IF;
  RAISE NOTICE 'ok: musteri cevabi (gecersiz cevap yok, ikinci cevap yok)';
END $$;
COMMIT;
-- baska isletme cevap veremez, kaydi da goremez
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000054a2',true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.results) THEN RAISE EXCEPTION 'FAIL: rakip kaydi gormez'; END IF;
END $$;
COMMIT;
SET ROLE n3_admin;
DO $$ BEGIN
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054a2', true);
  PERFORM core.result_attest((SELECT id FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b1'), 'done');
  RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baska isletme cevap veremez'; END $$;
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000054a1',true) \g /dev/null
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM core.result_attest WHERE party = 'customer') THEN RAISE EXCEPTION 'FAIL: isletme musterinin cevabini gormez'; END IF;
  IF (SELECT can_answer FROM core.result_view('booking', ARRAY['00000000-0000-0000-0000-0000000054b1'::uuid])) IS NOT TRUE THEN
    RAISE EXCEPTION 'FAIL: isletme cevaplayabilir'; END IF;
  IF (SELECT cls FROM core.result_view('booking', ARRAY['00000000-0000-0000-0000-0000000054b1'::uuid])) <> 'platform_ad' THEN
    RAISE EXCEPTION 'FAIL: isletme kaynagi gorur'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.results_pending() WHERE ref_id = '00000000-0000-0000-0000-0000000054b1') THEN RAISE EXCEPTION 'FAIL: bekleyen'; END IF;
  IF (SELECT core.result_attest(id, 'done') ->> 'state' FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b1') <> 'confirmed' THEN
    RAISE EXCEPTION 'FAIL: iki taraf oldu -> confirmed'; END IF;
  IF (SELECT verdict FROM core.results WHERE ref_id = '00000000-0000-0000-0000-0000000054b1') <> 'both' THEN RAISE EXCEPTION 'FAIL: verdict both'; END IF;
  RAISE NOTICE 'ok: iki taraf oldu -> confirmed (both); cevaplar birbirinden gizli';
END $$;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000054c1',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT cls FROM core.result_view('booking', ARRAY['00000000-0000-0000-0000-0000000054b1'::uuid])) IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: musteri kaynak/ucret bilgisini gormez'; END IF;
END $$;
COMMIT;
-- musteri artik bu isletme icin yeni degil
RESET ROLE;
DO $$ BEGIN
  IF NOT core.result_known('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054c1', NULL) THEN
    RAISE EXCEPTION 'FAIL: dogrulanmis sonuc musteriyi tanidik yapar'; END IF;
  RAISE NOTICE 'ok: dogrulanmis sonuc sonraki islemde yeni musteri saydirmaz';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 5) Sonuc tablosu: tek tek durumlar (dogrudan cevap ekleyip result_step ile)
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_admin;
CREATE OR REPLACE FUNCTION pg_temp.mk(p_ref uuid) RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE v uuid;
BEGIN
  INSERT INTO core.bookings (id, owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status) VALUES
   (p_ref, '00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054c5',
    '[{"name":"Sac kesimi","minutes":30,"price_try":400}]', now() - interval '3 hours', now() - interval '150 minutes',
    now() - interval '4 hours', '{"name":"H","phone":"+905550000005"}', 'confirmed');
  SELECT id INTO v FROM core.results WHERE ref_id = p_ref;
  RETURN v;
END $$;
CREATE OR REPLACE FUNCTION pg_temp.ans(p_r uuid, p_party text, p_answer text) RETURNS void LANGUAGE sql AS $$
  INSERT INTO core.result_attest (result_id, party, answer, via) VALUES (p_r, p_party, p_answer, 'system');
$$;
DO $$
DECLARE r uuid; s text;
BEGIN
  -- eski musterim: musteri ne derse desin confirmed (known)
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e01'); PERFORM pg_temp.ans(r, 'provider', 'done_known');
  s := core.result_step(r, false);
  IF s <> 'confirmed' OR (SELECT verdict FROM core.results WHERE id = r) <> 'known' THEN RAISE EXCEPTION 'FAIL: known %', s; END IF;
  -- isletme oldu, musteri olmadi -> disputed_weak
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e02'); PERFORM pg_temp.ans(r, 'provider', 'done'); PERFORM pg_temp.ans(r, 'customer', 'not_served');
  IF core.result_step(r, false) <> 'disputed_weak' THEN RAISE EXCEPTION 'FAIL: disputed_weak'; END IF;
  -- isletme olmadi, musteri oldu -> disputed (yonetici)
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e03'); PERFORM pg_temp.ans(r, 'provider', 'not_done'); PERFORM pg_temp.ans(r, 'customer', 'done');
  s := core.result_step(r, false);
  IF s <> 'disputed' OR (SELECT dispute_until FROM core.results WHERE id = r) IS NULL THEN RAISE EXCEPTION 'FAIL: disputed'; END IF;
  -- iki taraf olmadi -> no_show
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e04'); PERFORM pg_temp.ans(r, 'provider', 'not_done'); PERFORM pg_temp.ans(r, 'customer', 'not_done');
  IF core.result_step(r, false) <> 'no_show' THEN RAISE EXCEPTION 'FAIL: no_show'; END IF;
  -- isletme oldu, musteri sessiz; sure bitmeden acik kalir
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e05'); PERFORM pg_temp.ans(r, 'provider', 'done');
  IF core.result_step(r, false) <> 'open' THEN RAISE EXCEPTION 'FAIL: sure bitmeden acik'; END IF;
  -- sure doldu ama musteri hic hatirlatilmadi: once hatirlatilir, sure 3 gun uzar
  s := core.result_step(r, true);
  IF s <> 'open' OR (SELECT customer_nudges FROM core.results WHERE id = r) <> 1
     OR (SELECT due_at FROM core.results WHERE id = r) < now() + interval '2 days' THEN RAISE EXCEPTION 'FAIL: hatirlatmasiz sessizlik onay degil'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.jobs WHERE job_type = 'result_nudge' AND payload ->> 'result_id' = r::text
                   AND owner_id = '00000000-0000-0000-0000-0000000054c5') THEN RAISE EXCEPTION 'FAIL: hatirlatma isi'; END IF;
  -- hatirlatilmis musteri sessiz kaldi -> confirmed (silent_customer)
  s := core.result_step(r, true);
  IF s <> 'confirmed' OR (SELECT verdict FROM core.results WHERE id = r) <> 'silent_customer' THEN
    RAISE EXCEPTION 'FAIL: silent_customer'; END IF;
  -- musteri oldu, isletme sessiz (hatirlatilmis) -> confirmed (silent_provider)
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e06'); PERFORM pg_temp.ans(r, 'customer', 'done');
  UPDATE core.results SET provider_nudges = 1 WHERE id = r;
  s := core.result_step(r, true);
  IF s <> 'confirmed' OR (SELECT verdict FROM core.results WHERE id = r) <> 'silent_provider' THEN
    RAISE EXCEPTION 'FAIL: silent_provider'; END IF;
  -- isletme olmadi, musteri sessiz -> sure sonunda no_show
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e07'); PERFORM pg_temp.ans(r, 'provider', 'not_done');
  IF core.result_step(r, false) <> 'open' OR core.result_step(r, true) <> 'no_show' THEN RAISE EXCEPTION 'FAIL: olmadi + sessiz'; END IF;
  -- musteri olmadi, isletme sessiz -> no_show
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e08'); PERFORM pg_temp.ans(r, 'customer', 'not_done');
  IF core.result_step(r, true) <> 'no_show' THEN RAISE EXCEPTION 'FAIL: sessiz + olmadi'; END IF;
  -- iki taraf sessiz -> unconfirmed
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e09');
  IF core.result_step(r, true) <> 'unconfirmed' THEN RAISE EXCEPTION 'FAIL: iki taraf sessiz'; END IF;
  -- kesinlesen sonuc bir daha degismez
  IF core.result_step(r, true) <> 'unconfirmed' THEN RAISE EXCEPTION 'FAIL: kesin sonuc sabit'; END IF;
  IF (SELECT count(*) FROM core.events WHERE kind = 'result_settled' AND payload ->> 'result_id' = r::text) <> 2 THEN
    RAISE EXCEPTION 'FAIL: iki tarafa olay'; END IF;
  RAISE NOTICE 'ok: sonuc tablosunun her satiri (known, weak, disputed, no_show, sessizlik, hatirlatma, unconfirmed)';
END $$;
-- cevaplar yalniz eklenir (uygulama rolu degistiremez; tetikleyici de yalniz super kullaniciya izin verir)
SET ROLE n3_app;
DO $$ BEGIN UPDATE core.result_attest SET answer = 'not_done' WHERE answer = 'done_known'; RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: cevap degistirilemez'; END $$;
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------------
-- 6) Geri alma (10 dk), ekip uyesi cevabi, celiski ve yonetici karari
-- ---------------------------------------------------------------------------------------------------------
SET ROLE n3_admin;
DO $$ BEGIN PERFORM pg_temp.mk('00000000-0000-0000-0000-000000054e10'); END $$;
RESET ROLE;
SET ROLE n3_admin;
DO $$
DECLARE r uuid := (SELECT id FROM core.results WHERE ref_id = '00000000-0000-0000-0000-000000054e10');
        m uuid := (SELECT id FROM core.members WHERE member_id = '00000000-0000-0000-0000-0000000054c3');
BEGIN
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c3', true);
  IF core.result_attest(r, 'not_done', m) ->> 'party' <> 'provider' THEN RAISE EXCEPTION 'FAIL: ekip uyesi isletme adina'; END IF;
  -- geri al ve yeniden cevapla
  PERFORM core.result_attest(r, 'withdrawn', m);
  IF core.result_answer(r, 'provider') IS NOT NULL THEN RAISE EXCEPTION 'FAIL: geri alma'; END IF;
  PERFORM core.result_attest(r, 'not_done', m);
  -- musteri oldu der -> celiski
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c5', true);
  IF core.result_attest(r, 'done') ->> 'state' <> 'disputed' THEN RAISE EXCEPTION 'FAIL: celiski'; END IF;
  -- yonetici: gerekce zorunlu
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054d1', true);
  BEGIN PERFORM core.admin_result_decide(r, true, ''); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  IF NOT EXISTS (SELECT 1 FROM core.admin_results_disputed() d WHERE d.id = r) THEN RAISE EXCEPTION 'FAIL: celiski listesi'; END IF;
  IF core.admin_result_decide(r, true, 'Isletmenin gelir kaydi ve oda mesaji musteriyi dogruluyor') <> 'confirmed' THEN
    RAISE EXCEPTION 'FAIL: yonetici karari'; END IF;
  IF (SELECT verdict FROM core.results WHERE id = r) <> 'admin' THEN RAISE EXCEPTION 'FAIL: verdict admin'; END IF;
  IF (SELECT count(*) FROM core.events WHERE kind = 'result_decided' AND payload ->> 'result_id' = r::text) <> 2 THEN
    RAISE EXCEPTION 'FAIL: karar iki tarafa bildirilir'; END IF;
  -- celiski zaman asimi
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e11');
  PERFORM pg_temp.ans(r, 'provider', 'not_done'); PERFORM pg_temp.ans(r, 'customer', 'done');
  PERFORM core.result_step(r, false);
  UPDATE core.results SET dispute_until = now() - interval '1 minute' WHERE id = r;
  PERFORM core.result_sweep();
  IF (SELECT state || '/' || verdict FROM core.results WHERE id = r) <> 'unconfirmed/dispute_timeout' THEN
    RAISE EXCEPTION 'FAIL: celiski zaman asimi'; END IF;
  RAISE NOTICE 'ok: ekip uyesi cevabi, geri alma, celiski, gerekceli yonetici karari, zaman asimi';
END $$;
-- 10 dakikadan eski cevap geri alinamaz
DO $$
DECLARE r uuid;
BEGIN
  r := pg_temp.mk('00000000-0000-0000-0000-000000054e12');
  INSERT INTO core.result_attest (result_id, party, answer, via, created_at) VALUES (r, 'customer', 'done', 'app', now() - interval '11 minutes');
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c5', true);
  BEGIN PERFORM core.result_attest(r, 'withdrawn'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: 10 dakikadan eski cevap geri alinamaz'; END;
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 7) Gecersiz kayitlar: ret, iptal, suresi dolan istek; cevap penceresi acilmadan cevap yok
-- ---------------------------------------------------------------------------------------------------------
DO $$
DECLARE r uuid;
BEGIN
  INSERT INTO core.bookings (id, owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact) VALUES
   ('00000000-0000-0000-0000-000000054e20','00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1',
    '00000000-0000-0000-0000-0000000054c4','[{"name":"Fon","minutes":30}]', now() + interval '2 days', now() + interval '2 days 30 minutes',
    now() + interval '1 hour', '{"name":"M","phone":"+905550000004"}'),
   ('00000000-0000-0000-0000-000000054e21','00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1',
    '00000000-0000-0000-0000-0000000054c4','[{"name":"Fon","minutes":30}]', now() + interval '3 days', now() + interval '3 days 30 minutes',
    now() - interval '1 minute', '{"name":"M","phone":"+905550000004"}');
  UPDATE core.bookings SET status = 'declined' WHERE id = '00000000-0000-0000-0000-000000054e20';
  IF (SELECT state FROM core.results WHERE ref_id = '00000000-0000-0000-0000-000000054e20') <> 'void' THEN RAISE EXCEPTION 'FAIL: ret'; END IF;
  PERFORM core.result_sweep();
  IF (SELECT state FROM core.results WHERE ref_id = '00000000-0000-0000-0000-000000054e21') <> 'void' THEN RAISE EXCEPTION 'FAIL: suresi dolan istek'; END IF;
  -- gelecekteki onayli randevu: pencere acilmadan cevap yok
  INSERT INTO core.bookings (id, owner_id, listing_id, customer_id, services, starts_at, ends_at, hold_until, contact, status) VALUES
   ('00000000-0000-0000-0000-000000054e22','00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1',
    '00000000-0000-0000-0000-0000000054c4','[{"name":"Fon","minutes":30}]', now() + interval '4 days', now() + interval '4 days 30 minutes',
    now() + interval '1 hour', '{"name":"M","phone":"+905550000004"}', 'confirmed');
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c4', true);
  BEGIN PERFORM core.result_attest((SELECT id FROM core.results WHERE ref_id = '00000000-0000-0000-0000-000000054e22'), 'done'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN object_not_in_prerequisite_state THEN NULL; END;
  UPDATE core.bookings SET status = 'cancelled' WHERE id = '00000000-0000-0000-0000-000000054e22';
  IF (SELECT state FROM core.results WHERE ref_id = '00000000-0000-0000-0000-000000054e22') <> 'void' THEN RAISE EXCEPTION 'FAIL: iptal'; END IF;
  RAISE NOTICE 'ok: ret, iptal ve suresi dolan istek gecersiz; pencere acilmadan cevap yok';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 8) Siparis: kabul pencere acar, "teslim edildi" isletmenin beyanidir
-- ---------------------------------------------------------------------------------------------------------
DO $$
DECLARE o uuid := '00000000-0000-0000-0000-000000054e30'; r core.results%ROWTYPE;
BEGIN
  INSERT INTO core.shop_orders (id, owner_id, listing_id, customer_id, items, delivery, total_try, hold_until, contact) VALUES
   (o, '00000000-0000-0000-0000-0000000054a1','00000000-0000-0000-0000-0000000054f1','00000000-0000-0000-0000-0000000054c4',
    '[{"name":"Sampuan","qty":2}]','{"kind":"pickup"}', 300, now() + interval '1 day', '{"name":"M","phone":"+905550000004"}');
  SELECT * INTO r FROM core.results WHERE source = 'order' AND ref_id = o;
  IF r.value_kurus <> 30000 OR r.perm <> 'order.write' OR r.content -> 'items' <> '["Sampuan"]' THEN RAISE EXCEPTION 'FAIL: siparis kaydi %', row_to_json(r); END IF;
  UPDATE core.shop_orders SET status = 'accepted' WHERE id = o;
  UPDATE core.shop_orders SET status = 'fulfilled' WHERE id = o;
  IF core.result_answer(r.id, 'provider') <> 'done' THEN RAISE EXCEPTION 'FAIL: teslim beyan'; END IF;
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c4', true);
  IF core.result_attest(r.id, 'done') ->> 'state' <> 'confirmed' THEN RAISE EXCEPTION 'FAIL: siparis onayi'; END IF;
  RAISE NOTICE 'ok: siparis sonuc kaydi (teslim beyani + musteri onayi)';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 9) Kazanim, misafir birlesmesi, sayac, huni
-- ---------------------------------------------------------------------------------------------------------
DO $$
DECLARE i integer;
BEGIN
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c4', true);
  PERFORM set_config('app.touch', json_build_object('c', 'test054pl', 'a', extract(epoch FROM now())::bigint)::text, true);
  PERFORM core.acquisition_note('guest');
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c5', true);
  PERFORM set_config('app.touch', '', true);
  PERFORM core.acquisition_note('guest');
  PERFORM core.acquisition_note('registered');
  -- misafir (c4) hesaba (c5) birlesir: erken gelen misafirin ilk dokunusu kalir
  UPDATE core.acquisitions SET guest_at = now() - interval '1 day' WHERE person_id = '00000000-0000-0000-0000-0000000054c4';
  UPDATE core.nodes SET attributes = attributes || '{"merged_into":"00000000-0000-0000-0000-0000000054c5"}'
   WHERE id = '00000000-0000-0000-0000-0000000054c4';
  IF EXISTS (SELECT 1 FROM core.acquisitions WHERE person_id = '00000000-0000-0000-0000-0000000054c4') THEN RAISE EXCEPTION 'FAIL: tasinmadi'; END IF;
  IF (SELECT first_touch ->> 'cls' FROM core.acquisitions WHERE person_id = '00000000-0000-0000-0000-0000000054c5') <> 'platform_own'
     OR (SELECT registered_at FROM core.acquisitions WHERE person_id = '00000000-0000-0000-0000-0000000054c5') IS NULL THEN
    RAISE EXCEPTION 'FAIL: birlesme ilk dokunus'; END IF;
  IF EXISTS (SELECT 1 FROM core.results WHERE customer_id = '00000000-0000-0000-0000-0000000054c4') THEN
    RAISE EXCEPTION 'FAIL: sonuc kayitlari hesaba tasinir'; END IF;
  -- sayac: kisisel veri yok, ayni anahtar artar
  FOR i IN 1..3 LOOP PERFORM core.touch_count(jsonb_build_object('c', 'test054pl')); END LOOP;
  PERFORM core.touch_count(jsonb_build_object('s', 'meta', 'n', 'test054kis'));
  IF (SELECT landings FROM core.touch_daily d JOIN core.campaigns c ON c.id = d.campaign_id WHERE c.code = 'test054pl'
        AND d.day = (now() AT TIME ZONE 'Europe/Istanbul')::date) <> 3 THEN RAISE EXCEPTION 'FAIL: sayac'; END IF;
  -- huni (yonetici)
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054d1', true);
  IF (SELECT landings FROM core.admin_campaign_funnel(current_date - 1, current_date + 1) f
       WHERE f.label LIKE 'Platform testi%') <> 3 THEN RAISE EXCEPTION 'FAIL: huni inis'; END IF;
  IF (SELECT guests FROM core.admin_campaign_funnel(current_date - 1, current_date + 1) f
       WHERE f.label LIKE 'Platform testi%') < 1 THEN RAISE EXCEPTION 'FAIL: huni misafir'; END IF;
  IF (SELECT requests FROM core.admin_campaign_funnel(current_date - 1, current_date + 1) f
       WHERE f.label LIKE 'Kuafor IG%') < 1 THEN RAISE EXCEPTION 'FAIL: huni istek'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.admin_campaign_funnel(current_date - 1, current_date + 1) f WHERE f.grp = 'u:meta/test054kis') THEN
    RAISE EXCEPTION 'FAIL: utm grubu'; END IF;
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054c1', true);
  BEGIN PERFORM * FROM core.admin_campaign_funnel(current_date, current_date); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  RAISE NOTICE 'ok: kazanim, misafir birlesmesi, sayac ve huni';
END $$;

-- ---------------------------------------------------------------------------------------------------------
-- 10) Kampanya: yonetici olusturur, sponsor onaylar; onaysiz kampanya etkinlesmez
-- ---------------------------------------------------------------------------------------------------------
DO $$
DECLARE j jsonb;
BEGIN
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054d1', true);
  j := core.admin_campaign_create('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054f1', 'instagram', 'Aralik', 7);
  IF (SELECT status FROM core.campaigns WHERE id = (j ->> 'id')::uuid) <> 'draft' THEN RAISE EXCEPTION 'FAIL: taslak'; END IF;
  BEGIN PERFORM core.admin_campaign_set((j ->> 'id')::uuid, 'active', NULL, 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  BEGIN PERFORM core.admin_campaign_create('00000000-0000-0000-0000-0000000054a1', '00000000-0000-0000-0000-0000000054f2', 'google', 'Yanlis'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054a2', true);
  BEGIN PERFORM core.campaign_accept((j ->> 'id')::uuid); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN no_data_found THEN NULL; END;
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054a1', true);
  IF core.campaign_accept((j ->> 'id')::uuid) <> 'active' THEN RAISE EXCEPTION 'FAIL: sponsor onayi'; END IF;
  PERFORM set_config('app.owner_id', '00000000-0000-0000-0000-0000000054d1', true);
  PERFORM core.admin_campaign_set((j ->> 'id')::uuid, NULL, 1250000, 'Meta paneli 12.500 TL');
  IF (SELECT spend_kurus FROM core.campaigns WHERE id = (j ->> 'id')::uuid) <> 1250000 THEN RAISE EXCEPTION 'FAIL: harcama'; END IF;
  DELETE FROM core.campaigns WHERE id = (j ->> 'id')::uuid;
  RAISE NOTICE 'ok: kampanya olusturma, sponsor onayi, harcama';
END $$;
RESET ROLE;
\echo '056: hepsi gecti'
