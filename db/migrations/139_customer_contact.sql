-- =============================================================================
-- 139 — Müşteri kaydı: faturada ilçe ve cep telefonu, isteğe bağlı hediye izni.
--
-- billing ->> 'district', 'phone'  faturayla birlikte entegratöre gider. Telefon bizde yalnız fatura kesilene kadar durur:
--                    fatura kesilince, ödeme tutmayınca ya da süresi dolunca kayıttan kendiliğinden silinir.
-- core.gift_consents kişinin ayrıca ve isteğe bağlı verdiği hediye izni. Ad, telefon ve adres uygulamada şifrelenir
--                    (app/privacy/seal.py); veritabanı açık metni görmez. Vazgeçince bilgi silinir, iznin ne zaman verilip
--                    ne zaman geri alındığı kalır. Yönetim listesini yalnız finans yöneticisi açar, her açılış denetim izine yazılır.
--
-- Çalıştırma (138'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/139_customer_contact.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Fatura bilgisi: ilçe ve telefon da yazılabilir (ikisi de yoksa eskisi gibi geçerli)
CREATE OR REPLACE FUNCTION core.billing_valid(p_billing jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p_billing) IS NOT DISTINCT FROM 'object' AND NOT core.has_hidden_chars(p_billing::text)
     AND length(btrim(coalesce(p_billing ->> 'name', ''))) BETWEEN 2 AND 200
     AND coalesce(p_billing ->> 'kind', '') IN ('person', 'company')
     AND NOT (p_billing ->> 'kind' = 'company' AND (coalesce(p_billing ->> 'tax_id', '') !~ '^[0-9]{10}$'
                                                OR length(btrim(coalesce(p_billing ->> 'tax_office', ''))) NOT BETWEEN 2 AND 80))
     AND coalesce(p_billing ->> 'phone', '+905000000000') ~ '^\+905[0-9]{9}$'
     AND length(coalesce(p_billing ->> 'district', 'xx')) BETWEEN 2 AND 60
     AND NOT EXISTS (SELECT 1 FROM jsonb_object_keys(p_billing) k
                      WHERE k NOT IN ('kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'district', 'city', 'phone'))
$$;

-- 055'teki ile aynı; fatura bilgisi yukarıdaki ortak kuralla denetlenir
CREATE OR REPLACE FUNCTION core.payment_start(p_psp text, p_merchant_oid text, p_amount_kurus integer,
                                              p_billing jsonb, p_spend jsonb DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_actor  uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules  jsonb := core.credit_rules();
  v_day    timestamptz := date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_month  timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_id     uuid;
  v_bal    bigint;
  v_pend   bigint;
  p        record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  IF p_psp IS NULL OR p_psp !~ '^[a-z][a-z0-9_]{1,19}$' OR p_merchant_oid IS NULL OR p_merchant_oid !~ '^[A-Za-z0-9]{8,64}$'
     OR p_amount_kurus IS NULL OR p_amount_kurus <= 0 THEN
    RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
  END IF;
  IF NOT core.billing_valid(p_billing) THEN
    RAISE EXCEPTION 'fatura bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_spend IS NULL THEN
    -- Yalnız paketler.
    IF NOT (v_rules -> 'packages_kurus') @> to_jsonb(p_amount_kurus) THEN
      RAISE EXCEPTION 'gecersiz paket' USING ERRCODE = '22023';
    END IF;
  ELSE
    -- Yükle ve öde: tutar tam olarak güncel fiyat; kullanıcının gördüğü tutar güncel olmalı.
    IF jsonb_typeof(p_spend) <> 'object' OR coalesce(p_spend ->> 'ref_kind', '') !~ '^[a-z][a-z0-9_]{1,39}$'
       OR (p_spend ->> 'ref_id') IS NULL OR length(coalesce(p_spend ->> 'key', '')) NOT BETWEEN 1 AND 120 THEN
      RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
    END IF;
    PERFORM (p_spend ->> 'ref_id')::uuid;
    IF (p_spend -> 'basis') IS NOT NULL AND jsonb_typeof(p_spend -> 'basis') NOT IN ('object', 'null') THEN
      RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO p FROM core.credit_price_calc(p_spend ->> 'price_key', nullif(p_spend -> 'basis', 'null'::jsonb));
    IF (p_spend ->> 'expected_kurus')::int IS DISTINCT FROM p.amount_kurus OR p_amount_kurus <> p.amount_kurus THEN
      RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
    END IF;
  END IF;
  PERFORM core.credit_lock(v_me);
  -- Üst sınırlar (7.8): tek yükleme, günlük, aylık, bakiye. Bekleyen (süresi geçmemiş) denemeler de sayılır.
  SELECT coalesce(sum(amount_kurus) FILTER (WHERE status = 'created' AND expires_at > now()), 0) INTO v_pend
    FROM core.payments WHERE owner_id = v_me;
  v_bal := core.credit_available(v_me);
  IF p_amount_kurus > (v_rules ->> 'max_topup_kurus')::bigint
     OR p_amount_kurus + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                           WHERE owner_id = v_me AND created_at >= v_day
                             AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (v_rules ->> 'daily_topup_kurus')::bigint
     OR p_amount_kurus + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                           WHERE owner_id = v_me AND created_at >= v_month
                             AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (v_rules ->> 'monthly_topup_kurus')::bigint
     OR v_bal + v_pend + p_amount_kurus > (v_rules ->> 'max_balance_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  INSERT INTO core.payments (owner_id, actor_id, psp, merchant_oid, amount_kurus, purpose, spend, billing, vat_rate,
                             terms_version, expires_at)
  VALUES (v_me, v_actor, p_psp, p_merchant_oid, p_amount_kurus, CASE WHEN p_spend IS NULL THEN 'topup' ELSE 'topup_spend' END,
          p_spend, p_billing, (v_rules ->> 'vat_rate')::numeric, v_rules ->> 'terms_version',
          now() + make_interval(mins => coalesce((v_rules ->> 'payment_ttl_minutes')::int, 30)))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- 133'teki ile aynı; ilçe ve telefon da düzeltilebilir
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
    -- Telefon ekranda görünmez: yeni numara yazılmadıysa kayıtlı olan kalır
    v_new := (coalesce(q.billing, '{}'::jsonb) - 'kind' - 'name' - 'email' - 'tax_id' - 'tax_office' - 'address' - 'district' - 'city')
             || jsonb_strip_nulls(p_billing - (SELECT coalesce(array_agg(k), '{}') FROM jsonb_object_keys(p_billing) k
                                              WHERE k NOT IN ('kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'district', 'city', 'phone')));
    SELECT coalesce(array_agg(k ORDER BY k), '{}') INTO v_fields
      FROM unnest(ARRAY['kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'district', 'city', 'phone']) k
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

-- 2. Telefon fatura kesilene kadar durur
CREATE OR REPLACE FUNCTION core.payments_drop_phone() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.billing ? 'phone' AND (NEW.status IN ('failed', 'expired')
                                OR (NEW.status = 'succeeded' AND NEW.invoice_status IN ('issued', 'none'))) THEN
    NEW.billing := NEW.billing - 'phone';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS payments_drop_phone ON core.payments;
CREATE TRIGGER payments_drop_phone BEFORE UPDATE ON core.payments
  FOR EACH ROW EXECUTE FUNCTION core.payments_drop_phone();

CREATE OR REPLACE FUNCTION core.payment_requests_drop_phone() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.billing ? 'phone' AND NEW.status <> 'proposed' THEN      -- karar verildi: numara ödeme kaydına geçti ya da gerekmiyor
    NEW.billing := NEW.billing - 'phone';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS payment_requests_drop_phone ON core.payment_requests;
CREATE TRIGGER payment_requests_drop_phone BEFORE UPDATE ON core.payment_requests
  FOR EACH ROW EXECUTE FUNCTION core.payment_requests_drop_phone();

-- 3. Hediye izni
CREATE TABLE IF NOT EXISTS core.gift_consents (
  owner_id     uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  contact      bytea CHECK (contact IS NULL OR length(contact) BETWEEN 30 AND 4000),   -- şifreli {name, phone, address, district, city}
  wording      text NOT NULL CHECK (length(wording) BETWEEN 1 AND 40),                 -- onaylanan metnin sürümü
  given_at     timestamptz NOT NULL DEFAULT now(),
  withdrawn_at timestamptz,
  CHECK ((contact IS NULL) = (withdrawn_at IS NOT NULL))
);
ALTER TABLE core.gift_consents ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.gift_consents FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS gift_consents_own ON core.gift_consents;
CREATE POLICY gift_consents_own ON core.gift_consents FOR SELECT TO n3_app USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.gift_consents FROM PUBLIC;
GRANT SELECT ON core.gift_consents TO n3_app;      -- yazma yalnız aşağıdaki işlevlerle

CREATE OR REPLACE FUNCTION core.gift_consent_give(p_contact bytea, p_wording text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_contact IS NULL THEN
    RAISE EXCEPTION 'adres gerekli' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.gift_consents (owner_id, contact, wording) VALUES (v_me, p_contact, p_wording)
  ON CONFLICT (owner_id) DO UPDATE SET contact = excluded.contact, wording = excluded.wording, given_at = now(), withdrawn_at = NULL;
END $$;

CREATE OR REPLACE FUNCTION core.gift_consent_end() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.gift_consents SET contact = NULL, withdrawn_at = now()
   WHERE owner_id = core.current_owner() AND withdrawn_at IS NULL;
  RETURN FOUND;
END $$;

-- İzin veren ve en az bir ödemesi tamamlanmış kişiler
CREATE OR REPLACE FUNCTION core.admin_gifts() RETURNS TABLE (owner_id uuid, contact bytea, given_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  PERFORM core.admin_write_log(v_me, 'gift.list', 'gift_consent', NULL, 'hediye izni listesi acildi', '{}'::jsonb);
  RETURN QUERY
  SELECT g.owner_id, g.contact, g.given_at FROM core.gift_consents g
   WHERE g.withdrawn_at IS NULL
     AND EXISTS (SELECT 1 FROM core.payments p WHERE p.owner_id = g.owner_id AND p.status = 'succeeded')
   ORDER BY g.given_at DESC LIMIT 500;
END $$;

REVOKE ALL ON FUNCTION core.payments_drop_phone() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_requests_drop_phone() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.gift_consent_give(bytea, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.gift_consent_end() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_gifts() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.gift_consent_give(bytea, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.gift_consent_end() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_gifts() TO n3_app;

RESET ROLE;
COMMIT;
