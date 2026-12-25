-- =============================================================================
-- 059 — Fatura kesme (Anayasa 7; 055 ve 058'in devamı). Entegratör: BirFatura (e-Arşiv / e-Fatura).
--
-- Kredi yüklemesi ön ödemedir: KDV ödeme anında doğar, fatura yüklemede kesilir (VUK 231/5: 7 gün içinde).
-- 055 her başarılı ödemede bir invoice_issue işi açar. Ödeme işçisi (python -m app.credit.worker) bu işi alır,
-- entegratöre faturayı gönderir ve sonucu yazar.
--
-- Çift fatura önlemi: faturanın kimliği (ETTN) gönderimden ÖNCE ödeme kaydına yazılır ve hiç değişmez. Gönderim
-- yanıtsız kalırsa (zaman aşımı) sonraki deneme önce bu ETTN ile entegratöre sorar; fatura oradaysa yalnız sonucu
-- yazar, yoksa aynı ETTN ile yeniden gönderir (entegratör aynı ETTN'yi ikinci kez kabul etmez).
--
-- Çalıştırma (depo klasöründen, 058'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/059_invoices.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Faturanın türü: EARSIV (alıcı e-Fatura mükellefi değil) | EFATURA (kurumsal alıcı e-Fatura mükellefi).
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS invoice_system text;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'payments_invoice_system_chk') THEN
    ALTER TABLE core.payments ADD CONSTRAINT payments_invoice_system_chk
      CHECK (invoice_system IS NULL OR invoice_system IN ('EARSIV', 'EFATURA'));
  END IF;
END $$;

-- Fatura işlerini al: yalnız invoice_issue; 15 dakikadan uzun süre "çalışıyor" kalan iş geri alınır.
-- ETTN burada, gönderimden önce bir kez atanır (invoice_uuid); sonraki denemeler aynısını kullanır.
CREATE OR REPLACE FUNCTION core.payments_claim_invoices(p_worker text, p_limit integer DEFAULT 10)
RETURNS TABLE (job_id uuid, payment_id uuid, merchant_oid text, amount_kurus integer, net_kurus integer,
               vat_kurus integer, vat_rate numeric, billing jsonb, settled_at timestamptz, ettn uuid,
               invoice_status text, attempts smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_worker IS NULL OR length(p_worker) NOT BETWEEN 1 AND 60 THEN
    RAISE EXCEPTION 'gecersiz isci' USING ERRCODE = '22023';
  END IF;
  UPDATE core.jobs SET status = 'pending', locked_at = NULL, locked_by = NULL
   WHERE job_type = 'invoice_issue' AND status = 'running' AND locked_at < now() - interval '15 minutes';
  RETURN QUERY
  WITH c AS (
    SELECT j.id FROM core.jobs j
     WHERE j.job_type = 'invoice_issue' AND j.status = 'pending' AND j.run_at <= now()
     ORDER BY j.run_at, j.id
     LIMIT least(greatest(coalesce(p_limit, 10), 1), 100)
     FOR UPDATE SKIP LOCKED
  ), u AS (
    UPDATE core.jobs j SET status = 'running', locked_at = now(), locked_by = p_worker, attempts = j.attempts + 1
      FROM c WHERE j.id = c.id
    RETURNING j.*
  ), p AS (
    UPDATE core.payments p SET invoice_uuid = coalesce(p.invoice_uuid, gen_random_uuid())
      FROM u WHERE p.id = (u.payload ->> 'payment_id')::uuid
    RETURNING p.*
  )
  SELECT u.id, p.id, p.merchant_oid, p.amount_kurus, p.net_kurus, p.vat_kurus, p.vat_rate, p.billing, p.settled_at,
         p.invoice_uuid, p.invoice_status, u.attempts
    FROM u JOIN p ON p.id = (u.payload ->> 'payment_id')::uuid;
END $$;

-- Sonucu yaz. Başarı: fatura no ve türü (ETTN zaten kayıtlı). Başarısızlık: ETTN korunur (aynı fatura elle ya da
-- yeniden kesilirse aynı kimlik). Kesilmiş faturanın üzerine yazılmaz.
CREATE OR REPLACE FUNCTION core.payment_invoice_record(p_payment uuid, p_ok boolean, p_invoice_no text,
                                                       p_system text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_ok AND (p_system IS NULL OR p_system NOT IN ('EARSIV', 'EFATURA')) THEN
    RAISE EXCEPTION 'gecersiz fatura turu' USING ERRCODE = '22023';
  END IF;
  UPDATE core.payments
     SET invoice_status = CASE WHEN p_ok THEN 'issued' ELSE 'failed' END,
         invoice_no = CASE WHEN p_ok THEN left(nullif(p_invoice_no, ''), 40) END,
         invoice_system = CASE WHEN p_ok THEN p_system ELSE invoice_system END,
         invoiced_at = CASE WHEN p_ok THEN now() END
   WHERE id = p_payment AND status = 'succeeded' AND invoice_status IN ('pending', 'failed')
     AND invoice_uuid IS NOT NULL;
  RETURN FOUND;
END $$;

-- 055'teki elle yazma: başarısızlıkta ETTN'yi silmesin (yukarıdaki kuralla aynı).
CREATE OR REPLACE FUNCTION core.payment_invoice_set(p_payment uuid, p_ok boolean, p_invoice_no text, p_invoice_uuid uuid)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.payments
     SET invoice_status = CASE WHEN p_ok THEN 'issued' ELSE 'failed' END,
         invoice_no = CASE WHEN p_ok THEN left(p_invoice_no, 40) END,
         invoice_uuid = CASE WHEN p_ok THEN coalesce(p_invoice_uuid, invoice_uuid) ELSE invoice_uuid END,
         invoiced_at = CASE WHEN p_ok THEN now() END
   WHERE id = p_payment AND status = 'succeeded' AND invoice_status IN ('pending', 'failed');
END $$;

-- İşi kapat (058'in genişletilmiş hali): karta iade ve fatura işleri.
-- Faturada geçici hata deneme sınırına takılmaz (7 günlük süre var): bekleme 10 dk × deneme, en çok 6 saat.
CREATE OR REPLACE FUNCTION core.payments_job_finish(p_job uuid, p_status text, p_error text DEFAULT NULL)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_status NOT IN ('done', 'retry', 'failed') THEN
    RAISE EXCEPTION 'gecersiz is durumu' USING ERRCODE = '22023';
  END IF;
  UPDATE core.jobs
     SET status = CASE p_status WHEN 'retry' THEN 'pending' ELSE p_status END,
         run_at = CASE WHEN p_status = 'retry'
                       THEN now() + make_interval(mins => least(10 * attempts, 360)) ELSE run_at END,
         locked_at = NULL, locked_by = NULL, last_error = left(p_error, 500)
   WHERE id = p_job AND job_type IN ('psp_refund', 'invoice_issue') AND status = 'running';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Kesilemeyen fatura için yeni iş (finans bilgiyi düzeltip yeniden denetmek isterse). Aynı ETTN kullanılır.
CREATE OR REPLACE FUNCTION core.payments_invoice_requeue(p_payment uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  q core.payments%ROWTYPE;
BEGIN
  SELECT * INTO q FROM core.payments WHERE id = p_payment FOR UPDATE;
  IF NOT FOUND OR q.status <> 'succeeded' OR q.invoice_status NOT IN ('pending', 'failed') THEN
    RETURN false;
  END IF;
  IF EXISTS (SELECT 1 FROM core.jobs WHERE job_type = 'invoice_issue' AND status IN ('pending', 'running')
                AND payload ->> 'payment_id' = q.id::text) THEN
    RETURN false;
  END IF;
  UPDATE core.payments SET invoice_status = 'pending' WHERE id = q.id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (q.owner_id, 'invoice_issue', jsonb_build_object('payment_id', q.id));
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION core.payments_claim_invoices(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_invoice_record(uuid, boolean, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_invoice_requeue(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.payments_claim_invoices(text, integer) TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payment_invoice_record(uuid, boolean, text, text) TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payments_invoice_requeue(uuid) TO n3_payments;

RESET ROLE;
COMMIT;
