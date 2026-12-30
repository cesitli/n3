-- =============================================================================
-- 134 — Yönetimden müşteri ödemesi (Anayasa 7; 055, 074 ve 133'ün devamı). Yalnız finans yöneticisi.
--
-- İki yol, ikisinde de kredi ve fatura her zamanki gibi yazılır (core.payment_settle, fatura işi):
--
--   1. Ödeme isteği (bağlantı): yönetici müşterinin cep numarasını, tutarı ve açıklamayı yazar. Numara saklanmaz,
--      yalnız özeti (HMAC). Bu numarayı doğrulamış hesap Kredim'de isteği görür ve ödeme kuruluşunun formuyla
--      kendisi öder; kart bilgisi kimseye gelmez. Hesap henüz yoksa müşteri bu numarayla giriş yapınca görür.
--      Tutar paket olmak zorunda değildir ama yükleme üst sınırları (055) aynen geçerlidir. Paket hediyesi ve
--      hakları verilmez (purpose = 'request'). Tek yönetici açabilir: para müşteriden gelir, müşteri onaylar.
--   2. Elle ödeme kaydı: nakit ya da bankaya doğrudan gelen para. Bir finans yöneticisi önerir (hesap, tutar,
--      şekil, tarih, banka/makbuz numarası, fatura bilgisi), başka bir finans yöneticisi onaylar (iki kişi; hesap
--      sahibi de onaylayamaz). Onayda ödeme kaydı psp = 'havale' olarak açılır ve hemen işlenir: iadesi havale
--      iadesi gibi yönetimden elle kapatılır, ödeme işçisi kuruluşa sormaz (074).
--
--   core.payment_requests_mine()                       Kredim: bu hesabın açık ödeme istekleri
--   core.payment_request_start(istek, psp, sipariş, tutar, fatura)
--                                                      ödeme kaydı (payment_start'ın denetimleri; paket yerine istek)
--   core.admin_pay_requests()                          yönetim listesi
--   core.admin_pay_request_create(numara özeti, tutar, açıklama, gün)
--   core.admin_pay_request_cancel(istek, gerekçe)
--   core.admin_manual_propose(numara özeti, tutar, şekil, tarih, referans, gönderen, fatura, açıklama)
--   core.admin_manual_decide(istek, karar, gerekçe)
--
-- Her yönetici işlemi denetim izine yazılır; numara, açıklama, ad ve adres yazılmaz.
--
-- Çalıştırma (depo kökünden, 133'ten sonra; tekrar çalıştırılabilir). 055 ya da 074 yeniden çalıştırılırsa bu da:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/134_payment_requests.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Kayıt
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.payment_requests (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  kind          text NOT NULL CHECK (kind IN ('link', 'manual')),
  phone_hmac    bytea NOT NULL CHECK (octet_length(phone_hmac) = 32),
  owner_id      uuid REFERENCES core.nodes(id),          -- elle: önerirken bulunan hesap; bağlantı: ödeyen hesap
  amount_kurus  integer NOT NULL CHECK (amount_kurus > 0),
  note          text NOT NULL CHECK (length(note) BETWEEN 3 AND 200),
  status        text NOT NULL,
  method        text CHECK (method IN ('nakit', 'havale')),
  received_on   date,
  reference     text CHECK (length(reference) BETWEEN 1 AND 100),
  payer         text CHECK (length(payer) BETWEEN 2 AND 140),
  billing       jsonb,
  expires_at    timestamptz,
  created_by    uuid NOT NULL REFERENCES core.nodes(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  decided_by    uuid REFERENCES core.nodes(id),
  decided_at    timestamptz,
  decide_reason text CHECK (length(decide_reason) <= 300),
  payment_id    uuid REFERENCES core.payments(id),
  CONSTRAINT payment_requests_kind_chk CHECK (
    (kind = 'link' AND status IN ('open', 'paid', 'cancelled') AND expires_at IS NOT NULL)
    OR (kind = 'manual' AND status IN ('proposed', 'approved', 'rejected') AND owner_id IS NOT NULL
        AND method IS NOT NULL AND received_on IS NOT NULL AND payer IS NOT NULL AND billing IS NOT NULL)),
  CONSTRAINT payment_requests_paid_chk CHECK (status NOT IN ('paid', 'approved') OR payment_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS payment_requests_phone_idx ON core.payment_requests (phone_hmac) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS payment_requests_created_idx ON core.payment_requests (created_at DESC);
ALTER TABLE core.payment_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.payment_requests FORCE ROW LEVEL SECURITY;      -- politika yok: yalnız aşağıdaki fonksiyonlarla

ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS request_id uuid REFERENCES core.payment_requests(id);
CREATE INDEX IF NOT EXISTS payments_request_idx ON core.payments (request_id) WHERE request_id IS NOT NULL;

-- Ödemenin amacı: 'request' (yöneticinin isteği ya da elle kaydı; paket hediyesi ve hakkı yok)
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
            WHERE conrelid = 'core.payments'::regclass AND contype = 'c'
              AND pg_get_constraintdef(oid) LIKE '%purpose = ANY%' AND conname <> 'payments_purpose_chk'
  LOOP
    EXECUTE format('ALTER TABLE core.payments DROP CONSTRAINT %I', c);
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'payments_purpose_chk') THEN
    ALTER TABLE core.payments ADD CONSTRAINT payments_purpose_chk CHECK (purpose IN ('topup', 'topup_spend', 'request'));
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 2. İç yardımcılar (055 payment_start ve 074 transfer_start ile aynı kurallar)
-- ---------------------------------------------------------------------------
-- Fatura bilgisi: asgari (bireyde TCKN istenmez), kurumda unvan + 10 haneli VKN + vergi dairesi.
CREATE OR REPLACE FUNCTION core.billing_valid(p_billing jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p_billing) IS NOT DISTINCT FROM 'object' AND NOT core.has_hidden_chars(p_billing::text)
     AND length(btrim(coalesce(p_billing ->> 'name', ''))) BETWEEN 2 AND 200
     AND coalesce(p_billing ->> 'kind', '') IN ('person', 'company')
     AND NOT (p_billing ->> 'kind' = 'company' AND (coalesce(p_billing ->> 'tax_id', '') !~ '^[0-9]{10}$'
                                                OR length(btrim(coalesce(p_billing ->> 'tax_office', ''))) NOT BETWEEN 2 AND 80))
     AND NOT EXISTS (SELECT 1 FROM jsonb_object_keys(p_billing) k
                      WHERE k NOT IN ('kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'city'))
$$;

-- Yükleme üst sınırları (7.8): tek yükleme, günlük, aylık, bakiye. Hesap kilidi altında çağrılır.
CREATE OR REPLACE FUNCTION core.credit_limits_check(p_owner uuid, p_amount integer, p_rules jsonb) RETURNS void
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_day   timestamptz := date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_month timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_pend  bigint;
BEGIN
  SELECT coalesce(sum(amount_kurus) FILTER (WHERE status = 'created' AND expires_at > now()), 0) INTO v_pend
    FROM core.payments WHERE owner_id = p_owner;
  IF p_amount > (p_rules ->> 'max_topup_kurus')::bigint
     OR p_amount + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                     WHERE owner_id = p_owner AND created_at >= v_day
                       AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (p_rules ->> 'daily_topup_kurus')::bigint
     OR p_amount + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                     WHERE owner_id = p_owner AND created_at >= v_month
                       AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (p_rules ->> 'monthly_topup_kurus')::bigint
     OR core.credit_available(p_owner) + v_pend + p_amount > (p_rules ->> 'max_balance_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
END $$;

-- Açıklama metni: 3–200 harf, gizli karakter yok
CREATE OR REPLACE FUNCTION core.pay_request_text(p text, p_min integer, p_max integer) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE v text := btrim(regexp_replace(coalesce(p, ''), '\s+', ' ', 'g'));
BEGIN
  IF length(v) NOT BETWEEN p_min AND p_max OR core.has_hidden_chars(v) THEN
    RAISE EXCEPTION 'gecersiz metin' USING ERRCODE = '22023';
  END IF;
  RETURN v;
END $$;

-- Bu kişi (ya da işletme hesabında işlem yapan kişi) bu numarayı doğrulamış mı
CREATE OR REPLACE FUNCTION core.pay_request_phone_mine(p_hmac bytea) RETURNS boolean
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM core.identities i
                  WHERE i.kind = 'phone' AND i.verified_at IS NOT NULL AND i.value_hmac = p_hmac
                    AND i.owner_id IN (core.current_owner(), core.current_actor()))
$$;

-- ---------------------------------------------------------------------------
-- 3. Müşteri: açık istekler ve ödeme kaydı
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payment_requests_mine() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'amount_kurus', r.amount_kurus, 'note', r.note,
                                               'expires_at', r.expires_at) ORDER BY r.created_at), '[]')
    FROM core.payment_requests r
   WHERE r.kind = 'link' AND r.status = 'open' AND r.expires_at > now() AND core.pay_request_phone_mine(r.phone_hmac)
$$;

-- payment_start (055) ile aynı denetimler; farkı: tutar paketten değil, açık istekten gelir.
CREATE OR REPLACE FUNCTION core.payment_request_start(p_request uuid, p_psp text, p_merchant_oid text,
                                                      p_amount_kurus integer, p_billing jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_actor uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules jsonb := core.credit_rules();
  r       core.payment_requests%ROWTYPE;
  v_id    uuid;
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
  IF p_psp IS NULL OR p_psp !~ '^[a-z][a-z0-9_]{1,19}$' OR p_psp = 'havale'
     OR p_merchant_oid IS NULL OR p_merchant_oid !~ '^[A-Za-z0-9]{8,64}$' THEN
    RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO r FROM core.payment_requests WHERE id = p_request AND kind = 'link';
  IF NOT FOUND OR r.status <> 'open' OR r.expires_at <= now() OR NOT core.pay_request_phone_mine(r.phone_hmac) THEN
    RAISE EXCEPTION 'odeme istegi yok' USING ERRCODE = 'P0002';
  END IF;
  IF p_amount_kurus IS DISTINCT FROM r.amount_kurus THEN
    RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
  END IF;
  IF NOT core.billing_valid(p_billing) THEN
    RAISE EXCEPTION 'fatura bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(v_me);
  PERFORM core.credit_limits_check(v_me, r.amount_kurus, v_rules);
  INSERT INTO core.payments (owner_id, actor_id, psp, merchant_oid, amount_kurus, purpose, billing, vat_rate,
                             terms_version, expires_at, request_id)
  VALUES (v_me, v_actor, p_psp, p_merchant_oid, r.amount_kurus, 'request', p_billing, (v_rules ->> 'vat_rate')::numeric,
          v_rules ->> 'terms_version', now() + make_interval(mins => coalesce((v_rules ->> 'payment_ttl_minutes')::int, 30)),
          r.id)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Ödeme geçerli olunca istek kapanır (süresi geçmiş ya da iptal edilmiş olsa da: para alınmıştır).
CREATE OR REPLACE FUNCTION core.payments_request_paid() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.payment_requests SET status = 'paid', payment_id = NEW.id, owner_id = NEW.owner_id
   WHERE id = NEW.request_id AND kind = 'link' AND status <> 'paid';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS payments_request_paid ON core.payments;
CREATE TRIGGER payments_request_paid AFTER UPDATE OF status ON core.payments
  FOR EACH ROW WHEN (NEW.status = 'succeeded' AND OLD.status IS DISTINCT FROM 'succeeded' AND NEW.request_id IS NOT NULL)
  EXECUTE FUNCTION core.payments_request_paid();

-- ---------------------------------------------------------------------------
-- 4. Yönetim (finance)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_pay_requests() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    'links', (SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.open DESC, x.created_at DESC), '[]') FROM (
        SELECT r.id, r.amount_kurus, r.note, r.status, r.created_at, r.expires_at,
               r.status = 'open' AND r.expires_at > now() AS open, r.status = 'open' AND r.expires_at <= now() AS late,
               core.admin_name(r.created_by) AS by_name, r.created_by = v_me AS mine,
               EXISTS (SELECT 1 FROM core.identities i WHERE i.kind = 'phone' AND i.verified_at IS NOT NULL
                          AND i.value_hmac = r.phone_hmac) AS account,
               p.settled_at AS paid_at, p.merchant_oid AS oid
          FROM core.payment_requests r LEFT JOIN core.payments p ON p.id = r.payment_id
         WHERE r.kind = 'link' AND (r.status = 'open' OR r.created_at > now() - interval '60 days')
         ORDER BY r.status = 'open' DESC, r.created_at DESC LIMIT 60) x),
    'manual', (SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.status = 'proposed' DESC, x.created_at DESC), '[]') FROM (
        SELECT r.id, r.amount_kurus, r.note, r.status, r.method, r.received_on, r.reference, r.payer,
               r.billing ->> 'name' AS billing_name, r.billing ->> 'kind' AS billing_kind, r.created_at,
               core.admin_name(r.created_by) AS by_name, r.created_by = v_me AS mine, r.owner_id = v_me AS own,
               core.admin_name(r.owner_id) AS account_name,
               core.admin_name(r.decided_by) AS decided_name, r.decided_at, r.decide_reason, p.pay_code AS code
          FROM core.payment_requests r LEFT JOIN core.payments p ON p.id = r.payment_id
         WHERE r.kind = 'manual' AND (r.status = 'proposed' OR r.created_at > now() - interval '60 days')
         ORDER BY r.status = 'proposed' DESC, r.created_at DESC LIMIT 60) x));
