-- 087 testi: 087 kurulduktan sonra, bos (deneme) veritabaninda, SUPERUSER ile:
--   psql -f db/tests/087_admin_names_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source, attributes)
SELECT x.id::uuid, x.id::uuid, 'person', x.name, 'private', 'active', 'user', x.attrs::jsonb FROM (VALUES
 ('00000000-0000-0000-0000-0000000087a1', 'Sahip Bir', '{}'),
 ('00000000-0000-0000-0000-0000000087a2', 'Misafir', '{"profile": {"name": "Ayşe Yılmaz"}}'),
 ('00000000-0000-0000-0000-0000000087a3', 'Misafir', '{"profile": {"name": " "}}'),
 ('00000000-0000-0000-0000-0000000087a4', 'Eski Ad', '{"profile": {"name": "Yeni Ad"}}')) x(id, name, attrs);
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000087a1', '{owner}') \g /dev/null
SELECT core.admin_grant(('00000000-0000-0000-0000-0000000087a' || i)::uuid, '{finance}') FROM generate_series(2, 4) i \g /dev/null

SET ROLE n3_app;
SELECT set_config('app.owner_id', '00000000-0000-0000-0000-0000000087a1', true) \g /dev/null
DO $$ DECLARE v jsonb; BEGIN
  SELECT jsonb_object_agg(right(id::text, 2), name) INTO v FROM core.admin_list() WHERE id::text LIKE '%87a_';
  IF v <> '{"a1": "Sahip Bir", "a2": "Ayşe Yılmaz", "a3": null, "a4": "Yeni Ad"}' THEN RAISE EXCEPTION 'FAIL: %', v; END IF;
  RAISE NOTICE 'ok: ad Bilgilerimden gelir, yoksa dugum adi, Misafir ad degil'; END $$;
DO $$ BEGIN PERFORM core.admin_name('00000000-0000-0000-0000-0000000087a2'); RAISE EXCEPTION 'FAIL';
  EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama fonksiyonu dogrudan cagiramaz'; END $$;
RESET ROLE;
\echo '087 yonetici adi testi: tum denetimler gecti'
ROLLBACK;
