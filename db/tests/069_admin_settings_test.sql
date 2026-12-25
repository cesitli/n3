-- 069 yonetim ayarlari testi: 069 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/069_admin_settings_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user' FROM (VALUES
 ('00000000-0000-0000-0000-0000000069a1', 'Sahip Bir'), ('00000000-0000-0000-0000-0000000069a2', 'Finans Iki'),
 ('00000000-0000-0000-0000-0000000069a3', 'Aday Uc'), ('00000000-0000-0000-0000-0000000069a4', 'Misafir')) x(id, name);
INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at) VALUES
 ('00000000-0000-0000-0000-0000000069a3', 'phone', sha256('aday'), now());
UPDATE core.nodes SET status = 'proposed',
       attributes = (attributes - 'rule' - 'pending' - 'approved_by' - 'approved_at') || '{"version": 0}'
 WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy');
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000069a1', '{owner,finance}') \g /dev/null
SELECT core.admin_grant('00000000-0000-0000-0000-0000000069a2', '{finance}') \g /dev/null

-- 1. Yetki: owner olmayan yoneticileri goremez, arayamaz, degistiremez
SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a2', true) \g /dev/null
DO $$ BEGIN PERFORM * FROM core.admin_list(); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: finans yoneticileri goremez'; END $$;
DO $$ BEGIN PERFORM * FROM core.admin_lookup(sha256('aday'), NULL); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: finans kisi arayamaz'; END $$;
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{finance}', 'deneme'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: finans yonetici ekleyemez'; END $$;

-- 2. Owner: ara, ekle, degistir, cikar; kendine dokunamaz; dogrulanmamis hesap olmaz
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a1', true) \g /dev/null
DO $$ DECLARE r record; BEGIN
  SELECT * INTO r FROM core.admin_lookup(sha256('aday'), NULL);
  IF r.id <> '00000000-0000-0000-0000-0000000069a3' OR NOT r.eligible OR r.roles <> '{}' THEN RAISE EXCEPTION 'FAIL: arama'; END IF;
  IF EXISTS (SELECT 1 FROM core.admin_lookup(sha256('yok'), NULL)) THEN RAISE EXCEPTION 'FAIL: olmayan numara'; END IF;
  IF (SELECT eligible FROM core.admin_lookup(NULL, '00000000-0000-0000-0000-0000000069a4')) THEN RAISE EXCEPTION 'FAIL: dogrulanmamis'; END IF;
  IF (SELECT name FROM core.admin_lookup(NULL, '00000000-0000-0000-0000-0000000069a4')) IS NOT NULL THEN RAISE EXCEPTION 'FAIL: Misafir ad degil'; END IF;
  RAISE NOTICE 'ok: tek kisi arama';
END $$;
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a1', '{owner,finance,trust}', 'kendime'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: kendi yetkisini degistiremez'; END $$;
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a4', '{finance}', 'telefonsuz'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3A02' THEN RAISE NOTICE 'ok: telefonu dogrulanmamis kisi yonetici olamaz'; END $$;
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{kral}', 'bilinmeyen'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen yetki reddedilir'; END $$;
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{trust}', ' '); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gerekce zorunlu'; END $$;
DO $$ BEGIN
  IF core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{trust}', 'ise alindi') <> 'grant'
     OR core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{trust}', 'tekrar') <> 'unchanged'
     OR core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{owner,trust}', 'sahip oldu') <> 'update' THEN RAISE EXCEPTION 'FAIL: ayar'; END IF;
  RAISE NOTICE 'ok: ekle, ayni, degistir';
END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a3', true) \g /dev/null
DO $$ BEGIN
  IF core.admin_set_roles('00000000-0000-0000-0000-0000000069a1', '{}', 'ayrildi') <> 'revoke' THEN RAISE EXCEPTION 'FAIL'; END IF;
  IF (SELECT count(*) FROM core.admin_list() WHERE id = '00000000-0000-0000-0000-0000000069a1') <> 0 THEN RAISE EXCEPTION 'FAIL: listede kaldi'; END IF;
  RAISE NOTICE 'ok: cikarma'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a1', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a3', '{}', 'karsilik'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: cikarilan yonetici islem yapamaz'; END $$;
