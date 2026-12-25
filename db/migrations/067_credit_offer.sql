-- =============================================================================
-- 067 — Hizmet kredisinin herkese açık teklifi (055'in devamı).
--
-- Ödeme kuruluşları (PayTR, iyzico) ve ziyaretçi, oturum açmadan hangi paketlerin hangi fiyatla satıldığını
-- görebilmeli: /fiyatlar sayfası ve yasal metinler (mesafeli satış, ön bilgilendirme, iade) buradan okur.
-- Yalnız yürürlükteki (iki finans yöneticisinin açtığı) politikanın satışla ilgili alanları döner; hesap, bakiye,
-- sınır aşımı ya da kişisel veri yoktur. Politika açık değilse topup_open = false ve paket listesi boş döner
-- (onaylanmamış fiyat gösterilmez, Anayasa 7.9). Fiyat kalemleri zaten core.credit_prices() ile okunur.
--
-- Çalıştırma (depo klasöründen, 055'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/067_credit_offer.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.credit_offer() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH r AS (SELECT core.credit_rules() AS v)
  SELECT jsonb_build_object(
    'topup_open',         r.v IS NOT NULL,
    'packages_kurus',     CASE WHEN r.v IS NULL THEN '[]'::jsonb ELSE coalesce(r.v -> 'packages_kurus', '[]') END,
    'max_topup_kurus',    (r.v ->> 'max_topup_kurus')::bigint,
    'max_balance_kurus',  (r.v ->> 'max_balance_kurus')::bigint,
    'refund_window_days', (r.v ->> 'refund_window_days')::int,
    'refunds_per_month',  (r.v ->> 'refunds_per_month')::int,
    'lot_valid_days',     (r.v ->> 'lot_valid_days')::int,
    'vat_rate',           (r.v ->> 'vat_rate')::numeric,
    'payment_ttl_minutes', (r.v ->> 'payment_ttl_minutes')::int,
    'terms_version',      r.v ->> 'terms_version')
  FROM r
$$;
REVOKE ALL ON FUNCTION core.credit_offer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.credit_offer() TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
