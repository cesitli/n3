-- =============================================================================
-- 133 — Yönetimde faturalar (Anayasa 7; 059 ve 132'nin devamı). Yalnız finans yöneticisi.
--
--   core.admin_invoices()                  liste: ilgilenilmesi gerekenler (kesilemedi, bekliyor, iptal edildi) ve
--                                          son kesilenler; sayılar.
--   core.admin_invoice_requeue(id, fatura bilgisi, gerekçe)
--                                          "Yeniden kes": kesilemeyen ya da panelde iptal edilen faturayı yeniden
--                                          sıraya koyar; istenirse önce fatura bilgisi düzeltilir. İptal edilenin
--                                          eski ETTN'si ve numarası bırakılır (entegratör aynı ETTN'yi ikinci kez
--                                          almaz), işçi yenisini atar. Kendi ödemesinin fatura bilgisini değiştiremez.
--   core.admin_invoice_cancelled(id, gerekçe)
--                                          "Panelde iptal ettim": entegratör panelinde iptal edilen faturayı burada
--                                          da iptal yazar (kullanıcı PDF'i açamaz). Entegratöre bir şey gönderilmez.
--   core.admin_invoice_pdf(id)             kesilmiş faturanın ETTN'si ve türü (PDF bağlantısı entegratörden alınır).
--
-- Fatura durumu 'cancelled' eklenir. Her işlem denetim izine (admin_log) yazılır; eski fatura numarası ve ETTN
-- orada kalır. Kişisel bilgi (ad, adres) izine yazılmaz, yalnız hangi alanın değiştiği.
--
-- Çalıştırma (depo kökünden, 132'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/133_admin_invoices.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Fatura durumu: 'cancelled' (entegratör panelinde iptal edildi; yeniden kesilebilir)
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
            WHERE conrelid = 'core.payments'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%invoice_status%' AND conname <> 'payments_invoice_status_chk'
  LOOP
    EXECUTE format('ALTER TABLE core.payments DROP CONSTRAINT %I', c);
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'payments_invoice_status_chk') THEN
    ALTER TABLE core.payments ADD CONSTRAINT payments_invoice_status_chk
      CHECK (invoice_status IN ('none', 'pending', 'issued', 'failed', 'cancelled'));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION core.admin_invoices() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    'open', (SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.settled_at), '[]') FROM (
        SELECT p.id, p.merchant_oid, p.amount_kurus, p.psp, p.settled_at, p.invoice_status, p.invoice_no, p.invoiced_at,
               p.billing ->> 'kind' AS billing_kind, p.billing ->> 'name' AS billing_name,
               p.billing - 'phone' AS billing,
               (p.owner_id = v_me OR coalesce(p.actor_id = v_me, false)) AS mine,
               j.status AS job_status, j.attempts, j.last_error, j.run_at
          FROM core.payments p
          LEFT JOIN LATERAL (SELECT status, attempts, last_error, run_at FROM core.jobs
                              WHERE job_type = 'invoice_issue' AND payload ->> 'payment_id' = p.id::text
                              ORDER BY created_at DESC LIMIT 1) j ON true
         WHERE p.status = 'succeeded' AND p.invoice_status IN ('pending', 'failed', 'cancelled')
         ORDER BY p.settled_at LIMIT 200) x),
    'recent', (SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.invoiced_at DESC), '[]') FROM (
        SELECT p.id, p.merchant_oid, p.amount_kurus, p.psp, p.settled_at, p.invoice_no, p.invoice_system, p.invoiced_at,
               p.billing ->> 'kind' AS billing_kind, p.billing ->> 'name' AS billing_name,
               p.refunded_kurus, (p.owner_id = v_me OR coalesce(p.actor_id = v_me, false)) AS mine
          FROM core.payments p
         WHERE p.status = 'succeeded' AND p.invoice_status = 'issued'
         ORDER BY p.invoiced_at DESC NULLS LAST LIMIT 30) x),
    'counts', (SELECT jsonb_build_object(
        'pending', count(*) FILTER (WHERE invoice_status = 'pending'),
        'failed', count(*) FILTER (WHERE invoice_status = 'failed'),
        'cancelled', count(*) FILTER (WHERE invoice_status = 'cancelled'),
        'issued_month', count(*) FILTER (WHERE invoice_status = 'issued' AND invoiced_at >=
                          date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'),
        'late', count(*) FILTER (WHERE invoice_status IN ('pending', 'failed') AND settled_at < now() - interval '6 days'))
        FROM core.payments WHERE status = 'succeeded'));
END $$;