-- telefonu dogrulanmamis eski yoneticinin yetkisi azaltilabilir / kaldirilabilir (a1'in telefonu yok), ama eklenemez
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_set_roles('00000000-0000-0000-0000-0000000069a1', '{finance}', 'geri al'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN SQLSTATE 'N3A02' THEN RAISE NOTICE 'ok: geri ekleme de telefon ister'; END $$;
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000069a1', '{owner,finance}') \g /dev/null
SET ROLE n3_app;

-- 3. Fiyat: oner, gorulen oneri, iki kisi, red gerekcesi
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a3', true) \g /dev/null
DO $$ BEGIN PERFORM core.admin_settings(); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: finans olmayan fiyat ayarlarini goremez'; END $$;
DO $$ BEGIN IF core.admin_settings_waiting() <> 0 THEN RAISE EXCEPTION 'FAIL'; END IF; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a1', true) \g /dev/null
SELECT core.admin_price_propose('sponsored_slot_day', '{"kind":"fixed","amount_kurus":5000}', 'acilis fiyati') \g /dev/null
CREATE FUNCTION pg_temp.seen(k text) RETURNS text LANGUAGE sql AS $$
  SELECT p #>> '{pending,at}' FROM jsonb_array_elements(core.admin_settings() -> 'prices') p WHERE p ->> 'key' = k $$;
DO $$ BEGIN
  IF core.admin_settings_waiting() <> 0 THEN RAISE EXCEPTION 'FAIL: kendi onerim sayildi'; END IF;
  PERFORM core.admin_setting_decide('price', 'sponsored_slot_day', pg_temp.seen('sponsored_slot_day'), true, 'ben'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: oneren onaylayamaz'; END $$;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a2', true) \g /dev/null
DO $$ DECLARE p jsonb; BEGIN
  IF core.admin_settings_waiting() <> 1 THEN RAISE EXCEPTION 'FAIL: bekleyen sayisi'; END IF;
  SELECT x INTO p FROM jsonb_array_elements(core.admin_settings() -> 'prices') x WHERE x ->> 'key' = 'sponsored_slot_day';
  IF p #>> '{pending,by_name}' <> 'Sahip Bir' OR (p #>> '{pending,mine}')::boolean OR p -> 'pending' ? 'by' THEN RAISE EXCEPTION 'FAIL: oneren'; END IF;
  BEGIN PERFORM core.admin_setting_decide('price', 'sponsored_slot_day', '2020-01-01T00:00:00+00:00', true, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN SQLSTATE 'N3A01' THEN RAISE NOTICE 'ok: gorulmeyen oneri onaylanamaz'; END;
  BEGIN PERFORM core.admin_setting_decide('price', 'sponsored_slot_day', pg_temp.seen('sponsored_slot_day'), false, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: red gerekce ister'; END;
  IF core.admin_setting_decide('price', 'sponsored_slot_day', pg_temp.seen('sponsored_slot_day'), true, NULL) <> 'active' THEN RAISE EXCEPTION 'FAIL'; END IF;
  IF (SELECT amount_kurus FROM core.credit_quote('sponsored_slot_day')) <> 5000 THEN RAISE EXCEPTION 'FAIL: fiyat acilmadi'; END IF;
  BEGIN PERFORM core.admin_setting_decide('price', 'sponsored_slot_day', 'x', true, NULL); RAISE EXCEPTION 'FAIL';
    EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: karar bir kez'; END;
END $$;

-- 4. Politika ayni yoldan
SELECT core.admin_credit_policy_propose(NULL, 'tohumdaki degerler') \g /dev/null
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000069a1', true) \g /dev/null
DO $$ BEGIN
  IF core.admin_setting_decide('credit_policy', 'default', core.admin_settings() #>> '{policy,pending,at}', true, NULL) <> 'active' THEN
    RAISE EXCEPTION 'FAIL: politika karari'; END IF;
  IF NOT (core.credit_offer() ->> 'topup_open')::boolean THEN RAISE EXCEPTION 'FAIL: politika acilmadi'; END IF;
  RAISE NOTICE 'ok: politika iki kisiyle acildi'; END $$;

-- 5. Denetim izi: kim, ne; ham numara ozeti yok
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.admin_log_view(200) WHERE action = 'admin.grant' AND target_label = 'Aday Uc' AND actor_name = 'Sahip Bir'
                    AND roles = '["trust"]' AND NOT from_server) THEN RAISE EXCEPTION 'FAIL: ekleme kaydi'; END IF;
  IF NOT EXISTS (SELECT 1 FROM core.admin_log_view(200) WHERE action = 'price.activate' AND target_label = 'Sponsorlu yer (gün)'
                    AND actor_name = 'Finans Iki') THEN RAISE EXCEPTION 'FAIL: fiyat kaydi'; END IF;
  IF (SELECT count(*) FROM core.admin_log_view(200) WHERE action = 'admin.lookup') < 4 THEN RAISE EXCEPTION 'FAIL: arama kaydi'; END IF;
  RAISE NOTICE 'ok: denetim izi'; END $$;
DO $$ BEGIN PERFORM core.admin_name('00000000-0000-0000-0000-0000000069a3'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: ic fonksiyonlar uygulamaya kapali'; END $$;
RESET ROLE;
\echo '069 yonetim ayarlari testi: tum denetimler gecti'
ROLLBACK;
