-- =============================================================================
-- Overture işletme CSV'sini core.nodes'a yükler (python -m app.places.etl çıktısı).
--   sudo -u postgres psql -p 5436 -d n3_dev -v csv=/tmp/overture_places.csv -f db/places/load_overture.sql
--
-- - Aynı Overture kimliği (source_ref) varsa günceller, yoksa ekler.
-- - CSV'deki illerde olup bu CSV'de artık bulunmayan kayıtlar arşivlenir (silinmez).
-- - core.place_areas ve core.place_categories (100) yenilenir. Tek işlem: hata olursa hiçbir şey değişmez.
-- - Eski ya da eksik bir CSV rehberi küçültmesin: etkin kayıtların yarısından çoğu arşivlenecekse durur (bilerek
--   yapılıyorsa: -v kucult=1).
-- Gereksinim: 004_places.sql yüklenmiş olmalı.
-- =============================================================================
\set ON_ERROR_STOP on
\if :{?csv}
\else
  \echo 'Kullanım: psql ... -v csv=/tmp/overture_places.csv -f db/places/load_overture.sql'
  \quit
\endif

BEGIN;
SET LOCAL search_path = core, extensions, pg_catalog;

CREATE TEMP TABLE places_stage (
  source_ref text, name text, city text, district text,
  lon double precision, lat double precision, confidence real, attributes jsonb
) ON COMMIT DROP;

\set copy_cmd '\\copy places_stage FROM ' :'csv' ' WITH (FORMAT csv, HEADER true)'
:copy_cmd

\if :{?kucult}
\else
DO $$
DECLARE
  v_now  bigint;
  v_gone bigint;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE s.source_ref IS NULL)
    INTO v_now, v_gone
    FROM core.nodes n
    LEFT JOIN (SELECT DISTINCT source_ref FROM places_stage) s ON s.source_ref = n.source_ref
   WHERE n.source = 'overture' AND n.kind = 'provider' AND n.status = 'active'
     AND n.city IN (SELECT DISTINCT city FROM places_stage);
  IF v_gone > 1000 AND v_gone * 2 > v_now THEN
    RAISE EXCEPTION 'rehberdeki % isletmenin % tanesi bu CSV''de yok: eski ya da eksik dosya olabilir, hicbir sey degismedi', v_now, v_gone;
  END IF;
END $$;
\endif

SELECT id AS source_node FROM core.nodes
 WHERE owner_id IS NULL AND kind = 'data_source' AND name = 'overture_places' \gset

WITH up AS (
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, source_confidence,
                          city, district, geom, attributes)
  SELECT DISTINCT ON (s.source_ref)
         :'source_node'::uuid, 'provider', s.name, 'public', 'active', 'overture', s.source_ref,
         least(greatest(s.confidence, 0), 1), s.city, nullif(s.district, ''),
         ST_SetSRID(ST_MakePoint(s.lon, s.lat), 4326)::geography, s.attributes
    FROM places_stage s
   WHERE s.source_ref IS NOT NULL AND length(s.name) BETWEEN 1 AND 300
     AND NOT core.has_hidden_chars(s.name)
     AND jsonb_typeof(s.attributes) = 'object'
   ORDER BY s.source_ref
  ON CONFLICT (source, source_ref) WHERE source_ref IS NOT NULL DO UPDATE
     SET name = EXCLUDED.name, status = 'active', visibility = 'public',
         source_confidence = EXCLUDED.source_confidence, city = EXCLUDED.city, district = EXCLUDED.district,
         geom = EXCLUDED.geom, attributes = EXCLUDED.attributes
   WHERE core.nodes.owner_id = EXCLUDED.owner_id AND core.nodes.kind = 'provider'
  RETURNING (xmax = 0) AS inserted
)
SELECT count(*) FILTER (WHERE inserted) AS eklenen, count(*) FILTER (WHERE NOT inserted) AS guncellenen FROM up;

WITH gone AS (
  UPDATE core.nodes n SET status = 'archived'
   WHERE n.source = 'overture' AND n.kind = 'provider' AND n.status = 'active'
     AND n.owner_id = :'source_node'::uuid
     AND n.city IN (SELECT DISTINCT city FROM places_stage)
     AND NOT EXISTS (SELECT 1 FROM places_stage s WHERE s.source_ref = n.source_ref)
  RETURNING 1
)
SELECT count(*) AS arsivlenen FROM gone;

REFRESH MATERIALIZED VIEW core.place_areas;
SELECT to_regclass('core.place_categories') IS NOT NULL AS kategoriler \gset
\if :kategoriler
  REFRESH MATERIALIZED VIEW core.place_categories;
\endif
COMMIT;

SELECT city AS il, sum(n) AS isletme, count(*) AS ilce FROM core.place_areas GROUP BY city ORDER BY 2 DESC LIMIT 15;
