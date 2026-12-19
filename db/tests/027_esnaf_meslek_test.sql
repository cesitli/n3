-- 027 esnaf meslek kollari testi: deneme veritabaninda, 027 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/027_esnaf_meslek_test.sql
-- Yasam dongusu denemesi ayri bir scheme ('test_meslek') ile ROLLBACK icinde calisir; veri birakmaz.
\set ON_ERROR_STOP on
SET ROLE n3_admin;
INSERT INTO core.nodes (id, owner_id, kind, name, visibility, status, source) VALUES
 ('00000000-0000-0000-0000-0000000027c1','00000000-0000-0000-0000-0000000027c1','person','Kullanici','private','active','user')
ON CONFLICT DO NOTHING;
RESET ROLE;

-- tohum yuklu: 11 sektor, 184 meslek kolu, 1534 NACE kodu; her meslek kolunun ust sektoru var
DO $$ BEGIN
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'sector' AND status = 'active'
        AND attributes ->> 'scheme' = 'esnaf_meslek') <> 11 THEN RAISE EXCEPTION 'FAIL sektor'; END IF;
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND status = 'active'
        AND attributes ->> 'scheme' = 'esnaf_meslek') <> 184 THEN RAISE EXCEPTION 'FAIL meslek'; END IF;
  IF (SELECT count(*) FROM core.nodes o, jsonb_object_keys(o.attributes -> 'nace') k
       WHERE o.owner_id IS NULL AND o.kind = 'occupation' AND o.attributes ->> 'scheme' = 'esnaf_meslek') <> 1534
  THEN RAISE EXCEPTION 'FAIL nace'; END IF;
  IF EXISTS (SELECT 1 FROM core.nodes o WHERE o.owner_id IS NULL AND o.kind = 'occupation'
               AND NOT EXISTS (SELECT 1 FROM core.nodes s WHERE s.owner_id IS NULL AND s.kind = 'sector'
                                  AND s.name = o.attributes #>> '{parents,0}'))
  THEN RAISE EXCEPTION 'FAIL ust'; END IF;
  IF (SELECT attributes ->> 'label' FROM core.nodes WHERE owner_id IS NULL AND kind = 'sector' AND name = 'esnaf_k')
     <> 'Yapı sanatları' THEN RAISE EXCEPTION 'FAIL ad'; END IF;
  RAISE NOTICE 'ok: tohum yuklu (11 sektor, 184 meslek kolu, 1534 NACE)';
END $$;

-- bicim kurali
DO $$ BEGIN PERFORM core.occupation_check('type', 'esnaf_x', '{"label":"a","code":"X","scheme":"s1"}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bilinmeyen tur reddedilir'; END $$;
DO $$ BEGIN PERFORM core.occupation_check('sector', 'esnaf_x', '{"label":"","code":"X","scheme":"s1"}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bos ad reddedilir'; END $$;
DO $$ BEGIN PERFORM core.occupation_check('occupation', 'esnaf_x01',
  '{"label":"a","code":"X.01","scheme":"s1","parents":["esnaf_x"],"nace":{"47.79":"eksik kod"}}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: NACE kodu 6 haneli olmali'; END $$;
DO $$ BEGIN PERFORM core.occupation_check('occupation', 'esnaf_x01',
  '{"label":"a","code":"X.01","scheme":"s1","nace":{}}');
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: ust sektor zorunlu'; END $$;
DO $$ BEGIN PERFORM core.occupation_check('sector', 'esnaf_x', jsonb_build_object('label', 'a' || chr(8203), 'code', 'X', 'scheme', 's1'));
  RAISE EXCEPTION 'FAIL'; EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: gorunmez karakter reddedilir'; END $$;

-- uygulama: okur, NACE ile arar; yazamaz, tohum yukleyemez
SET ROLE n3_app;
BEGIN; SELECT set_config('app.owner_id','00000000-0000-0000-0000-0000000027c1',true) \g /dev/null
DO $$ BEGIN
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind IN ('sector','occupation')) <> 195 THEN
    RAISE EXCEPTION 'FAIL gorunurluk'; END IF;
  IF (SELECT key FROM core.occupations_for_nace('47.91.14')) <> 'esnaf_c13' THEN RAISE EXCEPTION 'FAIL tam kod'; END IF;
  IF (SELECT count(DISTINCT key) FROM core.occupations_for_nace('95.29')) < 5 THEN RAISE EXCEPTION 'FAIL onek'; END IF;
  IF EXISTS (SELECT 1 FROM core.occupations_for_nace('47.79.04') WHERE sector_label IS NULL) THEN RAISE EXCEPTION 'FAIL sektor adi'; END IF;
  RAISE NOTICE 'ok: uygulama meslek kollarini okur ve NACE ile arar';
END $$;
DO $$ BEGIN PERFORM * FROM core.occupations_for_nace('47-79'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: bozuk NACE kodu reddedilir'; END $$;
DO $$ BEGIN UPDATE core.nodes SET attributes = '{}' WHERE owner_id IS NULL AND kind = 'occupation';
  IF FOUND THEN RAISE EXCEPTION 'FAIL'; END IF; RAISE NOTICE 'ok: uygulama sozlugu degistiremez'; END $$;
DO $$ BEGIN PERFORM core.occupation_seed('test_meslek', '{"source":{"version":"x"},"sectors":[]}'); RAISE EXCEPTION 'FAIL';
EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'ok: uygulama tohum yukleyemez'; END $$;
COMMIT;
RESET ROLE;

-- yasam dongusu: ekle -> degistir + dus -> geri gel; elle arsivlenen kapali kalir; anahtar cakismasi
BEGIN;
SET LOCAL ROLE n3_admin;
DO $$
DECLARE r record;
BEGIN
  SELECT * INTO r FROM core.occupation_seed('test_meslek', '{"source":{"version":"v1"},
    "sectors":[{"key":"tm_a","code":"A","label":"Deneme"}],
    "occupations":[{"key":"tm_a01","code":"A.01","label":"Bir","parents":["tm_a"],"nace":{"01.11.01":"x"}},
                   {"key":"tm_a02","code":"A.02","label":"Iki","parents":["tm_a"],"nace":{"01.11.02":"y"}}]}');
  IF (r.added, r.updated, r.archived) <> (3, 0, 0) THEN RAISE EXCEPTION 'FAIL v1 %', r; END IF;

  SELECT * INTO r FROM core.occupation_seed('test_meslek', '{"source":{"version":"v2"},
    "sectors":[{"key":"tm_a","code":"A","label":"Deneme"}],
    "occupations":[{"key":"tm_a01","code":"A.01","label":"Bir (yeni ad)","parents":["tm_a"],"nace":{"01.11.01":"x"}}]}');
  IF (r.added, r.updated, r.archived) <> (0, 2, 1) THEN RAISE EXCEPTION 'FAIL v2 %', r; END IF;
  IF (SELECT status FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND name = 'tm_a02') <> 'archived'
  THEN RAISE EXCEPTION 'FAIL dusen'; END IF;
  IF (SELECT count(*) FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND status = 'active'
        AND attributes ->> 'scheme' = 'esnaf_meslek') <> 184 THEN RAISE EXCEPTION 'FAIL baska scheme etkilendi'; END IF;
  RAISE NOTICE 'ok: degisen guncellenir, dusen arsivlenir, baska scheme etkilenmez';

  UPDATE core.nodes SET status = 'archived' WHERE owner_id IS NULL AND kind = 'occupation' AND name = 'tm_a01';
  SELECT * INTO r FROM core.occupation_seed('test_meslek', '{"source":{"version":"v3"},
    "sectors":[{"key":"tm_a","code":"A","label":"Deneme"}],
    "occupations":[{"key":"tm_a01","code":"A.01","label":"Bir (yeni ad)","parents":["tm_a"],"nace":{"01.11.01":"x"}},
                   {"key":"tm_a02","code":"A.02","label":"Iki","parents":["tm_a"],"nace":{"01.11.02":"y"}}]}');
  IF (SELECT status FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND name = 'tm_a02') <> 'active'
     OR (SELECT attributes ? 'dropped_in' FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND name = 'tm_a02')
  THEN RAISE EXCEPTION 'FAIL geri gelen'; END IF;
  IF (SELECT status FROM core.nodes WHERE owner_id IS NULL AND kind = 'occupation' AND name = 'tm_a01') <> 'archived'
  THEN RAISE EXCEPTION 'FAIL elle arsivlenen acildi'; END IF;
  RAISE NOTICE 'ok: geri gelen yeniden acilir, elle arsivlenen kapali kalir';

  BEGIN
    PERFORM core.occupation_seed('test_meslek', '{"source":{"version":"v4"},
      "sectors":[{"key":"esnaf_a","code":"A","label":"Cakisma"}]}');
    RAISE EXCEPTION 'FAIL cakisma';
  EXCEPTION WHEN unique_violation THEN RAISE NOTICE 'ok: baska scheme''in anahtari kullanilamaz';
  END;
  BEGIN
    PERFORM core.occupation_seed('test_meslek', '{"source":{"version":"v5"},
      "occupations":[{"key":"tm_b01","code":"B.01","label":"Yetim","parents":["tm_b"],"nace":{"01.11.03":"z"}}]}');
    RAISE EXCEPTION 'FAIL ust';
  EXCEPTION WHEN invalid_parameter_value THEN RAISE NOTICE 'ok: ust sektoru belgede olmayan reddedilir';
  END;
END $$;
ROLLBACK;
