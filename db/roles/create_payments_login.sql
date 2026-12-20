-- Odeme bildirimi giris rolu (n3_payments uyesi; superuser DEGIL, RLS'e tabidir). Yalniz odeme sonucu,
-- karta iade sonucu ve fatura durumu fonksiyonlarini cagirabilir (053). API sureci odeme kurulusunun imzali
-- bildirimini dogruladiktan sonra bu rolle baglanir: N3_PAYMENTS_DATABASE_URL.
-- Sifre depoya yazilmaz; komut satirindan verilir:
--   sudo -u postgres psql -p 5436 -d n3_dev -v pay_password='GUCLU_SIFRE' -f db/roles/create_payments_login.sql
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE n3_pay LOGIN PASSWORD %L IN ROLE n3_payments', :'pay_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_pay') \gexec
SELECT format('ALTER ROLE n3_pay PASSWORD %L', :'pay_password') \gexec
ALTER ROLE n3_pay SET search_path = core, extensions, pg_catalog;
