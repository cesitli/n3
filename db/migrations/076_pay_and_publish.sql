-- =============================================================================
-- 076 — Ücretli adımı paket almadan ödeme (055, 072 ve 074'ün devamı; Anayasa 7.5 "yükle ve hemen harca").
--
-- İlan yayınlarken kredi yetiyorsa ücret krediden düşer (072). Yetmiyorsa kullanıcı aynı adımda yalnız o ücreti
-- kartla ya da havaleyle öder: ödeme kaydı 'topup_spend' olur. Ödeme gelince (kuruluşun imzalı bildirimi ya da
-- finans yöneticisinin havale onayı) core.payment_settle aynı işlemde krediyi yazar, ücreti düşer, fatura işini
-- açar ve ilanı yayına alır. Hiçbiri yarım kalmaz.
--
-- Yayınlanacak içerik, kullanıcının ödemeden önce gördüğü ve onayladığı önizlemedir: işin constraints'inde
-- "on_payment" altında durur ({"name", "attributes", "days"}); iş silinince o da silinir, ödeme kaydına kopyalanmaz.
-- İş bu arada kapandıysa, ilan zaten yayındaysa ya da fiyat değiştiyse ücret düşülmez; ödenen tutar kredi olarak kalır.
--
-- 082: işletme sayfasının yayını ve sayfadaki formlar (randevu, kiralama) da aynı yoldan ödenir. on_payment.price_key
-- hangi ücretin beklendiğini söyler; başka bir ücretin parası gelirse bu iş yayına girmez. on_payment.what = 'form'
-- ise yeni kayıt açılmaz: yayındaki sayfanın kapalı duran formu (attributes.form_locked) açılır.
--
-- Çalıştırma (074'ten sonra; tekrar çalıştırılabilir). 055 ya da 074 yeniden çalıştırılırsa bu da çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/076_pay_and_publish.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Yayın (yalnız payment_settle çağırır)
CREATE OR REPLACE FUNCTION core.paid_publish_ready(p_owner uuid, p_intent uuid, p_key text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE i core.intents%ROWTYPE;
BEGIN
  SELECT * INTO i FROM core.intents WHERE id = p_intent AND owner_id = p_owner FOR UPDATE;
  RETURN FOUND AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled')
     AND coalesce(jsonb_typeof(i.constraints -> 'on_payment'), '') = 'object'
     -- 082 öncesi başlatılmış ödemede price_key yoktur: o zaman yalnız ilan ücreti vardı
     AND coalesce(i.constraints #>> '{on_payment,price_key}', 'listing_fee') = p_key
     AND (i.kind = 'offer_booking' OR coalesce(i.constraints ->> 'sensitive_flag', 'false') = 'false')
     AND (coalesce(i.constraints #>> '{on_payment,what}', '') = 'form') = EXISTS (SELECT 1 FROM core.nodes n
                      WHERE n.id::text = i.constraints ->> 'listing_id' AND n.owner_id = p_owner AND n.kind = 'listing'
                        AND n.status = 'active' AND (n.attributes ->> 'expires_at')::timestamptz > now());
END $$;

CREATE OR REPLACE FUNCTION core.paid_publish(p_owner uuid, p_intent uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_snap  jsonb := (SELECT constraints -> 'on_payment' FROM core.intents WHERE id = p_intent AND owner_id = p_owner);
  v_until timestamptz := now() + make_interval(days => (v_snap ->> 'days')::int);
  v_id    uuid;
BEGIN
  IF v_snap ->> 'what' = 'form' THEN
    -- Kapalı duran formun son kaydedilen hali açılır; `extend` ise sayfa da ödenen süre boyunca yayında kalır
    UPDATE core.nodes n
       SET attributes = (n.attributes - 'form_locked') || coalesce(n.attributes -> 'form_locked', '{}')
                        || jsonb_build_object('form_until', v_until)
                        || CASE WHEN coalesce((v_snap ->> 'extend')::boolean, false)
                                THEN jsonb_build_object('expires_at', greatest((n.attributes ->> 'expires_at')::timestamptz, v_until))
                                ELSE '{}' END
      FROM core.intents i
     WHERE i.id = p_intent AND i.owner_id = p_owner AND n.id::text = i.constraints ->> 'listing_id' AND n.owner_id = p_owner
    RETURNING n.id INTO STRICT v_id;
    UPDATE core.intents SET constraints = constraints - 'on_payment',
           ttl_expires_at = greatest(ttl_expires_at, (SELECT (attributes ->> 'expires_at')::timestamptz + interval '30 days' FROM core.nodes WHERE id = v_id))
     WHERE id = p_intent;
    INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
    VALUES (p_owner, p_intent, 'system', 'app', 'internal', 'page_form_opened',
            jsonb_build_object('listing_id', v_id, 'until', v_until, 'by', 'payment'));
    RETURN v_id;
  END IF;
  IF v_snap ? 'listing_id' THEN      -- süresi bitmiş sayfa (084): aynı kayıt, aynı adres ve yorumlarla yeniden açılır
    UPDATE core.nodes SET name = v_snap ->> 'name', city = v_snap ->> 'city', district = v_snap ->> 'district',
           attributes = (v_snap -> 'attributes') || jsonb_build_object('expires_at', v_until)
     WHERE id = (v_snap ->> 'listing_id')::uuid AND owner_id = p_owner AND kind = 'listing' AND status = 'active'
    RETURNING id INTO v_id;
  END IF;
  IF v_id IS NULL THEN
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes, city, district)
    VALUES (p_owner, 'listing', v_snap ->> 'name', 'public', 'active', 'user',
            (v_snap -> 'attributes') || jsonb_build_object('expires_at', v_until), v_snap ->> 'city', v_snap ->> 'district')
    RETURNING id INTO v_id;
  END IF;
  IF v_snap ? 'phase' THEN      -- işletme sayfası: iş "sayfan yayında" durumuna geçer
    UPDATE core.intents SET phase = v_snap ->> 'phase', state = 'awaiting_external' WHERE id = p_intent;
  END IF;
  -- Ödenen süre işin kendi ömrüyle kısalmaz (072 ile aynı); sayfanın işi bittikten sonra 30 gün yenilenebilir (084)
  UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, v_until + CASE WHEN v_snap ? 'phase' THEN interval '30 days' ELSE interval '0' END),
         constraints = (constraints - 'on_payment') || jsonb_build_object('listing_id', v_id)
   WHERE id = p_intent;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (p_owner, p_intent, 'system', 'app', 'internal', CASE WHEN v_snap ? 'phase' THEN 'booking_page_published' ELSE 'visibility_on' END,
          jsonb_build_object('listing_id', v_id, 'until', v_until, 'by', 'payment'));
  RETURN v_id;
END $$;

-- 2. Ödeme sonucu (055'teki işlev; farkı yalnız "yükle ve öde" bölümü)
CREATE OR REPLACE FUNCTION core.payment_settle(p_merchant_oid text, p_ok boolean, p_paid_kurus integer,
                                               p_psp_ref text, p_failure text DEFAULT NULL)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  q        core.payments%ROWTYPE;
  v_rules  jsonb;
  v_lot    uuid := uuidv7();
  v_net    integer;
  v_res    text;
  v_days   integer;
  v_pub    boolean;
BEGIN
  SELECT * INTO q FROM core.payments WHERE merchant_oid = p_merchant_oid;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  PERFORM core.credit_lock(q.owner_id);
  SELECT * INTO q FROM core.payments WHERE id = q.id FOR UPDATE;
  -- Süresi dolmuş sayılan denemeye para gelirse yine işlenir (para alınmıştır).
  IF q.status NOT IN ('created', 'expired') THEN
    RETURN 'duplicate:' || q.status;
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    UPDATE core.payments SET status = 'failed', psp_ref = coalesce(p_psp_ref, psp_ref),
           failure = left(coalesce(p_failure, 'basarisiz'), 300), settled_at = now()
     WHERE id = q.id;
    RETURN 'failed';
  END IF;
  IF p_paid_kurus IS DISTINCT FROM q.amount_kurus THEN
    -- Tutar uyuşmazlığı: kredi yazılmaz, yönetici bakar.
    UPDATE core.payments SET status = 'review', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus,
           failure = 'tutar uyusmazligi', settled_at = now()
     WHERE id = q.id;
    RETURN 'review';
  END IF;
  v_net := round(q.amount_kurus / (1 + q.vat_rate))::int;
  v_rules := core.credit_rules();
  v_days := (v_rules ->> 'lot_valid_days')::int;
  INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id,
                                  lot_expires_at, idem_key)
  VALUES (v_lot, q.owner_id, v_lot, v_lot, 'topup', q.amount_kurus, q.actor_id, q.id,
          CASE WHEN v_days IS NOT NULL THEN now() + make_interval(days => v_days) END, 'topup:' || q.id::text);
  UPDATE core.payments SET status = 'succeeded', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus, lot_id = v_lot,
         net_kurus = v_net, vat_kurus = q.amount_kurus - v_net, invoice_status = 'pending', settled_at = now()
   WHERE id = q.id;
  -- Fatura işi (VUK 231/5: 7 gün içinde).
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (q.owner_id, 'invoice_issue', jsonb_build_object('payment_id', q.id));
  -- Yükle ve öde: harcama aynı işlemde; olmazsa kredi hesapta kalır. Ücret bir işin yayını içinse (spend.publish) önce
  -- yayının hâlâ yapılabildiğine bakılır: yayınlanamayacak ilan için kredi harcanmaz.
  IF q.purpose = 'topup_spend' THEN
    v_pub := coalesce((q.spend ->> 'publish')::boolean, false);
    BEGIN
      IF v_pub AND NOT core.paid_publish_ready(q.owner_id, (q.spend ->> 'ref_id')::uuid, q.spend ->> 'price_key') THEN
        v_res := 'not_published';
      ELSE
        PERFORM core.credit_take(q.owner_id, 'spend', p.amount_kurus, q.actor_id, q.spend ->> 'price_key', p.version,
                                 q.spend ->> 'ref_kind', (q.spend ->> 'ref_id')::uuid,
                                 CASE WHEN v_pub THEN (q.spend ->> 'ref_id')::uuid END, 'charge:' || (q.spend ->> 'key'),
                                 NULL, NULL)
          FROM core.credit_price_calc(q.spend ->> 'price_key', nullif(q.spend -> 'basis', 'null'::jsonb)) p
         WHERE p.amount_kurus = (q.spend ->> 'expected_kurus')::int
           AND NOT EXISTS (SELECT 1 FROM core.credit_ledger l
                            WHERE l.owner_id = q.owner_id AND l.idem_key = 'charge:' || (q.spend ->> 'key'));
        IF FOUND THEN
          v_res := 'spent';
          IF v_pub THEN
            PERFORM core.paid_publish(q.owner_id, (q.spend ->> 'ref_id')::uuid);
          END IF;
        ELSE
          v_res := 'price_changed_or_done';
        END IF;
      END IF;
    EXCEPTION WHEN OTHERS THEN
      -- Para alınmıştır: harcama ya da yayın yapılamasa da kredi ve fatura yazılır, ikisi birlikte geri alınır
      v_res := 'not_spent:' || SQLSTATE;
    END;
    UPDATE core.payments SET spend_result = v_res WHERE id = q.id;
  END IF;
  RETURN 'succeeded';
END $$;

-- 3. Havale siparişi (074'teki işlev; farkı p_spend: ücret hangi iş için ödeniyor)
DROP FUNCTION IF EXISTS core.transfer_start(text, integer, jsonb, text);
CREATE OR REPLACE FUNCTION core.transfer_start(p_merchant_oid text, p_amount_kurus integer, p_billing jsonb, p_payer text,
                                               p_spend jsonb DEFAULT NULL)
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
     AND amount_kurus = p_amount_kurus AND billing = p_billing AND payer_name = v_payer AND spend IS NOT DISTINCT FROM p_spend
   ORDER BY created_at DESC LIMIT 1;
  IF FOUND THEN
    RETURN v_oid;
  END IF;
  v_id := core.payment_start('havale', p_merchant_oid, p_amount_kurus, p_billing, p_spend);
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

-- 4. Yetkiler
DROP FUNCTION IF EXISTS core.paid_publish_ready(uuid, uuid);
REVOKE ALL ON FUNCTION core.paid_publish_ready(uuid, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.paid_publish(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.transfer_start(text, integer, jsonb, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.transfer_start(text, integer, jsonb, text, jsonb) TO n3_app;

RESET ROLE;
COMMIT;