CREATE OR REPLACE FUNCTION core.admin_invoice_requeue(p_payment uuid, p_billing jsonb, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('finance');
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
  q        core.payments%ROWTYPE;
  v_new    jsonb;
  v_fields text[];
BEGIN
  IF length(coalesce(v_reason, '')) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  IF p_billing IS NOT NULL AND jsonb_typeof(p_billing) <> 'object' THEN
    RAISE EXCEPTION 'fatura bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO q FROM core.payments WHERE id = p_payment FOR UPDATE;
  IF NOT FOUND OR q.status <> 'succeeded' OR q.invoice_status NOT IN ('pending', 'failed', 'cancelled') THEN
    RAISE EXCEPTION 'yeniden kesilecek fatura yok' USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM core.jobs WHERE job_type = 'invoice_issue' AND status IN ('pending', 'running')
                AND payload ->> 'payment_id' = q.id::text) THEN
    RAISE EXCEPTION 'fatura zaten sirada' USING ERRCODE = '23505';
  END IF;
  IF p_billing IS NOT NULL THEN
    -- Telefon ve uygulamanın tutmadığı alanlar korunur; yalnız fatura alanları değişir
    v_new := (coalesce(q.billing, '{}'::jsonb) - 'kind' - 'name' - 'email' - 'tax_id' - 'tax_office' - 'address' - 'city')
             || jsonb_strip_nulls(p_billing - (SELECT coalesce(array_agg(k), '{}') FROM jsonb_object_keys(p_billing) k
                                              WHERE k NOT IN ('kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'city')));
    SELECT coalesce(array_agg(k ORDER BY k), '{}') INTO v_fields
      FROM unnest(ARRAY['kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'city']) k
     WHERE (q.billing -> k) IS DISTINCT FROM (v_new -> k);
    IF cardinality(v_fields) > 0 AND (q.owner_id = v_me OR q.actor_id = v_me) THEN
      RAISE EXCEPTION 'kendi faturanin bilgisini degistiremezsin' USING ERRCODE = '42501';
    END IF;
  END IF;
  UPDATE core.payments
     SET billing = coalesce(v_new, billing),
         invoice_status = 'pending',
         -- iptal edilen fatura: yeni fatura yeni ETTN ile kesilir (işçi atar)
         invoice_uuid = CASE WHEN q.invoice_status = 'cancelled' THEN NULL ELSE invoice_uuid END,
         invoice_no = NULL, invoice_system = CASE WHEN q.invoice_status = 'cancelled' THEN NULL ELSE invoice_system END,
         invoiced_at = NULL
   WHERE id = q.id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (q.owner_id, 'invoice_issue', jsonb_build_object('payment_id', q.id));
  PERFORM core.admin_write_log(v_me, 'invoice.requeue', 'payment', q.id, v_reason,
                               jsonb_build_object('merchant_oid', q.merchant_oid, 'was', q.invoice_status,
                                                  'old_invoice_no', q.invoice_no, 'old_ettn', q.invoice_uuid,
                                                  'billing_fields', to_jsonb(coalesce(v_fields, '{}'))));
  RETURN 'pending';
END $$;

CREATE OR REPLACE FUNCTION core.admin_invoice_cancelled(p_payment uuid, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('finance');
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
  q        core.payments%ROWTYPE;
BEGIN
  IF length(coalesce(v_reason, '')) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  UPDATE core.payments SET invoice_status = 'cancelled'
   WHERE id = p_payment AND status = 'succeeded' AND invoice_status = 'issued'
  RETURNING * INTO q;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kesilmis fatura yok' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'invoice.cancelled', 'payment', q.id, v_reason,
                               jsonb_build_object('merchant_oid', q.merchant_oid, 'invoice_no', q.invoice_no, 'ettn', q.invoice_uuid));
  RETURN 'cancelled';
END $$;

CREATE OR REPLACE FUNCTION core.admin_invoice_pdf(p_payment uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  r    jsonb;
BEGIN
  SELECT jsonb_build_object('ettn', invoice_uuid, 'system', invoice_system, 'status', invoice_status) INTO r
    FROM core.payments WHERE id = p_payment AND invoice_status IN ('issued', 'cancelled') AND invoice_uuid IS NOT NULL;
  IF r IS NULL THEN
    RAISE EXCEPTION 'kesilmis fatura yok' USING ERRCODE = 'P0002';
  END IF;
  RETURN r;
END $$;

REVOKE ALL ON FUNCTION core.admin_invoices() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_invoice_requeue(uuid, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_invoice_cancelled(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_invoice_pdf(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_invoices() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_invoice_requeue(uuid, jsonb, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_invoice_cancelled(uuid, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_invoice_pdf(uuid) TO n3_app;

RESET ROLE;
COMMIT;
