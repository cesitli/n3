-- =============================================================================
-- 058 — Ödeme işçisi (Anayasa 7; 055'in devamı).
--
-- Kredi yüklemesi ve karta iade ödeme kuruluşuyla konuşur; bu işleri tek bir dar rol yapar: n3_payments
-- (giriş: db/roles/create_payments_login.sql, uygulamada N3_PAYMENTS_DATABASE_URL). İşçi
-- (python -m app.credit.worker, birkaç dakikada bir) şunları yapar:
--   * karta iade işleri (psp_refund): kuruluşa iade isteği, sonucu core.card_refund_settle ile yazar;
--     geçici hatada yeniden dener, kesin hatada kredi aynı partiye geri yazılır;
--   * bildirimi gelmeyen ödemeler: kuruluşa sorar, sonucu core.payment_settle ile yazar (mutabakat);
--   * zamanlanmış görevler: süresi geçen blokajlar, son kullanımı geçen partiler, bayat ödeme kayıtları;
--   * denetim: core.credit_audit() boş dönmeli; dönerse günlüğe alarm yazar.
-- n3_payments genel iş kuyruğunu görmez: yalnız bu dosyadaki fonksiyonlarla kendi iş türünü alır.
--
-- Çalıştırma (depo klasöründen, 055'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/058_payments_worker.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Karta iade işlerini al: yalnız psp_refund; 15 dakikadan uzun süre "çalışıyor" kalan (işçi çökmüş) iş geri alınır.
CREATE OR REPLACE FUNCTION core.payments_claim_refunds(p_worker text, p_limit integer DEFAULT 10)
RETURNS TABLE (job_id uuid, op_id uuid, payment_id uuid, psp text, merchant_oid text, psp_ref text,
               amount_kurus integer, attempts smallint, max_attempts smallint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_worker IS NULL OR length(p_worker) NOT BETWEEN 1 AND 60 THEN
    RAISE EXCEPTION 'gecersiz isci' USING ERRCODE = '22023';
  END IF;
  UPDATE core.jobs SET status = 'pending', locked_at = NULL, locked_by = NULL
   WHERE job_type = 'psp_refund' AND status = 'running' AND locked_at < now() - interval '15 minutes';
  RETURN QUERY
  WITH c AS (
    SELECT j.id FROM core.jobs j
     WHERE j.job_type = 'psp_refund' AND j.status = 'pending' AND j.run_at <= now()
     ORDER BY j.run_at, j.id
     LIMIT least(greatest(coalesce(p_limit, 10), 1), 100)
     FOR UPDATE SKIP LOCKED
  ), u AS (
    UPDATE core.jobs j SET status = 'running', locked_at = now(), locked_by = p_worker, attempts = j.attempts + 1
      FROM c WHERE j.id = c.id
    RETURNING j.*
  )
  SELECT u.id, (u.payload ->> 'op_id')::uuid, p.id, p.psp, p.merchant_oid, p.psp_ref,
         (u.payload ->> 'amount_kurus')::int, u.attempts, u.max_attempts
    FROM u JOIN core.payments p ON p.id = (u.payload ->> 'payment_id')::uuid;
END $$;

-- İşi kapat: done | retry (geri çekilerek yeniden) | failed.
CREATE OR REPLACE FUNCTION core.payments_job_finish(p_job uuid, p_status text, p_error text DEFAULT NULL)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_status NOT IN ('done', 'retry', 'failed') THEN
    RAISE EXCEPTION 'gecersiz is durumu' USING ERRCODE = '22023';
  END IF;
  UPDATE core.jobs
     SET status = CASE p_status WHEN 'retry' THEN 'pending' ELSE p_status END,
         run_at = CASE WHEN p_status = 'retry' THEN now() + make_interval(mins => 10 * attempts) ELSE run_at END,
         locked_at = NULL, locked_by = NULL, last_error = left(p_error, 500)
   WHERE id = p_job AND job_type = 'psp_refund' AND status = 'running';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Bildirimi gelmemiş ödemeler (mutabakat): 5 dakikadan eski, 3 günden yeni, hâlâ "oluşturuldu" ya da
-- süresi dolmuş sayılan. Kuruluşa sorulur; sonucu payment_settle yazar.
CREATE OR REPLACE FUNCTION core.payments_unsettled(p_limit integer DEFAULT 50)
RETURNS TABLE (psp text, merchant_oid text, amount_kurus integer, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.psp, p.merchant_oid, p.amount_kurus, p.created_at FROM core.payments p
   WHERE p.status IN ('created', 'expired') AND p.created_at < now() - interval '5 minutes'
     AND p.created_at > now() - interval '3 days'
   ORDER BY p.created_at
   LIMIT least(greatest(coalesce(p_limit, 50), 1), 500)
$$;

-- Sonuçlanmamış karta iadeler: işi kapanmış (sonucu belirsiz) ya da bir günden uzun bekleyen, sonucu yazılmamış.
-- Finans kuruluş panelinden bakar ve ödeme rolüyle (n3_pay) sonucu yazar: iade görünüyorsa
-- core.card_refund_settle(op, true, '<kuruluş ref>'), görünmüyorsa core.card_refund_settle(op, false, NULL)
-- (kredi aynı partiye geri yazılır). Her iki çağrı da bir kez yazar.
CREATE OR REPLACE FUNCTION core.payments_refunds_stuck()
RETURNS TABLE (check_name text, ref uuid, detail text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT 'card_refund_open', (j.payload ->> 'op_id')::uuid, coalesce(j.last_error, j.status)
    FROM core.jobs j
   WHERE j.job_type = 'psp_refund'
     AND (j.status IN ('failed', 'dead') OR (j.status = 'pending' AND j.created_at < now() - interval '1 day'))
     AND NOT EXISTS (SELECT 1 FROM core.events e WHERE e.owner_id = j.owner_id AND e.channel = 'credit'
                       AND e.external_ref_id = 'card_refund:' || (j.payload ->> 'op_id'))
$$;

-- Yetkiler: yalnız ödeme rolü.
REVOKE ALL ON FUNCTION core.payments_claim_refunds(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_job_finish(uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_unsettled(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_refunds_stuck() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.payments_claim_refunds(text, integer) TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payments_job_finish(uuid, text, text) TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payments_unsettled(integer) TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payments_refunds_stuck() TO n3_payments;
-- Zamanlanmış görevler ve denetim ödeme işçisinde de çalışır (055'te n3_worker'a verilmişti).
GRANT EXECUTE ON FUNCTION core.credit_release_expired() TO n3_payments;
GRANT EXECUTE ON FUNCTION core.credit_expire_due() TO n3_payments;
GRANT EXECUTE ON FUNCTION core.payment_expire_stale() TO n3_payments;
GRANT EXECUTE ON FUNCTION core.credit_audit() TO n3_payments;

RESET ROLE;
COMMIT;
