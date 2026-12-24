-- =============================================================================
-- 102 — Her işin karşı tarafı: işletme önerisi türe değil, formüle bakar (rol × tür × işlem × konu).
--
-- 100'de model yalnız TÜRÜN işletmelerini seçiyordu: türü olmayan işe, satan ya da ilan veren kişiye ve plan yapana
-- hiç işletme önerilmiyordu; geniş türe düşen iş de yanlış işletme görüyordu (telefon tamiri -> tadilat ustası).
--   1. core.counterparts: "bu işi bitirmek için kime gidilir" sorusunun cevabı. Anahtar, işin kısa tarifinin özetidir
--      (sha256): tarif saklanmaz, kimin sorduğu yazılmaz. Aynı tarif herkes için bir kez sorulur.
--        cats     rehberdeki kategoriler (boş: "uyan işletme yok" da cevaptır)
--        near     yakında onlardan yoksa bakılan yaygın kategoriler: yalnız adında words geçen işletme sayılır
--        words    işletme adında geçerse öne alınan kökler
--        names    kategorinin görünen adı ({kategori: ad}); label hepsinin ortak adı
--        by_type  türün kendi eşlemesi (tohum, 100) bu işe uyuyor: o kullanılır
--   2. core.counterpart_set: modelin seçimini yazar; çekirdek yalnız rehberde bulunan kategoriyi kabul eder.
--
-- Çalıştırma (depo kökünden, 101'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/102_counterparts.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.counterparts (
  key        text PRIMARY KEY CHECK (key ~ '^[0-9a-f]{64}$'),
  cats       text[] NOT NULL DEFAULT '{}' CHECK (cardinality(cats) <= 6),
  near       text[] NOT NULL DEFAULT '{}' CHECK (cardinality(near) <= 6),
  words      text[] NOT NULL DEFAULT '{}' CHECK (cardinality(words) <= 6),
  label      text CHECK (length(label) BETWEEN 2 AND 40),
  names      jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(names) = 'object'),
  by_type    boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.counterparts ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.counterparts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS counterparts_select ON core.counterparts;
CREATE POLICY counterparts_select ON core.counterparts FOR SELECT TO n3_app USING (true);   -- kişiye ait bilgi yok
DROP POLICY IF EXISTS counterparts_write ON core.counterparts;
CREATE POLICY counterparts_write ON core.counterparts FOR ALL TO n3_admin USING (true) WITH CHECK (true);
GRANT SELECT ON core.counterparts TO n3_app;   -- yazma yalnız aşağıdaki işlevle

CREATE OR REPLACE FUNCTION core.counterpart_set(p_key text, p_cats text[], p_near text[], p_words text[], p_label text, p_names jsonb, p_by_type boolean)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_label text := nullif(btrim(coalesce(p_label, '')), '');
  v_n     integer;
BEGIN
  IF core.current_owner() IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(p_cats || p_near) c WHERE NOT EXISTS (SELECT 1 FROM core.place_categories k WHERE k.key = c)) THEN
    RAISE EXCEPTION 'kategori rehberde yok' USING ERRCODE = '22023';
  END IF;
  IF core.has_hidden_chars(coalesce(v_label, '') || array_to_string(coalesce(p_words, '{}'), ' ') || coalesce(p_names, '{}')::text)
     OR EXISTS (SELECT 1 FROM unnest(p_words) w WHERE length(w) NOT BETWEEN 3 AND 30)
     OR EXISTS (SELECT 1 FROM jsonb_each_text(p_names) n WHERE length(n.value) NOT BETWEEN 2 AND 40 OR NOT n.key = ANY (p_cats || p_near)) THEN
    RAISE EXCEPTION 'gecersiz ad' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.counterparts (key, cats, near, words, label, names, by_type)
  VALUES (p_key, coalesce(p_cats, '{}'), coalesce(p_near, '{}'), coalesce(p_words, '{}'), v_label, coalesce(p_names, '{}'), coalesce(p_by_type, false))
  ON CONFLICT (key) DO NOTHING;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n > 0;
END $$;
REVOKE ALL ON FUNCTION core.counterpart_set(text, text[], text[], text[], text, jsonb, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.counterpart_set(text, text[], text[], text[], text, jsonb, boolean) TO n3_app;

COMMIT;
