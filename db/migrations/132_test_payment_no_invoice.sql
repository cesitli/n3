-- =============================================================================
-- 132 — Test ödemesine fatura kesilmez (Anayasa 7; 055, 059 ve 076'nın devamı).
--
-- Ödeme kuruluşu test modundayken (N3_PSP_TEST_MODE=true ya da onaylı ayarda test modu) test kartıyla yapılan ödeme
-- kredi yazar ama para çekilmez. 076'daki core.payment_settle her başarılı yüklemede bir invoice_issue işi açtığı
-- için entegratör açıksa bu ödemeye GERÇEK bir e-Arşiv faturası kesilirdi. Bildirim test ödemesini işledikten sonra
-- core.payment_mark_test çağrılır: ödemenin fatura durumu "yok" olur, bekleyen fatura işi kapanır.
--
-- Elle de çağrılabilir (n3_pay ya da postgres), örneğin bu dosyadan önce işlenmiş test ödemeleri için:
--   SELECT core.payment_mark_test('<sipariş no>');
-- Yalnız faturası henüz kesilmemiş (pending/failed) başarılı ödemede bir şey yapar; kesilmiş faturaya dokunmaz.
--
-- Çalıştırma (depo kökünden, 131'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/132_test_payment_no_invoice.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.payment_mark_test(p_merchant_oid text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id uuid;
BEGIN
  UPDATE core.payments SET invoice_status = 'none'
   WHERE merchant_oid = p_merchant_oid AND status = 'succeeded' AND invoice_status IN ('pending', 'failed')
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    RETURN false;
  END IF;
  UPDATE core.jobs SET status = 'done', locked_at = NULL, locked_by = NULL,
         last_error = 'test odemesi: para cekilmedi, fatura kesilmez'
   WHERE job_type = 'invoice_issue' AND status IN ('pending', 'failed', 'dead')
     AND payload ->> 'payment_id' = v_id::text;
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION core.payment_mark_test(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.payment_mark_test(text) TO n3_payments;

RESET ROLE;
COMMIT;
