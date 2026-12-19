-- 030 sonuc kaydi testi: deneme veritabaninda, 030 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/030_outcomes_test.sql
-- Sabit kimlikli deneme kayitlari ekler; gercek veritabaninda calistirma. Tekrar calistirilabilir.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
DELETE FROM core.nodes WHERE id IN ('00000000-0000-0000-0000-0000000030a1', '00000000-0000-0000-0000-0000000030b1');
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000030a1','00000000-0000-0000-0000-0000000030a1','person','Talep Sahibi','private','active','user'),
 ('00000000-0000-0000-0000-0000000030b1','00000000-0000-0000-0000-0000000030b1','person','Baska Kullanici','private','active','user');
-- esnaf dugumu + magic link + gelen iki teklif (biri dogrulanmamis, biri dogrulanmis)
INSERT INTO core.nodes (id, owner_id, kind, name, source) VALUES
 ('00000000-0000-0000-0000-0000000030e1','00000000-0000-0000-0000-0000000030a1','provider_contact','Ahmet Usta','contact_pick');
INSERT INTO core.intents (id, owner_id, kind, goal_summary, ttl_expires_at, state) VALUES
 ('00000000-0000-0000-0000-0000000030c1','00000000-0000-0000-0000-0000000030a1','get_service','Kombi tamiri', now() + interval '1 day','awaiting_external'),
 ('00000000-0000-0000-0000-0000000030c2','00000000-0000-0000-0000-0000000030a1','get_service','Boya', now() + interval '1 day','active'),
 ('00000000-0000-0000-0000-0000000030c3','00000000-0000-0000-0000-0000000030a1','sell_asset','Bisiklet', now() + interval '1 day','active');
INSERT INTO core.auth_tokens (id, owner_id, token_hash, token_type, intent_id, expires_at, meta) VALUES
 ('00000000-0000-0000-0000-0000000030d1','00000000-0000-0000-0000-0000000030a1', sha256('030-test-1'), 'magic_link',
  '00000000-0000-0000-0000-0000000030c1', now() + interval '1 day', '{"provider_node_id":"00000000-0000-0000-0000-0000000030e1"}'),
 ('00000000-0000-0000-0000-0000000030d2','00000000-0000-0000-0000-0000000030a1', sha256('030-test-2'), 'magic_link',
  '00000000-0000-0000-0000-0000000030c1', now() + interval '1 day', '{"provider_node_id":"00000000-0000-0000-0000-0000000030e1"}');
INSERT INTO core.events (id, owner_id, intent_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id) VALUES
 ('00000000-0000-0000-0000-0000000030f1','00000000-0000-0000-0000-0000000030a1','00000000-0000-0000-0000-0000000030c1',
  'provider','magic_link','inbound','quote_submitted','{"answers":{"price":{"value":1500},"when":{"value":"today"}}}', false,
  '00000000-0000-0000-0000-0000000030d1'),
 ('00000000-0000-0000-0000-0000000030f2','00000000-0000-0000-0000-0000000030a1','00000000-0000-0000-0000-0000000030c2',
  'provider','magic_link','inbound','quote_submitted','{"answers":{"price":{"value":900}}}', true, NULL);
-- arsivli deneme sonuc turu
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'outcome', 'test_arsiv', 'public', 'archived', 'seed',
        '{"label":"Arsiv","state":"closed","matched":false,"on_platform":false,"order":99}')
ON CONFLICT DO NOTHING;
RESET ROLE;

