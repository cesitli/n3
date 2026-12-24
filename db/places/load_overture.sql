-- =============================================================================
-- Overture işletme CSV'sini core.nodes'a yükler (python -m app.places.etl çıktısı).
--   sudo -u postgres psql -p 5436 -d n3_dev -v csv=/tmp/overture_places.csv -f db/places/load_overture.sql
--
-- - Aynı Overture kimliği (source_ref) varsa günceller, yoksa ekler.
-- - CSV'deki illerde olup bu CSV'de artık bulunmayan kayıtlar arşivlenir (silinmez).
-- - core.place_areas ve core.place_categories (100) yenilenir. Tek işlem: hata olursa hiçbir şey değişmez.
-- - Eski ya da eksik bir CSV rehberi küçültmesin: etkin kayıtların yarısından çoğu arşivlenecekse durur (bilerek
--   yapılıyorsa: -v kucult=1).
-- Gereksinim: 004, 100 ve 101 yüklenmiş olmalı. Olağan yol bu değil, `python -m app.places.load` (dosya oluşmaz).
-- =============================================================================
\set ON_ERROR_STOP on
\if :{?csv}
\else
  \echo 'Kullanım: psql ... -v csv=/tmp/overture_places.csv -f db/places/load_overture.sql'
  \quit
\endif

BEGIN;
SET LOCAL search_path = core, extensions, pg_catalog;

CREATE TEMP TABLE places_csv (
  source_ref text, name text, city text, district text,
  lon double precision, lat double precision, confidence real, attributes jsonb
) ON COMMIT DROP;

\set copy_cmd '\\copy places_csv FROM ' :'csv' ' WITH (FORMAT csv, HEADER true)'
:copy_cmd

\if :{?kucult}
\else
  \set kucult 0
\endif

-- Bekleme tabloları ve tek seferde geçiş (101): elle yükleme de `python -m app.places.load` ile aynı yoldan geçer.
-- Sürüm "csv" yazılır; kendiliğinden yenileme sırası gelince tam rehberi yine kendisi yükler.
SELECT pg_advisory_xact_lock(7301101) \gset kilit_
TRUNCATE places_stage, places_stage_area;
INSERT INTO places_stage SELECT row_number() OVER (), r.* FROM (SELECT DISTINCT ON (source_ref) * FROM places_csv ORDER BY source_ref) r;
INSERT INTO places_stage_area SELECT n, city, district FROM places_stage;
SELECT r ->> 'eklenen' AS eklenen, r ->> 'guncellenen' AS guncellenen, r ->> 'arsivlenen' AS arsivlenen
  FROM places_apply('csv', :'kucult' = '1') r;
TRUNCATE places_stage, places_stage_area;
COMMIT;

SELECT city AS il, sum(n) AS isletme, count(*) AS ilce FROM core.place_areas GROUP BY city ORDER BY 2 DESC LIMIT 15;
