-- 017 yonetim testi: bos (deneme) veritabaninda, 017 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/017_admin_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000000a1','00000000-0000-0000-0000-0000000000a1','person','Yonetici X','private','active','user'),
 ('00000000-0000-0000-0000-0000000000a2','00000000-0000-0000-0000-0000000000a2','person','Yonetici Y','private','active','user'),
 ('00000000-0000-0000-0000-00000000000a','00000000-0000-0000-0000-00000000000a','person','Sahip','private','active','user'),
 ('00000000-0000-0000-0000-00000000000c','00000000-0000-0000-0000-00000000000c','person','Musteri','private','active','user')
ON CONFLICT DO NOTHING;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000000f1','00000000-0000-0000-0000-00000000000a','listing','Selin','public','active','user')
ON CONFLICT DO NOTHING;
UPDATE core.nodes SET status='active', visibility='public', attributes = attributes - 'moderation' WHERE id='00000000-0000-0000-0000-0000000000f1';
RESET ROLE;
SELECT core.admin_grant('00000000-0000-0000-0000-0000000000a1', '{trust,owner}');
SELECT core.admin_grant('00000000-0000-0000-0000-0000000000a2', '{trust,finance}');
SET ROLE n3_app;
-- yonetici olmayan
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000c',true) \g /dev/null
SELECT core.admin_me() AS musteri_yetki;
DO $$ BEGIN PERFORM * FROM core.admin_reports(); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: yonetici olmayan kuyrugu goremez'; END $$;
SELECT core.report_content('listing','00000000-0000-0000-0000-0000000000f1','misleading','fiyatlar yanlis') IS NOT NULL AS sikayet;
SELECT count(*) AS kendi_sikayetim FROM core.reports;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
DO $$ BEGIN PERFORM core.report_content('listing','00000000-0000-0000-0000-0000000000f1','fake',NULL); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kendi sayfasini sikayet edemez'; END $$;
SELECT count(*) AS sahip_sikayetleri_goremez FROM core.reports;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000000a1',true) \g /dev/null
SELECT core.admin_me() AS x_yetki;
SELECT title, reason, same_target, hidden FROM core.admin_reports();
SELECT id AS rid FROM core.admin_reports() LIMIT 1 \gset
SELECT core.admin_decide_report(:'rid', 'remove', 'Yaniltici fiyat bilgisi') AS karar;
COMMIT;
SET ROLE n3_admin;
SELECT status, visibility, attributes->'moderation'->>'reason' AS neden FROM core.nodes WHERE id='00000000-0000-0000-0000-0000000000f1';
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-00000000000a',true) \g /dev/null
SELECT core.my_moderation('00000000-0000-0000-0000-0000000000f1')->>'reason' AS sahip_gorur;
SELECT core.report_content('listing','00000000-0000-0000-0000-0000000000f1','appeal','fiyatlari duzelttim') IS NOT NULL AS itiraz;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000000a2',true) \g /dev/null
SELECT id AS aid FROM core.admin_reports() WHERE reason='appeal' \gset
SELECT core.admin_decide_report(:'aid', 'restore', 'Fiyatlar duzeltildi') AS itiraz_karari;
-- dort goz
SELECT core.admin_request('user.suspend_pages','00000000-0000-0000-0000-00000000000a','Toplu sahte sayfa') AS qid \gset
SELECT set_config('t.qid', :'qid', false) \g /dev/null
DO $$ BEGIN PERFORM core.admin_approve(current_setting('t.qid')::uuid, true); RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: isteyen onaylayamaz'; END $$;
SELECT core.admin_stats() ->> 'reports_open' AS acik, jsonb_typeof(core.admin_stats()->'llm') AS maliyet_gorur;
COMMIT;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000000a1',true) \g /dev/null
SELECT action, pages, mine FROM core.admin_pending_requests();
SELECT core.admin_approve(:'qid', true) AS ikinci_onay;
SELECT core.admin_stats() ? 'llm' AS x_owner_maliyeti_gorur;
SELECT action, reason FROM core.admin_log_tail(10);
COMMIT;
RESET ROLE;
SET ROLE n3_admin;
SELECT status FROM core.nodes WHERE id='00000000-0000-0000-0000-0000000000f1';
RESET ROLE;
SET SESSION AUTHORIZATION n3_admin;
DO $$ BEGIN UPDATE core.admin_log SET reason='x'; RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: denetim izi degistirilemez (n3_admin bile)'; END $$;

RESET SESSION AUTHORIZATION;