-- bicim kurali
DO $$ BEGIN PERFORM core.outcome_check('x', '{"label":"a","state":"closed","matched":true,"on_platform":true,"order":1}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: kisa anahtar reddedilir'; END $$;
DO $$ BEGIN PERFORM core.outcome_check('abc', '{"label":"a","state":"done","matched":true,"on_platform":true,"order":1}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen durum reddedilir'; END $$;
DO $$ BEGIN PERFORM core.outcome_check('abc', '{"label":"a","state":"cancelled","matched":true,"on_platform":false,"order":1}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: vazgecilen is eslesme sayilmaz'; END $$;
DO $$ BEGIN PERFORM core.outcome_check('abc', '{"label":"a","state":"closed","matched":true,"on_platform":true,"needs":"odeme","order":1}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen gereksinim reddedilir'; END $$;
DO $$ BEGIN
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND status = 'active') < 5 THEN
    RAISE EXCEPTION 'FAIL tohum'; END IF;
  RAISE NOTICE 'ok: tohum sonuc turleri yuklu';
END $$;

SET ROLE n3_app;
-- baskasi bu isi kapatamaz (RLS)
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000030b1',true) \g /dev/null
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'gave_up', '{}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN no_data_found THEN RAISE NOTICE 'ok: baskasinin isi kapatilamaz'; END $$;
COMMIT;

BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000030a1',true) \g /dev/null
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'yok_boyle', '{}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen sonuc reddedilir'; END $$;
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'test_arsiv', '{}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: arsivli sonuc secilemez'; END $$;
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'quote_selected', '{}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: teklif sonucu teklifsiz yazilamaz'; END $$;
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'quote_selected',
                                      '{"quote_event_id":"00000000-0000-0000-0000-0000000030f2"}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: baska isin teklifi secilemez'; END $$;
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'quote_selected',
                                      '{"quote_event_id":"00000000-0000-0000-0000-0000000030f1"}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: dogrulanmamis teklif uyari onayi olmadan secilemez'; END $$;
DO $$
DECLARE r jsonb;
BEGIN
  r := core.close_intent('00000000-0000-0000-0000-0000000030c1', 'quote_selected',
                         '{"quote_event_id":"00000000-0000-0000-0000-0000000030f1","ack_unverified":true,"price":1}');
  IF r ->> 'outcome' <> 'quote_selected' OR (r ->> 'matched')::boolean IS NOT TRUE
     OR (r #>> '{quote,price}')::numeric <> 1500 OR r #>> '{quote,provider}' <> 'Ahmet Usta'
     OR (r #>> '{quote,verified}')::boolean OR r ->> 'declared_by' <> 'requester' THEN
    RAISE EXCEPTION 'FAIL sonuc %', r;
  END IF;
  RAISE NOTICE 'ok: teklif secimi: esnaf ve tutar teklif kaydindan (istemcinin tutari yok sayilir)';
  IF (SELECT state FROM core.intents WHERE id = '00000000-0000-0000-0000-0000000030c1') <> 'closed'
     OR (SELECT closed_at FROM core.intents WHERE id = '00000000-0000-0000-0000-0000000030c1') IS NULL
     OR (SELECT result ->> 'outcome' FROM core.intents WHERE id = '00000000-0000-0000-0000-0000000030c1') <> 'quote_selected' THEN
    RAISE EXCEPTION 'FAIL niyet';
  END IF;
  IF EXISTS (SELECT 1 FROM core.auth_tokens WHERE intent_id = '00000000-0000-0000-0000-0000000030c1' AND revoked_at IS NULL) THEN
    RAISE EXCEPTION 'FAIL baglanti';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.events WHERE intent_id = '00000000-0000-0000-0000-0000000030c1' AND kind = 'intent_closed'
                   AND payload ->> 'outcome' = 'quote_selected') THEN
    RAISE EXCEPTION 'FAIL olay';
  END IF;
  RAISE NOTICE 'ok: is kapandi, sonuc yazildi, baglantilar iptal, olay kaydi var';
END $$;
DO $$ BEGIN PERFORM core.close_intent('00000000-0000-0000-0000-0000000030c1', 'gave_up', '{}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN object_not_in_prerequisite_state THEN RAISE NOTICE 'ok: kapanmis is yeniden kapatilamaz'; END $$;
DO $$
DECLARE r jsonb;
BEGIN
  r := core.close_intent('00000000-0000-0000-0000-0000000030c2', 'quote_selected',
                         '{"quote_event_id":"00000000-0000-0000-0000-0000000030f2"}');
  IF (r #>> '{quote,verified}')::boolean IS NOT TRUE OR (r #>> '{quote,price}')::numeric <> 900 THEN RAISE EXCEPTION 'FAIL %', r; END IF;
  RAISE NOTICE 'ok: dogrulanmis teklif uyari onayi istemez';
  r := core.close_intent('00000000-0000-0000-0000-0000000030c3', 'gave_up', '{}');
  IF (SELECT state FROM core.intents WHERE id = '00000000-0000-0000-0000-0000000030c3') <> 'cancelled'
     OR (r ->> 'matched')::boolean THEN RAISE EXCEPTION 'FAIL vazgecti'; END IF;
  RAISE NOTICE 'ok: vazgecildi: cancelled, eslesme yok';
END $$;
COMMIT;
RESET ROLE;

-- temizlik (tekrar calistirilabilir)
SET ROLE n3_admin;
DELETE FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND name = 'test_arsiv';
RESET ROLE;
