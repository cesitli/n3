-- =============================================================================
-- 074 — Doğrudan havale/EFT (055, 058 ve 073'ün devamı).
--
-- Kullanıcı ödeme kuruluşu olmadan şirketin kendi banka hesabına havale/EFT ya da FAST ile öder:
--   1. Hesap bilgisi ödeme ayarının isteğe bağlı "transfer" bölümüdür (073'teki kural: bir finans yöneticisi önerir,
--      başka biri onaylar; IBAN değişikliği de böyle). Kapatmak acildir, tek finans yöneticisi yeter.
--        "transfer": {"enabled": true, "iban": "TR…", "holder": "alıcı unvanı", "bank": "banka", "wait_days": 3,
--                     "qr": "data:image/png;base64,…" | null}
--      qr: hesabın bankasının verdiği TR Karekod'un görüntüsü. Platform ödeme karekodu ÜRETMEZ: TR Karekod'u yalnız
--      ödeme hizmeti sağlayıcıları üretir (Ödeme Hizmetlerinde TR Karekodun Üretilmesi ve Kullanılması Hakkında
--      Yönetmelik, md. 5).
--   2. Sipariş: core.payments satırı, psp = 'havale', her siparişe özel açıklama kodu (pay_code).
--   3. Finans yöneticisi parayı bankada görünce onaylar; kredi ancak o zaman, aynı payment_settle yolundan bir kez
--      yazılır (fatura işi de oradan). Kimse kendi siparişini onaylayamaz. Her karar denetim izindedir.
--   4. Havaleyle yüklenen kredinin iadesi elle yapılır: iş listede durur, yönetici bankadan gönderince kapatır.
--
-- Çalıştırma (073'ten sonra; tekrar çalıştırılabilir). 073 yeniden çalıştırılırsa bu dosya da yeniden çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/074_bank_transfer.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Sipariş alanları
-- ---------------------------------------------------------------------------
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS pay_code text CHECK (pay_code ~ '^N3[2-9A-HJ-NP-Z]{6}$');
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS payer_name text CHECK (length(payer_name) BETWEEN 2 AND 140);
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS payer_sent_at timestamptz;      -- "havaleyi gönderdim" (beyan; kredi yazmaz)
CREATE UNIQUE INDEX IF NOT EXISTS payments_pay_code_idx ON core.payments (pay_code) WHERE pay_code IS NOT NULL;
CREATE INDEX IF NOT EXISTS payments_transfer_idx ON core.payments (created_at DESC) WHERE psp = 'havale' AND status IN ('created', 'expired');

-- ---------------------------------------------------------------------------
-- 2. Ayar: 073'teki kural + "transfer"
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payment_transfer_valid(t jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(t) IS DISTINCT FROM 'object' OR NOT t ?& ARRAY['enabled', 'iban', 'holder', 'bank', 'wait_days', 'qr']
                OR t - ARRAY['enabled', 'iban', 'holder', 'bank', 'wait_days', 'qr'] <> '{}'::jsonb
                OR jsonb_typeof(t -> 'enabled') <> 'boolean' OR jsonb_typeof(t -> 'wait_days') <> 'number'
                OR (t ->> 'iban') !~ '^TR[0-9]{24}$' THEN false
    ELSE coalesce(
      -- IBAN sağlaması (ISO 13616): ülke kodu ve kontrol hanesi sona alınır, TR = 2927, kalan 1 olmalı
      (substr(t ->> 'iban', 5) || '2927' || substr(t ->> 'iban', 3, 2))::numeric % 97 = 1
      AND jsonb_typeof(t -> 'holder') = 'string' AND length(btrim(t ->> 'holder')) BETWEEN 2 AND 140
      AND jsonb_typeof(t -> 'bank') = 'string' AND length(btrim(t ->> 'bank')) BETWEEN 2 AND 80
      AND NOT core.has_hidden_chars((t - 'qr')::text)
      AND (t ->> 'wait_days') ~ '^[0-9]{1,2}$' AND (t ->> 'wait_days')::int BETWEEN 1 AND 14
      AND (jsonb_typeof(t -> 'qr') = 'null' OR (length(t ->> 'qr') <= 90000 AND (t ->> 'qr') ~ '^data:image/png;base64,iVBOR[A-Za-z0-9+/]+={0,2}$')), false)
    END
$$;

CREATE OR REPLACE FUNCTION core.payment_rules_valid(p jsonb, p_catalog jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE r record;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR NOT p ?& ARRAY['primary', 'backup', 'providers']
     OR p - ARRAY['primary', 'backup', 'providers', 'transfer'] <> '{}'::jsonb
     OR (p ? 'transfer' AND NOT core.payment_transfer_valid(p -> 'transfer'))
     OR jsonb_typeof(p -> 'primary') <> 'string' OR jsonb_typeof(p -> 'backup') NOT IN ('string', 'null')
     OR jsonb_typeof(p -> 'providers') <> 'object' THEN
    RETURN false;
  END IF;
  IF p ->> 'primary' IS NOT DISTINCT FROM p ->> 'backup' OR NOT p -> 'providers' ? (p ->> 'primary')
     OR (p ->> 'backup' IS NOT NULL AND NOT p -> 'providers' ? (p ->> 'backup')) THEN
    RETURN false;
  END IF;
  FOR r IN SELECT key, value FROM jsonb_each(p -> 'providers') LOOP
    IF NOT p_catalog -> 'providers' ? r.key OR jsonb_typeof(r.value) <> 'object'
       OR r.value - ARRAY['enabled', 'test_mode', 'methods'] <> '{}'::jsonb
       OR jsonb_typeof(r.value -> 'enabled') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(r.value -> 'test_mode') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(r.value -> 'methods') IS DISTINCT FROM 'array' THEN
      RETURN false;
    END IF;
    IF NOT (p_catalog #> ARRAY['providers', r.key, 'methods']) @> (r.value -> 'methods')
       OR (SELECT count(*) <> count(DISTINCT m) FROM jsonb_array_elements(r.value -> 'methods') m)
       OR ((r.value ->> 'enabled')::boolean AND jsonb_array_length(r.value -> 'methods') = 0) THEN
      RETURN false;
    END IF;
    IF (r.value ->> 'enabled')::boolean AND r.key <> (p ->> 'primary') AND r.key IS DISTINCT FROM (p ->> 'backup') THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN true;
END $$;

-- Denetim izine karekodun görüntüsü değil özeti yazılır (iz satırı 4 KB ile sınırlı).
CREATE OR REPLACE FUNCTION core.payment_rules_log(p jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN p #>> '{transfer,qr}' IS NULL THEN p
              ELSE jsonb_set(p, '{transfer,qr}', to_jsonb('md5:' || md5(p #>> '{transfer,qr}'))) END
$$;

-- Okuma (073): karekod görüntüsü burada gelmez; yalnız hesabı gösteren ekran core.transfer_account() ile alır.
CREATE OR REPLACE FUNCTION core.payment_settings() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT (attributes -> 'rules') #- '{transfer,qr}' || jsonb_build_object('tester', cardinality(core.admin_me()) > 0)
    FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' AND status = 'active'
$$;

-- Yürürlükteki hesap (kapalıysa NULL). Oturum ister: siparişi olan kişinin ekranı okur.
CREATE OR REPLACE FUNCTION core.transfer_account() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes #> '{rules,transfer}' FROM core.nodes
   WHERE core.current_owner() IS NOT NULL
     AND owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' AND status = 'active'
     AND (attributes #>> '{rules,transfer,enabled}')::boolean
$$;

-- 073'teki öneri, karar ve kapatma; farkları: iz satırında karekod özeti ve kapatmada 'transfer'.
CREATE OR REPLACE FUNCTION core.admin_payment_propose(p_rules jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  n    core.nodes%ROWTYPE;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' FOR UPDATE;
  IF NOT coalesce(core.payment_rules_valid(p_rules, n.attributes -> 'catalog'), false) THEN
    RAISE EXCEPTION 'gecersiz odeme ayari' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rules', p_rules, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.propose', 'payment_policy', n.id, btrim(p_reason),
                               jsonb_build_object('key', 'default', 'rules', core.payment_rules_log(p_rules)));
END $$;

CREATE OR REPLACE FUNCTION core.admin_payment_decide(p_seen text, p_accept boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('finance');
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
  n        core.nodes%ROWTYPE;
  v_v      integer;
BEGIN
  IF p_accept IS NULL THEN
    RAISE EXCEPTION 'gecersiz karar' USING ERRCODE = '22023';
  END IF;
  IF NOT p_accept AND length(coalesce(v_reason, '')) < 3 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' FOR UPDATE;
  IF NOT FOUND OR NOT n.attributes ? 'pending' THEN
    RAISE EXCEPTION 'bekleyen oneri yok' USING ERRCODE = 'P0002';
  END IF;
  IF n.attributes #>> '{pending,at}' IS DISTINCT FROM p_seen THEN
    RAISE EXCEPTION 'oneri degisti' USING ERRCODE = 'N3A01';
  END IF;
  IF (n.attributes #>> '{pending,by}')::uuid = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli' USING ERRCODE = '42501';
  END IF;
  IF NOT p_accept THEN
    UPDATE core.nodes SET attributes = attributes - 'pending' WHERE id = n.id;
    PERFORM core.admin_write_log(v_me, 'payment_policy.reject', 'payment_policy', n.id, v_reason,
              jsonb_build_object('key', 'default', 'rules', core.payment_rules_log(n.attributes #> '{pending,rules}')));
    RETURN 'rejected';
  END IF;
  IF NOT coalesce(core.payment_rules_valid(n.attributes #> '{pending,rules}', n.attributes -> 'catalog'), false) THEN
    RAISE EXCEPTION 'gecersiz odeme ayari' USING ERRCODE = '22023';
  END IF;
  v_v := coalesce((n.attributes ->> 'version')::int, 0) + 1;
  UPDATE core.nodes SET status = 'active',
         attributes = (attributes - 'pending') || jsonb_build_object('rules', n.attributes #> '{pending,rules}', 'version', v_v,
           'approved_by', jsonb_build_array(n.attributes #>> '{pending,by}', v_me), 'approved_at', now())
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.activate', 'payment_policy', n.id, v_reason,
            jsonb_build_object('key', 'default', 'version', v_v, 'before', core.payment_rules_log(n.attributes -> 'rules'),
                               'rules', core.payment_rules_log(n.attributes #> '{pending,rules}')));
  RETURN 'active';
END $$;

CREATE OR REPLACE FUNCTION core.admin_payment_close(p_provider text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.admin_need('finance');
  v_path text[] := CASE WHEN p_provider = 'transfer' THEN ARRAY['rules', 'transfer', 'enabled']
                        ELSE ARRAY['rules', 'providers', p_provider, 'enabled'] END;
  n      core.nodes%ROWTYPE;
  v_v    integer;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' AND status = 'active' FOR UPDATE;
  IF NOT FOUND OR NOT coalesce((n.attributes #>> v_path)::boolean, false) THEN
    RAISE EXCEPTION 'acik kurulus yok' USING ERRCODE = 'P0002';
  END IF;
  v_v := (n.attributes ->> 'version')::int + 1;
  UPDATE core.nodes SET attributes = jsonb_set(attributes, v_path, 'false') || jsonb_build_object('version', v_v)
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.close', 'payment_policy', n.id, btrim(p_reason),
                               jsonb_build_object('key', 'default', 'provider', p_provider, 'version', v_v));
END $$;

-- ---------------------------------------------------------------------------
-- 3. Sipariş (müşteri)
-- ---------------------------------------------------------------------------
-- Denetimler payment_start'ta (hesap, paket, fatura bilgisi, üst sınırlar). Aynı bilgilerle bekleyen sipariş varsa
-- yenisi açılmaz, o döner. Süre wait_days kadardır; süresi geçen siparişin parası gelirse yine onaylanabilir.
CREATE OR REPLACE FUNCTION core.transfer_start(p_merchant_oid text, p_amount_kurus integer, p_billing jsonb, p_payer text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_acc   jsonb := core.transfer_account();
  v_payer text := btrim(coalesce(p_payer, ''));
  v_abc   constant text := '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';     -- 0/O ve 1/I yok: elle yazılır
  v_oid   text;
  v_id    uuid;
  v_code  text;
  v_b     bytea;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_acc IS NULL THEN
    RAISE EXCEPTION 'havale kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF length(v_payer) NOT BETWEEN 2 AND 140 OR core.has_hidden_chars(v_payer) THEN
    RAISE EXCEPTION 'gonderen adi gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT merchant_oid INTO v_oid FROM core.payments
   WHERE owner_id = v_me AND psp = 'havale' AND status = 'created' AND expires_at > now()
     AND amount_kurus = p_amount_kurus AND billing = p_billing AND payer_name = v_payer
   ORDER BY created_at DESC LIMIT 1;
  IF FOUND THEN
    RETURN v_oid;
  END IF;
  v_id := core.payment_start('havale', p_merchant_oid, p_amount_kurus, p_billing, NULL);
  LOOP
    v_b := uuid_send(gen_random_uuid());
    v_code := 'N3';
    FOR i IN 0..5 LOOP
      v_code := v_code || substr(v_abc, (get_byte(v_b, i) & 31) + 1, 1);
    END LOOP;
    EXIT WHEN NOT EXISTS (SELECT 1 FROM core.payments WHERE pay_code = v_code);
  END LOOP;
  UPDATE core.payments SET pay_code = v_code, payer_name = v_payer,
         expires_at = now() + make_interval(days => (v_acc ->> 'wait_days')::int)
   WHERE id = v_id;
  RETURN p_merchant_oid;
END $$;

-- "Havaleyi gönderdim" (true) yöneticiye bekleyen iş olarak görünür. "Vazgeçtim" (false) süreyi bitirir: sipariş üst
-- sınırlardan düşer ama silinmez; para yine de gelirse yönetici onaylayabilir. İkisi de kredi yazmaz.
CREATE OR REPLACE FUNCTION core.transfer_mark(p_merchant_oid text, p_sent boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.payments SET payer_sent_at = CASE WHEN p_sent THEN coalesce(payer_sent_at, now()) END,
         expires_at = CASE WHEN p_sent THEN expires_at ELSE least(expires_at, now()) END
   WHERE merchant_oid = p_merchant_oid AND owner_id = core.current_owner() AND psp = 'havale' AND status IN ('created', 'expired');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bekleyen havale yok' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Yönetim (finance): gelen havaleler ve iadeler
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.transfer_refunds_open()
RETURNS TABLE (op_id uuid, job_id uuid, payment_id uuid, owner_id uuid, amount_kurus integer, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT (j.payload ->> 'op_id')::uuid, j.id, p.id, p.owner_id, (j.payload ->> 'amount_kurus')::int, j.created_at
    FROM core.jobs j JOIN core.payments p ON p.id = (j.payload ->> 'payment_id')::uuid
   WHERE j.job_type = 'psp_refund' AND j.status = 'pending' AND p.psp = 'havale'
$$;

CREATE OR REPLACE FUNCTION core.admin_transfers() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    'waiting', (SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.sent_at NULLS LAST, x.created_at), '[]') FROM (
        SELECT p.id, p.pay_code AS code, p.amount_kurus, p.payer_name AS payer, p.billing ->> 'name' AS billing_name,
               p.created_at, p.payer_sent_at AS sent_at, p.expires_at, p.expires_at < now() AS late,
               (p.owner_id = v_me OR coalesce(p.actor_id = v_me, false)) AS mine
          FROM core.payments p
         WHERE p.psp = 'havale' AND p.status IN ('created', 'expired') AND p.created_at > now() - interval '60 days'
         ORDER BY p.payer_sent_at NULLS LAST, p.created_at DESC LIMIT 200) x),
    'refunds', (SELECT coalesce(jsonb_agg(jsonb_build_object('op_id', r.op_id, 'code', p.pay_code, 'payer', p.payer_name,
                         'amount_kurus', r.amount_kurus, 'created_at', r.created_at,
                         'mine', (p.owner_id = v_me OR coalesce(p.actor_id = v_me, false))) ORDER BY r.created_at), '[]')
                  FROM core.transfer_refunds_open() r JOIN core.payments p ON p.id = r.payment_id));
END $$;

-- "Para geldi": krediyi yazar. "Gelmedi": siparişi kapatır (para sonra gelirse iade bankadan yapılır).
CREATE OR REPLACE FUNCTION core.admin_transfer_decide(p_payment uuid, p_received boolean, p_amount_kurus integer, p_reason text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('finance');
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
  p        core.payments%ROWTYPE;
  v_res    text;
BEGIN
  IF p_received IS NULL OR length(coalesce(v_reason, '')) > 300 OR (NOT p_received AND length(coalesce(v_reason, '')) < 3) THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO p FROM core.payments WHERE id = p_payment AND psp = 'havale';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bekleyen havale yok' USING ERRCODE = 'P0002';
  END IF;
  IF p.owner_id = v_me OR p.actor_id = v_me THEN
    RAISE EXCEPTION 'kendi havaleni onaylayamazsin' USING ERRCODE = '42501';
  END IF;
  IF p_received AND p_amount_kurus IS DISTINCT FROM p.amount_kurus THEN
    RAISE EXCEPTION 'havale tutari siparisle ayni degil' USING ERRCODE = '22023';
  END IF;
  v_res := core.payment_settle(p.merchant_oid, p_received, CASE WHEN p_received THEN p.amount_kurus END,
                               CASE WHEN p_received THEN 'havale:' || p.pay_code END, coalesce('havale: ' || v_reason, 'havale'));
  IF v_res NOT IN ('succeeded', 'failed') THEN       -- başka yönetici daha önce karar vermiş
    RAISE EXCEPTION 'bekleyen havale yok' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, CASE WHEN p_received THEN 'transfer.confirm' ELSE 'transfer.reject' END, 'payment', p.id,
                               coalesce(v_reason, 'havale hesaba geçti'),
                               jsonb_build_object('code', p.pay_code, 'amount_kurus', p.amount_kurus));
  RETURN v_res;
END $$;

-- İade: gönderildi (sonuç yazılır) ya da yapılamadı (kredi aynı partiye geri yazılır).
CREATE OR REPLACE FUNCTION core.admin_transfer_refund(p_op uuid, p_sent boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.admin_need('finance');
  r     record;
  v_res text;
BEGIN
  IF p_sent IS NULL OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT o.*, p.pay_code, p.actor_id INTO r FROM core.transfer_refunds_open() o JOIN core.payments p ON p.id = o.payment_id WHERE o.op_id = p_op;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bekleyen iade yok' USING ERRCODE = 'P0002';
  END IF;
  IF r.owner_id = v_me OR r.actor_id = v_me THEN
    RAISE EXCEPTION 'kendi iadeni onaylayamazsin' USING ERRCODE = '42501';
  END IF;
  v_res := core.card_refund_settle(p_op, p_sent, CASE WHEN p_sent THEN 'havale-iade:' || r.pay_code END);
  UPDATE core.jobs SET status = 'done', locked_at = NULL, locked_by = NULL WHERE id = r.job_id;
  PERFORM core.admin_write_log(v_me, CASE WHEN p_sent THEN 'transfer.refund_sent' ELSE 'transfer.refund_failed' END, 'payment',
                               r.payment_id, btrim(p_reason), jsonb_build_object('code', r.pay_code, 'amount_kurus', r.amount_kurus));
  RETURN v_res;
END $$;

-- 073'teki sayaç + müşterinin "gönderdim" dediği havaleler ve bekleyen iadeler.
CREATE OR REPLACE FUNCTION core.admin_settings_waiting() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'finance' = ANY (core.admin_me()) THEN
    (SELECT count(*)::int FROM core.nodes WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')
        AND attributes ? 'pending' AND (attributes #>> '{pending,by}')::uuid <> core.current_owner())
    + (SELECT count(*)::int FROM core.payments WHERE psp = 'havale' AND status IN ('created', 'expired') AND payer_sent_at IS NOT NULL
         AND created_at > now() - interval '60 days' AND owner_id <> core.current_owner())
    + (SELECT count(*)::int FROM core.transfer_refunds_open() WHERE owner_id <> core.current_owner()) ELSE 0 END
$$;

-- ---------------------------------------------------------------------------
-- 5. Ödeme işçisi (058): havaleyi kuruluşa sormaz, iadesini kuruluşa göndermez
-- ---------------------------------------------------------------------------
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
       AND NOT EXISTS (SELECT 1 FROM core.payments h WHERE h.id = (j.payload ->> 'payment_id')::uuid AND h.psp = 'havale')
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

CREATE OR REPLACE FUNCTION core.payments_unsettled(p_limit integer DEFAULT 50)
RETURNS TABLE (psp text, merchant_oid text, amount_kurus integer, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.psp, p.merchant_oid, p.amount_kurus, p.created_at FROM core.payments p
   WHERE p.status IN ('created', 'expired') AND p.created_at < now() - interval '5 minutes'
     AND p.created_at > now() - interval '3 days' AND p.psp <> 'havale'
   ORDER BY p.created_at
   LIMIT least(greatest(coalesce(p_limit, 50), 1), 500)
$$;

-- ---------------------------------------------------------------------------
-- 6. Yetkiler
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.payment_transfer_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_rules_log(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.transfer_refunds_open() FROM PUBLIC;
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['core.transfer_account()', 'core.transfer_start(text, integer, jsonb, text)', 'core.transfer_mark(text, boolean)',
                           'core.admin_transfers()', 'core.admin_transfer_decide(uuid, boolean, integer, text)',
                           'core.admin_transfer_refund(uuid, boolean, text)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;

RESET ROLE;
COMMIT;
