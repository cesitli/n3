-- 078 testi: deneme veritabaninda, 078 kurulduktan sonra, SUPERUSER ile:
--   psql -d n3_test -f db/tests/078_action_words_test.sql
-- Yalniz okur. Tekrar calistirilabilir.
\set ON_ERROR_STOP on
SET search_path = core, extensions, pg_catalog;
DO $$
DECLARE
  v_ok  jsonb := '{"label":"a","side":"demand","entry":["chat"],"flow":"quote","hint":"deneme tanimi","risk":"normal",
                   "steps":[{"id":"a1","primitive":"advance","confirm":"self"}]}';
  v_bad jsonb;
BEGIN
  PERFORM core.action_check('abc', v_ok || '{"choice":"Deneme","words":["dene"],"weak_words":["bir"]}');
  RAISE NOTICE 'ok: choice, words ve weak_words taninir';
  FOREACH v_bad IN ARRAY ARRAY['{"words":[]}', '{"words":["x"]}', '{"words":"dene"}', '{"weak_words":[1]}',
                               '{"choice":""}', '{"choice":5}']::jsonb[] LOOP
    BEGIN
      PERFORM core.action_check('abc', v_ok || v_bad);
      RAISE EXCEPTION 'FAIL: % kabul edildi', v_bad;
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;
  END LOOP;
  RAISE NOTICE 'ok: bicimi bozuk kok ve metin reddedilir';
  IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND source = 'seed'
              AND attributes -> 'entry' ? 'chat' AND NOT attributes ? 'words') THEN
    RAISE EXCEPTION 'FAIL: sohbetten acilan tohum islemin koku yok';
  END IF;
  RAISE NOTICE 'ok: sohbetten acilan her tohum islem cumleden bulunabilir';
END $$;