END $$;

CREATE OR REPLACE FUNCTION core.admin_pay_request_create(p_phone_hmac bytea, p_amount_kurus integer, p_note text,
                                                         p_days integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.admin_need('finance');
  v_rules jsonb := core.credit_rules();
  v_note  text := core.pay_request_text(p_note, 3, 200);
  v_id    uuid;
BEGIN
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF octet_length(p_phone_hmac) IS DISTINCT FROM 32 OR p_days IS NULL OR p_days NOT BETWEEN 1 AND 30
     OR p_amount_kurus IS NULL OR p_amount_kurus <= 0 THEN
    RAISE EXCEPTION 'gecersiz istek' USING ERRCODE = '22023';
  END IF;
  IF p_amount_kurus > (v_rules ->> 'max_topup_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  IF (SELECT count(*) FROM core.payment_requests WHERE phone_hmac = p_phone_hmac AND status = 'open' AND expires_at > now()) >= 5 THEN
    RAISE EXCEPTION 'acik istek siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.payment_requests (kind, phone_hmac, amount_kurus, note, status, expires_at, created_by)
  VALUES ('link', p_phone_hmac, p_amount_kurus, v_note, 'open', now() + make_interval(days => p_days), v_me)
  RETURNING id INTO v_id;
  PERFORM core.admin_write_log(v_me, 'payrequest.create', 'payment_request', v_id, 'odeme istegi acildi',
                               jsonb_build_object('amount_kurus', p_amount_kurus, 'days', p_days));
  RETURN jsonb_build_object('id', v_id, 'account', EXISTS (SELECT 1 FROM core.identities i WHERE i.kind = 'phone'
                                                             AND i.verified_at IS NOT NULL AND i.value_hmac = p_phone_hmac));
END $$;

CREATE OR REPLACE FUNCTION core.admin_pay_request_cancel(p_request uuid, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  v_r  text := btrim(coalesce(p_reason, ''));
BEGIN
  IF length(v_r) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  UPDATE core.payment_requests SET status = 'cancelled', decided_by = v_me, decided_at = now(), decide_reason = v_r
   WHERE id = p_request AND kind = 'link' AND status = 'open';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'acik istek yok' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'payrequest.cancel', 'payment_request', p_request, v_r, '{}'::jsonb);
  RETURN 'cancelled';
END $$;

-- Elle kayıt önerisi: hesap numarayla bulunur (telefonu doğrulanmış kişi hesabı). Kendi hesabına öneremez.
CREATE OR REPLACE FUNCTION core.admin_manual_propose(p_phone_hmac bytea, p_amount_kurus integer, p_method text,
                                                     p_received_on date, p_reference text, p_payer text,
                                                     p_billing jsonb, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.admin_need('finance');
  v_rules jsonb := core.credit_rules();
  v_note  text := core.pay_request_text(p_note, 3, 200);
  v_payer text := core.pay_request_text(p_payer, 2, 140);
  v_ref   text := nullif(btrim(coalesce(p_reference, '')), '');
  v_owner uuid;
  v_id    uuid;
BEGIN
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF p_method IS NULL OR p_method NOT IN ('nakit', 'havale') OR p_amount_kurus IS NULL OR p_amount_kurus <= 0
     OR p_received_on IS NULL OR p_received_on > (now() AT TIME ZONE 'Europe/Istanbul')::date
     OR p_received_on < (now() AT TIME ZONE 'Europe/Istanbul')::date - 60
     OR (v_ref IS NOT NULL AND (length(v_ref) > 100 OR core.has_hidden_chars(v_ref))) THEN
    RAISE EXCEPTION 'gecersiz istek' USING ERRCODE = '22023';
  END IF;
  IF NOT core.billing_valid(p_billing) THEN
    RAISE EXCEPTION 'fatura bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_amount_kurus > (v_rules ->> 'max_topup_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  SELECT n.id INTO v_owner FROM core.identities i JOIN core.nodes n ON n.id = i.owner_id
   WHERE i.kind = 'phone' AND i.verified_at IS NOT NULL AND i.value_hmac = p_phone_hmac AND core.credit_account_ok(n.id, NULL);
  IF v_owner IS NULL THEN
    RAISE EXCEPTION 'hesap yok' USING ERRCODE = 'P0002';
  END IF;
  IF v_owner = v_me THEN
    RAISE EXCEPTION 'kendi hesabina elle odeme yazamazsin' USING ERRCODE = '42501';
  END IF;
  INSERT INTO core.payment_requests (kind, phone_hmac, owner_id, amount_kurus, note, status, method, received_on,
                                     reference, payer, billing, created_by)
  VALUES ('manual', p_phone_hmac, v_owner, p_amount_kurus, v_note, 'proposed', p_method, p_received_on,
          v_ref, v_payer, p_billing, v_me)
  RETURNING id INTO v_id;
  PERFORM core.admin_write_log(v_me, 'manual.propose', 'payment_request', v_id, 'elle odeme kaydi onerildi',
                               jsonb_build_object('amount_kurus', p_amount_kurus, 'method', p_method, 'received_on', p_received_on));
  RETURN v_id;
END $$;

-- İkinci finans yöneticisinin kararı. Onayda ödeme kaydı açılır ve aynı işlemde işlenir (kredi + fatura işi).
CREATE OR REPLACE FUNCTION core.admin_manual_decide(p_request uuid, p_accept boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.admin_need('finance');
  v_rules jsonb := core.credit_rules();
  v_r     text := nullif(btrim(coalesce(p_reason, '')), '');
  r       core.payment_requests%ROWTYPE;
  v_abc   constant text := '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
  v_oid   text := 'N3' || upper(replace(gen_random_uuid()::text, '-', ''));
  v_code  text;
  v_b     bytea;
  v_pid   uuid;
  v_res   text;
BEGIN
  IF p_accept IS NULL OR length(coalesce(v_r, '')) > 300 OR (NOT p_accept AND length(coalesce(v_r, '')) < 3) THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO r FROM core.payment_requests WHERE id = p_request AND kind = 'manual' AND status = 'proposed' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bekleyen kayit yok' USING ERRCODE = 'P0002';
  END IF;
  IF r.created_by = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska yoneticiden' USING ERRCODE = '42501';
  END IF;
  IF r.owner_id = v_me THEN
    RAISE EXCEPTION 'kendi hesabina karar veremezsin' USING ERRCODE = '42501';
  END IF;
  IF NOT p_accept THEN
    UPDATE core.payment_requests SET status = 'rejected', decided_by = v_me, decided_at = now(), decide_reason = v_r
     WHERE id = r.id;
    PERFORM core.admin_write_log(v_me, 'manual.reject', 'payment_request', r.id, v_r, jsonb_build_object('amount_kurus', r.amount_kurus));
    RETURN 'rejected';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF NOT core.credit_account_ok(r.owner_id, NULL) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  PERFORM core.credit_lock(r.owner_id);
  PERFORM core.credit_limits_check(r.owner_id, r.amount_kurus, v_rules);
  LOOP
    v_b := uuid_send(gen_random_uuid());
    v_code := 'N3';
    FOR i IN 0..5 LOOP
      v_code := v_code || substr(v_abc, (get_byte(v_b, i) & 31) + 1, 1);
    END LOOP;
    EXIT WHEN NOT EXISTS (SELECT 1 FROM core.payments WHERE pay_code = v_code);
  END LOOP;
  INSERT INTO core.payments (owner_id, actor_id, psp, merchant_oid, amount_kurus, purpose, billing, vat_rate,
                             terms_version, expires_at, request_id, pay_code, payer_name)
  VALUES (r.owner_id, r.owner_id, 'havale', v_oid, r.amount_kurus, 'request', r.billing, (v_rules ->> 'vat_rate')::numeric,
          v_rules ->> 'terms_version', now() + interval '1 day', r.id, v_code, r.payer)
  RETURNING id INTO v_pid;
  v_res := core.payment_settle(v_oid, true, r.amount_kurus, 'elle:' || r.method || ':' || v_code, NULL);
  IF v_res <> 'succeeded' THEN
    RAISE EXCEPTION 'odeme islenemedi: %', v_res;
  END IF;
  UPDATE core.payment_requests SET status = 'approved', payment_id = v_pid, decided_by = v_me, decided_at = now(),
         decide_reason = v_r
   WHERE id = r.id;
  PERFORM core.admin_write_log(v_me, 'manual.approve', 'payment', v_pid, coalesce(v_r, 'elle odeme kaydi onaylandi'),
                               jsonb_build_object('request', r.id, 'code', v_code, 'amount_kurus', r.amount_kurus,
                                                  'method', r.method, 'proposed_by', r.created_by));
  RETURN 'approved';
END $$;

-- 074'teki sayaç + başkasının önerdiği elle ödeme kayıtları
CREATE OR REPLACE FUNCTION core.admin_settings_waiting() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'finance' = ANY (core.admin_me()) THEN
    (SELECT count(*)::int FROM core.nodes WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')
        AND attributes ? 'pending' AND (attributes #>> '{pending,by}')::uuid <> core.current_owner())
    + (SELECT count(*)::int FROM core.payments WHERE psp = 'havale' AND status IN ('created', 'expired') AND payer_sent_at IS NOT NULL
         AND created_at > now() - interval '60 days' AND owner_id <> core.current_owner())
    + (SELECT count(*)::int FROM core.transfer_refunds_open() WHERE owner_id <> core.current_owner())
    + (SELECT count(*)::int FROM core.payment_requests WHERE kind = 'manual' AND status = 'proposed'
         AND created_by <> core.current_owner() AND owner_id <> core.current_owner()) ELSE 0 END
$$;

-- ---------------------------------------------------------------------------
-- 5. Yetkiler
-- ---------------------------------------------------------------------------
REVOKE ALL ON core.payment_requests FROM PUBLIC;
REVOKE ALL ON FUNCTION core.billing_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_limits_check(uuid, integer, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.pay_request_text(text, integer, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.pay_request_phone_mine(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_request_paid() FROM PUBLIC;
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['core.payment_requests_mine()', 'core.payment_request_start(uuid, text, text, integer, jsonb)',
                           'core.admin_pay_requests()', 'core.admin_pay_request_create(bytea, integer, text, integer)',
                           'core.admin_pay_request_cancel(uuid, text)',
                           'core.admin_manual_propose(bytea, integer, text, date, text, text, jsonb, text)',
                           'core.admin_manual_decide(uuid, boolean, text)', 'core.admin_settings_waiting()'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;

RESET ROLE;
COMMIT;
