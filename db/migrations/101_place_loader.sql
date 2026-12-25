-- =============================================================================
-- 101 — İşletme rehberi dosyasız yüklenir ve kendini yeniler (004 ve 100'ün devamı).
--
-- `python -m app.places.load` Overture'ın yeni sürümünü okurken satırları doğrudan buradaki bekleme tablosuna yazar;
-- sunucuda CSV ya da başka ara dosya oluşmaz. Hepsi gelince core.places_apply tek işlemde rehbere geçirir: o ana kadar
-- eski rehber kullanımdadır, yarıda kalırsa hiçbir şey değişmez.
--   1. Bekleme tabloları UNLOGGED: WAL yazmaz, yükleme sonunda boşaltılır. Uygulama rolleri göremez.
--   2. core.places_apply: güncelle, ekle, artık olmayanı arşivle. Etkin kayıtların yarısından çoğu arşivlenecekse durur.
--      Yüklenen sürüm veri kaynağı düğümüne yazılır; görev bir sonraki sefer buna bakar.
--      Kategori listesi ilk kez en az iki katına çıktıysa türlerin modelle seçilmiş kategorileri yeniden seçilir (100);
--      "uyan işletme yok" denmiş türler her yeni sürümde yeniden sorulur. Elle yazılmış eşlemeye dokunulmaz.
--   3. Yetki tek dar rolde: n3_places (giriş: db/roles/create_places_login.sql, uygulamada N3_PLACES_DATABASE_URL).
-- db/places/load_overture.sql (elle, CSV'den) aynı fonksiyonu kullanır.
--
-- Çalıştırma (100'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/101_place_loader.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_places') THEN
    CREATE ROLE n3_places NOLOGIN NOBYPASSRLS;
  END IF;
END $$;
GRANT USAGE ON SCHEMA core, extensions TO n3_places;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Bekleme tabloları. places_stage: kaynaktan gelen satır; places_stage_area: kesinleşen il/ilçe (yoksa satır alınmaz).
CREATE UNLOGGED TABLE IF NOT EXISTS core.places_stage (
  n bigint PRIMARY KEY, source_ref text, name text, city text, district text,
  lon double precision, lat double precision, confidence real, attributes jsonb);
CREATE UNLOGGED TABLE IF NOT EXISTS core.places_stage_area (n bigint, city text, district text);
REVOKE ALL ON core.places_stage, core.places_stage_area FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT, INSERT, TRUNCATE ON core.places_stage, core.places_stage_area TO n3_places;

-- Rehberde şu an hangi sürüm var?
CREATE OR REPLACE FUNCTION core.places_loaded()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(attributes -> 'loaded', '{}') FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places'
$$;

-- 2. Bekleyen rehberi kullanıma al.
CREATE OR REPLACE FUNCTION core.places_apply(p_release text, p_shrink boolean DEFAULT false)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET work_mem = '128MB' AS $$
DECLARE
  v_src   uuid;
  v_new   bigint;
  v_upd   bigint;
  v_now   bigint;
  v_gone  bigint;
  v_cats  bigint;
  v_asked bigint;
  v_out   jsonb;
BEGIN
  IF p_release IS NULL OR length(p_release) NOT BETWEEN 1 AND 60 OR core.has_hidden_chars(p_release) THEN
    RAISE EXCEPTION 'gecersiz surum' USING ERRCODE = '22023';
  END IF;
  SELECT id INTO STRICT v_src FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places' FOR UPDATE;
  ANALYZE core.places_stage;
  ANALYZE core.places_stage_area;

  SELECT count(*), count(*) FILTER (WHERE s.source_ref IS NULL) INTO v_now, v_gone
    FROM core.nodes p
    LEFT JOIN (SELECT DISTINCT s.source_ref FROM core.places_stage s JOIN core.places_stage_area a USING (n)) s
           ON s.source_ref = p.source_ref
   WHERE p.source = 'overture' AND p.kind = 'provider' AND p.status = 'active'
     AND p.city IN (SELECT DISTINCT city FROM core.places_stage_area);
  IF NOT coalesce(p_shrink, false) AND v_gone > 1000 AND v_gone * 2 > v_now THEN
    RAISE EXCEPTION 'rehberdeki % isletmenin % tanesi bu veride yok: eski ya da eksik olabilir, hicbir sey degismedi', v_now, v_gone;
  END IF;

  WITH up AS (
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, source_confidence,
                            city, district, geom, attributes)
    SELECT v_src, 'provider', s.name, 'public', 'active', 'overture', s.source_ref,
           least(greatest(s.confidence, 0), 1), a.city, nullif(a.district, ''),
           ST_SetSRID(ST_MakePoint(s.lon, s.lat), 4326)::geography, s.attributes
      FROM core.places_stage s JOIN core.places_stage_area a USING (n)
     WHERE s.source_ref IS NOT NULL AND length(s.name) BETWEEN 1 AND 300
       AND NOT core.has_hidden_chars(s.name)
       AND jsonb_typeof(s.attributes) = 'object'
    ON CONFLICT (source, source_ref) WHERE source_ref IS NOT NULL DO UPDATE
       SET name = EXCLUDED.name, status = 'active', visibility = 'public',
           source_confidence = EXCLUDED.source_confidence, city = EXCLUDED.city, district = EXCLUDED.district,
           geom = EXCLUDED.geom, attributes = EXCLUDED.attributes
     WHERE core.nodes.owner_id = EXCLUDED.owner_id AND core.nodes.kind = 'provider'
    RETURNING (xmax = 0) AS inserted
  )
  SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) INTO v_new, v_upd FROM up;
  IF v_new + v_upd = 0 THEN
    RAISE EXCEPTION 'yuklenecek isletme yok, hicbir sey degismedi';
  END IF;

  UPDATE core.nodes p SET status = 'archived'
   WHERE p.source = 'overture' AND p.kind = 'provider' AND p.status = 'active' AND p.owner_id = v_src
     AND p.city IN (SELECT DISTINCT city FROM core.places_stage_area)
     AND NOT EXISTS (SELECT 1 FROM core.places_stage s JOIN core.places_stage_area a USING (n) WHERE s.source_ref = p.source_ref);
  GET DIAGNOSTICS v_gone = ROW_COUNT;

  SELECT count(*) INTO v_cats FROM core.place_categories;
  -- Yenilenen görünüm işlem bitene kadar okunamaz; sık okunan place_areas sona kalır, bekleme kısalır.
  REFRESH MATERIALIZED VIEW core.place_categories;
  IF to_regclass('core.place_pages') IS NOT NULL THEN   -- 110: site haritasındaki ilçe sayfaları
    REFRESH MATERIALIZED VIEW core.place_pages;
  END IF;
  REFRESH MATERIALIZED VIEW core.place_areas;

  UPDATE core.nodes t SET attributes = t.attributes - 'overture' - 'search_label'
   WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.attributes #>> '{overture,by}' = 'model'
     AND (v_cats * 2 <= (SELECT count(*) FROM core.place_categories)
          OR (t.attributes #> '{overture,cats}' = '[]' AND NOT (t.attributes -> 'overture') ? 'routes'));
  GET DIAGNOSTICS v_asked = ROW_COUNT;

  v_out := jsonb_build_object('release', p_release, 'at', now(), 'eklenen', v_new, 'guncellenen', v_upd,
                              'arsivlenen', v_gone, 'yeniden_sorulacak_tur', v_asked);
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('loaded', v_out) WHERE id = v_src;
  RETURN v_out;
END $$;

REVOKE ALL ON FUNCTION core.places_loaded(), core.places_apply(text, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.places_loaded(), core.places_apply(text, boolean) TO n3_places;
COMMIT;
