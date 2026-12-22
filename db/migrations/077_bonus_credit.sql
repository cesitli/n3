-- =============================================================================
-- 077 — Paketlerde hediye kredi (055, 075 ve 076'nın devamı; Anayasa 7.4 ve 7.15, v1.12).
--
-- Paket, ödenen tutardan fazla kredi verebilir: "packages" öğesine isteğe bağlı "bonus_kurus" eklenir (0 ile paketin
-- tutarı arasında; aynı iki kişilik onay).
--   * Ödenen kredi ve hediye ayrı partidir: 'topup' ödenen tutar kadar, 'bonus' hediye kadar. Fatura, KDV ve ödeme
--     kaydı yalnız ödenen tutardır; 1 kredi = 1 TL ödenen kısım için aynen geçerlidir.
--   * Hediye siparişin açıldığı andaki pakettir (core.payments.bonus_kurus). Paket sonra değişse de söz verilen gelir.
--     İstemci hediye tutarı veremez. Yalnız paket yüklemesinde verilir; tek bir ücretin doğrudan ödenmesinde (076) yoktur.
--   * Aynı yüklemede önce ödenen kredi, sonra hediye harcanır.
--   * Hediye paraya çevrilmez. Yüklemenin kalanı iade edilince kalan hediyesi iptal olur; iade yapılamazsa geri yazılır.
-- Hediyeyi iki tetikleyici yazar; böylece payment_start ve payment_settle'ın (055, 076) para mantığına dokunulmaz.
--
-- Çalıştırma (076'dan sonra; tekrar çalıştırılabilir). 055 ya da 075 yeniden çalıştırılırsa bu da çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/077_bonus_credit.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Kayıt: ödemede söz verilen hediye, defterde ayrı parti
-- ---------------------------------------------------------------------------
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS bonus_kurus integer NOT NULL DEFAULT 0;
ALTER TABLE core.payments DROP CONSTRAINT IF EXISTS payments_bonus_chk;
ALTER TABLE core.payments ADD CONSTRAINT payments_bonus_chk CHECK (bonus_kurus BETWEEN 0 AND amount_kurus);
ALTER TABLE core.credit_ledger DROP CONSTRAINT IF EXISTS credit_ledger_entry_kind_check;
ALTER TABLE core.credit_ledger ADD CONSTRAINT credit_ledger_entry_kind_check
  CHECK (entry_kind IN ('topup', 'bonus', 'hold', 'release', 'spend', 'refund', 'card_refund', 'expire', 'adjust'));
ALTER TABLE core.credit_ledger DROP CONSTRAINT IF EXISTS credit_ledger_bonus_chk;
ALTER TABLE core.credit_ledger ADD CONSTRAINT credit_ledger_bonus_chk
  CHECK (entry_kind <> 'bonus' OR (amount_kurus > 0 AND lot_id = id AND payment_id IS NOT NULL));
CREATE UNIQUE INDEX IF NOT EXISTS credit_ledger_bonus_once ON core.credit_ledger (payment_id) WHERE entry_kind = 'bonus';

-- ---------------------------------------------------------------------------
-- 2. Paket biçimi (075'teki denetim; farkı "bonus_kurus")
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_bonus_valid(p jsonb, p_amount integer) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(p) IS DISTINCT FROM 'number' THEN false
              ELSE (p #>> '{}')::numeric BETWEEN 0 AND p_amount AND (p #>> '{}')::numeric = floor((p #>> '{}')::numeric) END
$$;

CREATE OR REPLACE FUNCTION core.credit_packages_valid(p jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE e jsonb;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'array' OR jsonb_array_length(p) NOT BETWEEN 1 AND 8 THEN
    RETURN false;
  END IF;
  FOR e IN SELECT value FROM jsonb_array_elements(p) LOOP
    IF jsonb_typeof(e) <> 'object' OR NOT e ?& ARRAY['amount_kurus', 'open', 'notes']
       OR e - ARRAY['amount_kurus', 'open', 'notes', 'bonus_kurus'] <> '{}'::jsonb
       OR jsonb_typeof(e -> 'amount_kurus') <> 'number' OR jsonb_typeof(e -> 'open') <> 'boolean'
       OR jsonb_typeof(e -> 'notes') <> 'array' THEN
      RETURN false;
    END IF;
    IF (e ->> 'amount_kurus')::numeric NOT BETWEEN 100 AND 10000000
       OR (e ->> 'amount_kurus')::numeric <> floor((e ->> 'amount_kurus')::numeric)
       OR jsonb_array_length(e -> 'notes') > 6
       OR (e ? 'bonus_kurus' AND NOT coalesce(core.credit_bonus_valid(e -> 'bonus_kurus', (e ->> 'amount_kurus')::int), false))
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(e -> 'notes') n
                   WHERE jsonb_typeof(n) <> 'string' OR length(btrim(n #>> '{}')) NOT BETWEEN 2 AND 80
                      OR core.has_hidden_chars(n #>> '{}')) THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN (SELECT count(*) = count(DISTINCT (x ->> 'amount_kurus')::numeric) FROM jsonb_array_elements(p) x);
END $$;

-- ---------------------------------------------------------------------------
-- 3. Hediye: sipariş açılırken saptanır, ödeme geçerli olunca yazılır
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payments_bonus_set() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_rules jsonb := core.credit_rules();
BEGIN
  NEW.bonus_kurus := 0;
  IF NEW.purpose = 'topup' THEN
    NEW.bonus_kurus := coalesce((SELECT (e ->> 'bonus_kurus')::int FROM jsonb_array_elements(v_rules -> 'packages') e
                                  WHERE (e ->> 'open')::boolean AND (e ->> 'amount_kurus')::int = NEW.amount_kurus), 0);
  END IF;
  -- Hesaptaki en çok kredi sınırı hediyeyi de sayar (payment_start yalnız ödenen tutarı sayar).
  IF NEW.bonus_kurus > 0 AND core.credit_available(NEW.owner_id) + NEW.amount_kurus + NEW.bonus_kurus
       + (SELECT coalesce(sum(amount_kurus + bonus_kurus), 0) FROM core.payments
           WHERE owner_id = NEW.owner_id AND status = 'created' AND expires_at > now())
     > (v_rules ->> 'max_balance_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS payments_bonus_set ON core.payments;
CREATE TRIGGER payments_bonus_set BEFORE INSERT ON core.payments
  FOR EACH ROW EXECUTE FUNCTION core.payments_bonus_set();

-- payment_settle 'topup' satırını yazıp ödemeyi 'succeeded' yaptığında, aynı işlemde ve hesap kilidi altında.
CREATE OR REPLACE FUNCTION core.payments_bonus_give() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_lot uuid := uuidv7();
BEGIN
  INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id, lot_expires_at, idem_key)
  SELECT v_lot, NEW.owner_id, v_lot, v_lot, 'bonus', NEW.bonus_kurus, NEW.actor_id, NEW.id, t.lot_expires_at, 'bonus:' || NEW.id::text
    FROM core.credit_ledger t WHERE t.id = NEW.lot_id AND t.entry_kind = 'topup';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS payments_bonus_give ON core.payments;
CREATE TRIGGER payments_bonus_give AFTER UPDATE OF status ON core.payments
  FOR EACH ROW WHEN (NEW.status = 'succeeded' AND OLD.status IS DISTINCT FROM 'succeeded' AND NEW.bonus_kurus > 0)
  EXECUTE FUNCTION core.payments_bonus_give();

-- ---------------------------------------------------------------------------
-- 4. 055'teki işlevler; farkları yalnız hediye partisi
-- ---------------------------------------------------------------------------
-- Harcama sırası: aynı yüklemede önce ödenen kredi, sonra hediyesi.
CREATE OR REPLACE FUNCTION core.credit_open_lots(p_owner uuid)
RETURNS TABLE (lot_id uuid, remaining bigint, lot_expires_at timestamptz, created_at timestamptz)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT t.lot_id, s.remaining, t.lot_expires_at, t.created_at
    FROM core.credit_ledger t
    JOIN LATERAL (SELECT sum(l.amount_kurus) AS remaining FROM core.credit_ledger l WHERE l.lot_id = t.lot_id) s ON true
   WHERE t.owner_id = p_owner AND t.entry_kind IN ('topup', 'bonus') AND s.remaining > 0
     AND (t.lot_expires_at IS NULL OR t.lot_expires_at > now())
   ORDER BY t.lot_expires_at NULLS LAST, t.created_at, (t.entry_kind = 'bonus'), t.lot_id
$$;

CREATE OR REPLACE FUNCTION core.credit_expire_due() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer := 0;
  t   record;
  v_left bigint;
BEGIN
  FOR t IN SELECT id, owner_id FROM core.credit_ledger
            WHERE entry_kind IN ('topup', 'bonus') AND lot_expires_at IS NOT NULL AND lot_expires_at <= now()
            ORDER BY lot_expires_at LIMIT 1000 LOOP
    PERFORM core.credit_lock(t.owner_id);
    SELECT sum(amount_kurus) INTO v_left FROM core.credit_ledger WHERE lot_id = t.id;
    IF v_left > 0 THEN
      INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, reason)
      VALUES (t.owner_id, uuidv7(), t.id, 'expire', -v_left::int, 'gecerlilik suresi doldu');
      v_n := v_n + 1;
    END IF;
  END LOOP;
  RETURN v_n;
END $$;

CREATE OR REPLACE FUNCTION core.card_refund_request(p_lot uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_actor  uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules  jsonb := core.credit_rules();
  v_month  timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_left   bigint;
  v_op     uuid := uuidv7();
  t        core.credit_ledger%ROWTYPE;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT * INTO t FROM core.credit_ledger WHERE id = p_lot AND owner_id = v_me AND entry_kind = 'topup';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'parti bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF t.created_at + make_interval(days => coalesce((v_rules ->> 'refund_window_days')::int, 0)) < now() THEN
    RAISE EXCEPTION 'iade suresi gecti' USING ERRCODE = 'N3K06';
  END IF;
  IF (SELECT count(DISTINCT op_id) FROM core.credit_ledger
       WHERE owner_id = v_me AND entry_kind = 'card_refund' AND created_at >= v_month)
     >= coalesce((v_rules ->> 'refunds_per_month')::int, 0) THEN
    RAISE EXCEPTION 'aylik iade siniri doldu' USING ERRCODE = 'N3K06';
  END IF;
  PERFORM core.credit_release_expired_for(v_me);
  SELECT sum(amount_kurus) INTO v_left FROM core.credit_ledger WHERE lot_id = p_lot;
  IF v_left <= 0 THEN
    RAISE EXCEPTION 'iade edilecek kredi yok' USING ERRCODE = 'N3K01';
  END IF;
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id, idem_key)
  VALUES (v_me, v_op, p_lot, 'card_refund', -v_left::int, v_actor, t.payment_id, 'card_refund:' || v_op::text);
  -- Paranın iadesiyle aynı yüklemenin kalan hediyesi iptal olur (payment_id yazılmaz: para hareketi değildir).
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, ref_op_id, reason)
  SELECT v_me, uuidv7(), b.lot_id, 'adjust', -s.kalan::int, v_actor, v_op, 'iade edilen yüklemenin hediye kredisi'
    FROM core.credit_ledger b JOIN LATERAL (SELECT sum(l.amount_kurus) AS kalan FROM core.credit_ledger l WHERE l.lot_id = b.lot_id) s ON true
   WHERE b.payment_id = t.payment_id AND b.entry_kind = 'bonus' AND s.kalan > 0;
  UPDATE core.payments SET refunded_kurus = refunded_kurus + v_left::int WHERE id = t.payment_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (v_me, 'psp_refund', jsonb_build_object('payment_id', t.payment_id, 'op_id', v_op, 'amount_kurus', v_left));
  RETURN v_op;
END $$;

CREATE OR REPLACE FUNCTION core.card_refund_settle(p_op uuid, p_ok boolean, p_psp_ref text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r core.credit_ledger%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.credit_ledger WHERE op_id = p_op AND entry_kind = 'card_refund';
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  PERFORM core.credit_lock(r.owner_id);
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = r.owner_id AND channel = 'credit'
                AND external_ref_id = 'card_refund:' || p_op::text) THEN
    RETURN 'duplicate';
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, ref_op_id, reason)
    VALUES (r.owner_id, uuidv7(), r.lot_id, 'adjust', -r.amount_kurus, r.payment_id, p_op, 'iade yapılamadı');
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, ref_op_id, reason)
    SELECT l.owner_id, uuidv7(), l.lot_id, 'adjust', -l.amount_kurus, p_op, 'iade yapılamadı, hediye kredi geri yazıldı'
      FROM core.credit_ledger l JOIN core.credit_ledger b ON b.id = l.lot_id AND b.entry_kind = 'bonus'
     WHERE l.ref_op_id = p_op AND l.entry_kind = 'adjust' AND l.amount_kurus < 0;
    UPDATE core.payments SET refunded_kurus = refunded_kurus + r.amount_kurus WHERE id = r.payment_id;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id)
  VALUES (r.owner_id, 'system', 'credit', 'internal', CASE WHEN p_ok THEN 'card_refund_done' ELSE 'card_refund_failed' END,
          jsonb_build_object('op_id', p_op, 'amount_kurus', -r.amount_kurus, 'psp_ref', left(p_psp_ref, 200)), true,
          'card_refund:' || p_op::text);
  RETURN CASE WHEN p_ok THEN 'done' ELSE 'restored' END;
END $$;

CREATE OR REPLACE FUNCTION core.credit_audit()
RETURNS TABLE (check_name text, ref uuid, detail text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT 'lot_negative', lot_id, sum(amount_kurus)::text FROM core.credit_ledger GROUP BY lot_id HAVING sum(amount_kurus) < 0
  UNION ALL
  SELECT 'hold_closed_twice', ref_op_id, count(DISTINCT op_id)::text FROM core.credit_ledger
   WHERE entry_kind = 'release' GROUP BY ref_op_id HAVING count(DISTINCT op_id) > 1
  UNION ALL
  SELECT 'spend_without_release', s.ref_op_id, NULL FROM core.credit_ledger s
   WHERE s.entry_kind = 'spend' AND s.ref_op_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM core.credit_ledger r WHERE r.op_id = s.op_id AND r.entry_kind = 'release' AND r.lot_id = s.lot_id)
  UNION ALL
  SELECT 'topup_without_payment', l.id, NULL FROM core.credit_ledger l
    LEFT JOIN core.payments p ON p.id = l.payment_id
   WHERE l.entry_kind = 'topup' AND (p.id IS NULL OR p.status <> 'succeeded' OR p.amount_kurus <> l.amount_kurus
                                     OR p.lot_id IS DISTINCT FROM l.id)
  UNION ALL
  SELECT 'payment_without_topup', p.id, NULL FROM core.payments p
   WHERE p.status = 'succeeded' AND NOT EXISTS (SELECT 1 FROM core.credit_ledger l WHERE l.payment_id = p.id AND l.entry_kind = 'topup')
  UNION ALL
  SELECT 'payment_bonus', p.id, p.bonus_kurus::text FROM core.payments p
    LEFT JOIN core.credit_ledger b ON b.payment_id = p.id AND b.entry_kind = 'bonus'
   WHERE coalesce(b.amount_kurus, 0) <> CASE WHEN p.status = 'succeeded' THEN p.bonus_kurus ELSE 0 END
  UNION ALL
  SELECT 'payment_review', p.id, p.failure FROM core.payments p WHERE p.status = 'review'
  UNION ALL
  SELECT 'invoice_late', p.id, p.invoice_status FROM core.payments p
   WHERE p.status = 'succeeded' AND p.invoice_status IN ('pending', 'failed') AND p.settled_at < now() - interval '6 days'
  UNION ALL
  SELECT 'refund_over_paid', p.id, p.refunded_kurus::text FROM core.payments p WHERE p.refunded_kurus > coalesce(p.paid_kurus, 0)
$$;

CREATE OR REPLACE FUNCTION core.admin_credit_report() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    -- Yükümlülük yalnız parası alınmış kredidir; hediye ayrı gösterilir
    'liability_kurus', (SELECT coalesce(sum(l.amount_kurus), 0) FROM core.credit_ledger l
                         WHERE NOT EXISTS (SELECT 1 FROM core.credit_ledger b WHERE b.id = l.lot_id AND b.entry_kind = 'bonus')),
    'bonus_kurus', (SELECT coalesce(sum(l.amount_kurus), 0) FROM core.credit_ledger l
                     WHERE EXISTS (SELECT 1 FROM core.credit_ledger b WHERE b.id = l.lot_id AND b.entry_kind = 'bonus')),
    'topup_12m_kurus', (SELECT coalesce(sum(amount_kurus), 0) FROM core.credit_ledger
                         WHERE entry_kind = 'topup' AND created_at >= now() - interval '12 months'),
    'spend_month_kurus', (SELECT coalesce(-sum(amount_kurus), 0) FROM core.credit_ledger l
                           WHERE entry_kind IN ('spend', 'refund')
                             AND NOT EXISTS (SELECT 1 FROM core.credit_ledger b WHERE b.id = l.lot_id AND b.entry_kind = 'bonus')
                             AND created_at >= date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'),
    'card_refund_month_kurus', (SELECT coalesce(-sum(amount_kurus), 0) FROM core.credit_ledger
                                 WHERE entry_kind IN ('card_refund', 'adjust') AND payment_id IS NOT NULL
                                   AND created_at >= date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'),
    'payments_review', (SELECT count(*) FROM core.payments WHERE status = 'review'),
    'invoices_pending', (SELECT count(*) FROM core.payments WHERE status = 'succeeded' AND invoice_status IN ('pending', 'failed')),
    'audit_issues', (SELECT count(*) FROM core.credit_audit()));
END $$;

-- ---------------------------------------------------------------------------
-- 5. Yetkiler (CREATE OR REPLACE eskileri korur; yenileri kapalı)
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.credit_bonus_valid(jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_bonus_set() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payments_bonus_give() FROM PUBLIC;

RESET ROLE;
COMMIT;
