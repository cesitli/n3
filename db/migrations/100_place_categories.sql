-- =============================================================================
-- 100 — Yerel işletme eşlemesi elle yazılmaz: rehberdeki bütün kategoriler ve türün modelle seçilen kategorisi.
--
-- Bugüne kadar rehbere yalnız tohumda adı geçen 63 kategori alınıyordu ve kategorisi yazılmamış türler (otomobil,
-- cep telefonu, konut, konaklama ...) hiç işletme öneremiyordu.
--   1. core.place_categories: rehberde gerçekten bulunan kategoriler ve işletme sayıları. Liste elle yazılmaz;
--      db/places/load_overture.sql her yüklemede yeniler. Model yalnız bu listeden seçebilir.
--   2. core.type_set_places: modelin seçtiği kategorileri (gerekirse işleme göre: kiralamak isteyene kiralayan) türün kaydına yazar (model önerir, çekirdek denetler).
--      Eşlemesi olan türe (tohum, yönetici ya da önceki seçim) dokunmaz.
--   3. İşlem sözlüğü (031) yeniden yüklenir: `side_words` alanı tanınır (işin satan mı arayan mı olduğunu belli eden
--      kökler; eskiden koddaydı).
--
-- Rehber hâlâ eski 63 kategoriyle doluysa sorun değildir: 101'le yapılan ilk tam yükleme, eksik listeden yapılmış seçimleri
-- siler ve yeniden sordurur (README › Yerel işletmeleri doldurma).
-- Çalıştırma (depo kökünden, 099'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/100_place_categories.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql

BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Rehberdeki kategoriler.
CREATE MATERIALIZED VIEW IF NOT EXISTS core.place_categories AS
  SELECT c.key, count(*)::integer AS n
    FROM core.nodes p, LATERAL jsonb_array_elements_text(p.attributes -> 'categories') AS c(key)
   WHERE p.kind = 'provider' AND p.source = 'overture' AND p.status = 'active' AND p.visibility = 'public'
   GROUP BY c.key;
CREATE UNIQUE INDEX IF NOT EXISTS place_categories_key_idx ON core.place_categories (key);
GRANT SELECT ON core.place_categories TO n3_app, n3_worker;

-- 2. Türün işletme kategorileri. p_cats boş olabilir: "bu işi yapan işletme yok" da bir cevaptır, yeniden sorulmaz.
CREATE OR REPLACE FUNCTION core.type_set_places(p_type text, p_cats text[], p_routes jsonb DEFAULT '{}', p_label text DEFAULT NULL)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_label text := nullif(btrim(coalesce(p_label, '')), '');
  v_all   text[] := coalesce(p_cats, '{}');
  v_n     integer;
BEGIN
  IF core.current_owner() IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF jsonb_typeof(p_routes) IS DISTINCT FROM 'object'
     OR EXISTS (SELECT 1 FROM jsonb_each(p_routes) e WHERE e.key !~ '^[a-z][a-z0-9_]{1,39}$' OR jsonb_typeof(e.value -> 'cats') IS DISTINCT FROM 'array'
                                                       OR length(coalesce(e.value ->> 'label', '')) > 40) OR core.has_hidden_chars(p_routes::text) THEN
    RAISE EXCEPTION 'isleme gore kategoriler {islem: {cats, label}} olmali' USING ERRCODE = '22023';
  END IF;
  v_all := v_all || ARRAY(SELECT x FROM jsonb_each(p_routes) e, jsonb_array_elements_text(e.value -> 'cats') x);
  IF cardinality(v_all) > 40 OR EXISTS (
       SELECT 1 FROM unnest(v_all) c WHERE NOT EXISTS (SELECT 1 FROM core.place_categories k WHERE k.key = c)) THEN
    RAISE EXCEPTION 'kategori rehberde yok' USING ERRCODE = '22023';
  END IF;
  IF v_label IS NOT NULL AND (length(v_label) > 40 OR core.has_hidden_chars(v_label)) THEN
    RAISE EXCEPTION 'gecersiz ad' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes t
     SET attributes = CASE WHEN v_label IS NULL OR cardinality(coalesce(p_cats, '{}')) = 0 THEN '{}'::jsonb
                           ELSE jsonb_build_object('search_label', v_label) END
                      || t.attributes
                      || jsonb_build_object('overture', jsonb_build_object('cats', to_jsonb(coalesce(p_cats, '{}')), 'by', 'model')
                                                     || CASE WHEN p_routes = '{}' THEN '{}'::jsonb ELSE jsonb_build_object('routes', p_routes) END)
   WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = p_type AND t.status = 'active'
     AND NOT t.attributes ? 'overture';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n > 0;
END $$;
REVOKE ALL ON FUNCTION core.type_set_places(text, text[], jsonb, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_set_places(text, text[], jsonb, text) TO n3_app;

COMMIT;
