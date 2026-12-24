-- Rehber yukleyicinin giris rolu (n3_places uyesi; superuser DEGIL). Yalniz bekleme tablolarina yazar ve
-- core.places_apply / core.places_loaded cagirir (101); baska hicbir tabloyu goremez. N3_PLACES_DATABASE_URL.
-- Sifre depoya yazilmaz; komut satirindan verilir:
--   sudo -u postgres psql -p 5436 -d n3_dev -v places_password='GUCLU_SIFRE' -f db/roles/create_places_login.sql
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE n3_guide LOGIN PASSWORD %L IN ROLE n3_places', :'places_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_guide') \gexec
SELECT format('ALTER ROLE n3_guide PASSWORD %L', :'places_password') \gexec
ALTER ROLE n3_guide SET search_path = core, extensions, pg_catalog;
