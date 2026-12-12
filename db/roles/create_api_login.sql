-- Uygulamanin baglanacagi giris rolu (n3_app uyesi; superuser DEGIL, RLS'e tabidir).
-- Sifre depoya yazilmaz; komut satirindan verilir:
--   sudo -u postgres psql -p 5436 -d n3_dev -v api_password='GUCLU_SIFRE' -f db/roles/create_api_login.sql
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE n3_api LOGIN PASSWORD %L IN ROLE n3_app', :'api_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_api') \gexec
SELECT format('ALTER ROLE n3_api PASSWORD %L', :'api_password') \gexec
ALTER ROLE n3_api SET search_path = core, extensions, pg_catalog;
