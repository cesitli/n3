-- =============================================================================
-- 150 — İşlem ücreti her sonuç kaydına bağlandı: randevu, kiralama, sipariş (ve sonra gelecek her işlem).
--
-- Bağlantı tektir ve işlemi bilmez: core.results (056). Kayıt açılınca işlem kaydındaki `share` koşulu donar (share_fix), iş onaylanınca
-- hizmeti verenin payı ayrılır, sonuç kesinleşince karşılığı uygulanır (share_settle). Hangi işlemde ücret olduğu, kimin ödediği ve hangi
-- sonuçta kesildiği db/seed/actions.json'dadır; yeni işlem için burada bir şey değişmez.
--
-- Onay: pay, kişi tutarı görüp kabul etmeden ayrılmaz. İki yolu vardır:
--   * app.share_ok  o isteğe özel onay (kuruş). İstekte birden çok iş varsa toplam verilir, her iş kendi payını ondan düşer.
--   * credit_mandate (055)  "Sormadan alınabilecekler": hesabın aylık üst sınırlı kalıcı izni. Fiyat değişince geçersizdir.
-- İkisi de yoksa işletmenin o adımı N3S01 ile durur (tutar DETAIL'de); karşı tarafın adımı hiçbir zaman durmaz: kendiliğinden onay
-- işletmenin cevabını bekler, kartla ödenen sipariş alınır ve pay işletmenin sonraki adımında (kargo, teslim) istenir.
--
-- Ücret duyurusu ve müşteri yönlendirmesi kısıtlı meslekte (107, closed: fee) pay hiç olmaz. Kalem kapalıyken hiçbir şey değişmez.
--
-- Çalıştırma (depo klasöründen, 149'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/150_result_share.sql
-- 031'i de yeniler (işlem kayıtları); ayrıca çalıştırmak gerekmez.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
\set credit `cat db/seed/credit.json`
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT core.credit_seed(:'credit'::jsonb) AS fiyat_kalemi;

-- ---------------------------------------------------------------------------
-- 1. Çekirdek: payı ayırmanın tek yolu (149'daki share_hold da buradan geçer)
-- ---------------------------------------------------------------------------
-- İç: bu aktörün payını ayırır. p_by: kabul eden kişi; p_mandate: kalıcı izinle ayrıldıysa izin kaydı. Ayrılacak bir şey yoksa bir şey yapmaz.
CREATE OR REPLACE FUNCTION core.share_put(p_owner uuid, p_subject uuid, p_ref uuid, p_role text, p_value_try bigint, p_by uuid, p_mandate uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t     core.share_terms%ROWTYPE;
  v_due integer;
  v_op  uuid;
BEGIN
  PERFORM core.credit_lock(p_owner);
  v_due := core.share_due(p_subject, p_ref, p_role, p_owner, p_value_try);
  IF v_due IS NULL THEN
    RETURN;
  END IF;
  SELECT * INTO t FROM core.share_terms WHERE subject_id = p_subject;
  PERFORM core.credit_release_expired_for(p_owner);
  v_op := core.credit_take(p_owner, 'hold', v_due, p_by, t.price_key, t.version,
                           'share', p_ref, NULL, 'charge:share:' || p_ref || ':' || p_role, now() + interval '90 days', NULL);
  INSERT INTO core.shares (ref_id, role, owner_id, subject_id, amount_kurus, op_id) VALUES (p_ref, p_role, p_owner, p_subject, v_due, v_op);
  -- Kanıt: kim, hangi rolde, hangi koşulu, ne zaman, nasıl kabul etti
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (p_owner, CASE WHEN p_mandate IS NULL THEN 'user' ELSE 'system' END, 'app', 'internal', 'share_held',
          jsonb_strip_nulls(jsonb_build_object('subject_id', p_subject, 'ref_id', p_ref, 'role', p_role, 'amount_kurus', v_due,
            'rule', t.rule, 'pays', t.pays, 'actor_id', p_by, 'mandate_id', p_mandate)));
END $$;

CREATE OR REPLACE FUNCTION core.share_hold(p_subject uuid, p_ref uuid, p_role text, p_value_try bigint, p_kurus integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_due integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  PERFORM core.credit_lock(v_me);
  v_due := core.share_due(p_subject, p_ref, p_role, v_me, p_value_try);
  IF v_due IS NULL THEN
    RETURN;                                        -- ikinci dokunuş bir şey yapmaz
  END IF;
  IF p_kurus IS DISTINCT FROM v_due THEN
    RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  PERFORM core.share_put(v_me, p_subject, p_ref, p_role, p_value_try, coalesce(core.current_actor(), v_me), NULL);
END $$;

-- İç: bu işin donmuş koşulunda bu tutarı sormadan ayırmaya yeten kalıcı izin (055); sınır, süre, fiyat sürümü ve kredi yetmiyorsa NULL
CREATE OR REPLACE FUNCTION core.share_mandate(p_owner uuid, p_subject uuid, p_kurus integer) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.id FROM core.share_terms t
    JOIN core.nodes n ON n.owner_id = p_owner AND n.kind = 'credit_mandate' AND n.name = t.price_key AND n.status = 'active'
   WHERE t.subject_id = p_subject AND (n.attributes ->> 'price_version')::int = t.version
     AND coalesce((n.attributes ->> 'valid_until')::timestamptz > now(), true)
     AND core.credit_month_use(p_owner, t.price_key) + p_kurus <= (n.attributes ->> 'monthly_budget_kurus')::int
     AND core.credit_account_ok(p_owner, NULL) AND core.credit_available(p_owner) >= p_kurus
$$;

-- ---------------------------------------------------------------------------
-- 2. Bağlantı: sonuç kaydı. Hizmeti veren `provider`, isteyen `requester` rolündedir; iş ve anlaşma aynı kayıttır (ref_id).
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.result_share_fix() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT 'fee' = ANY (coalesce(core.listing_closed(NEW.listing_id), '{}')) THEN
    PERFORM core.share_fix(NEW.ref_id, NEW.source, NEW.content ->> 'type_key');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS results_share_fix ON core.results;
CREATE TRIGGER results_share_fix AFTER INSERT ON core.results FOR EACH ROW EXECUTE FUNCTION core.result_share_fix();

-- Kendiliğinden onaylanabilir mi: pay yok ya da kalıcı izinle ayrılabiliyor
CREATE OR REPLACE FUNCTION core.result_share_ready(p_ref uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT d.due IS NULL OR core.share_mandate(r.provider_id, r.ref_id, d.due) IS NOT NULL
                     FROM core.results r CROSS JOIN LATERAL (SELECT core.share_due(r.ref_id, r.ref_id, 'provider', r.provider_id, r.value_kurus / 100) AS due) d
                    WHERE r.ref_id = p_ref LIMIT 1), true)
$$;

-- Sayfa "hemen onaylanır" diyebilir mi: bu işlemde bugün ücret yok ya da sahibinin izni ve kredisi var (tutarı her istekte yeniden bakılır)
CREATE OR REPLACE FUNCTION core.listing_share_ready(p_listing uuid, p_action text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT NOT EXISTS (
    SELECT 1 FROM core.nodes l
      JOIN core.nodes a ON a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_action AND a.attributes #> '{share,who}' ? 'provider'
      JOIN core.nodes p ON p.owner_id IS NULL AND p.kind = 'price' AND p.status = 'active' AND p.name = a.attributes #>> '{share,price}'
     WHERE l.id = p_listing AND NOT 'fee' = ANY (coalesce(core.listing_closed(l.id), '{}'))
       AND NOT (core.credit_available(l.owner_id) > 0 AND EXISTS (
             SELECT 1 FROM core.nodes m WHERE m.owner_id = l.owner_id AND m.kind = 'credit_mandate' AND m.name = p.name AND m.status = 'active'
                AND m.attributes -> 'price_version' = p.attributes -> 'version' AND coalesce((m.attributes ->> 'valid_until')::timestamptz > now(), true)
                AND core.credit_month_use(l.owner_id, p.name) < (m.attributes ->> 'monthly_budget_kurus')::int)))
$$;

-- İş ilerlerken (onay, kargo, teslim: result_arm) hizmeti verenin payı ayrılmış olmalı
CREATE OR REPLACE FUNCTION core.result_share_hold() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_try  bigint := NEW.value_kurus / 100;
  v_due  integer := core.share_due(NEW.ref_id, NEW.ref_id, 'provider', NEW.provider_id, NEW.value_kurus / 100);
  v_ok   integer := coalesce(nullif(current_setting('app.share_ok', true), ''), '0')::integer;
  v_mine boolean := v_me IS NOT DISTINCT FROM NEW.provider_id;
  v_mand uuid;
BEGIN
  IF v_due IS NULL THEN
    RETURN NEW;
  END IF;
  PERFORM core.credit_lock(NEW.provider_id);
  v_mand := core.share_mandate(NEW.provider_id, NEW.ref_id, v_due);
  IF v_mand IS NOT NULL THEN
    PERFORM core.share_put(NEW.provider_id, NEW.ref_id, NEW.ref_id, 'provider', v_try, NULL, v_mand);
  ELSIF v_mine AND v_ok >= v_due AND core.credit_available(v_me) >= v_due AND core.credit_account_ok(v_me, core.current_actor()) THEN
    PERFORM core.share_hold(NEW.ref_id, NEW.ref_id, 'provider', v_try, v_due);
    PERFORM set_config('app.share_ok', (v_ok - v_due)::text, true);
  ELSIF v_mine OR EXISTS (SELECT 1 FROM core.members m WHERE m.owner_id = NEW.provider_id AND m.member_id = v_me AND m.status = 'active') THEN
    RAISE EXCEPTION 'ucret: once onay' USING ERRCODE = 'N3S01', DETAIL =
      jsonb_build_object('kurus', v_due, 'mine', v_mine, 'have', CASE WHEN v_mine THEN core.credit_available(v_me) END)::text;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS results_share_hold ON core.results;
CREATE TRIGGER results_share_hold BEFORE UPDATE OF opens_at ON core.results
  FOR EACH ROW WHEN (NEW.armed_at IS NOT NULL AND NEW.state = 'open') EXECUTE FUNCTION core.result_share_hold();

-- Sonuç kesinleşti (iki tarafın sözü, sessizlik, yönetici kararı, iptal): karşılığı uygulanır
CREATE OR REPLACE FUNCTION core.result_share_over() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.share_settle(NEW.ref_id, CASE NEW.state WHEN 'confirmed' THEN 'done' WHEN 'disputed_weak' THEN 'split' ELSE 'clear' END, NULL,
    CASE NEW.state WHEN 'confirmed' THEN 'iş gerçekleşti' WHEN 'disputed_weak' THEN 'iki tarafın sözü uyuşmadı' WHEN 'void' THEN 'iptal edildi' ELSE 'iş gerçekleşmedi' END);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS results_share_over ON core.results;
CREATE TRIGGER results_share_over AFTER UPDATE OF state ON core.results
  FOR EACH ROW WHEN (OLD.state IN ('open', 'disputed') AND NEW.state NOT IN ('open', 'disputed')) EXECUTE FUNCTION core.result_share_over();

-- İade edilen satıştan kesilen pay geri döner
CREATE OR REPLACE FUNCTION core.order_share_back() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.share_undo(NEW.id, 'provider', 'ürün iade edildi');
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS shop_orders_share_back ON core.shop_orders;
CREATE TRIGGER shop_orders_share_back AFTER UPDATE OF status ON core.shop_orders
  FOR EACH ROW WHEN (NEW.status = 'returned' AND OLD.status <> 'returned') EXECUTE FUNCTION core.order_share_back();

-- 104'teki karar; tek fark kendiliğinden onayda payın izne bakması
CREATE OR REPLACE FUNCTION core.decide_booking_as(p_business uuid, p_actor uuid, p_booking uuid, p_accept boolean)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  b       core.bookings%ROWTYPE;
  v_cfg   jsonb;
  v_rent  jsonb;
  v_busy  integer;
  v_units integer;
  v_new   text := CASE WHEN p_accept THEN 'confirmed' ELSE 'declined' END;
  d       date;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = p_business AND p_business IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  -- Kendiliğinden onay (müşterinin oturumu): işletmenin payı izniyle ayrılamıyorsa istek işletmenin önünde bekler (150)
  IF p_accept AND p_actor = p_business AND core.current_owner() IS DISTINCT FROM p_business AND NOT core.result_share_ready(p_booking) THEN
    RETURN b.status;
  END IF;
  SELECT attributes -> 'booking', attributes -> 'rental' INTO v_cfg, v_rent
    FROM core.nodes WHERE id = b.listing_id FOR UPDATE;
  SELECT * INTO b FROM core.bookings WHERE id = p_booking FOR UPDATE;
  IF b.status <> 'pending' THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez: %', b.status USING ERRCODE = '22023';
  END IF;
  IF p_accept THEN
    IF b.kind = 'rental' THEN
      IF b.ends_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      SELECT greatest(1, least(50, coalesce((e ->> 'units')::int, 1))) INTO v_units
        FROM jsonb_array_elements(coalesce(v_rent -> 'items', '[]'::jsonb)) e
       WHERE e ->> 'name' = b.services -> 0 ->> 'name' LIMIT 1;
      v_units := coalesce(v_units, 1);
      FOR d IN SELECT generate_series((b.starts_at AT TIME ZONE 'Europe/Istanbul')::date,
                                      ((b.ends_at AT TIME ZONE 'Europe/Istanbul')::date - 1), interval '1 day')::date LOOP
        SELECT count(*) INTO v_busy FROM core.bookings x
         WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.kind = 'rental' AND x.status = 'confirmed'
           AND x.services -> 0 ->> 'name' = b.services -> 0 ->> 'name'
           AND x.starts_at < (d + 1)::timestamp AT TIME ZONE 'Europe/Istanbul'
           AND x.ends_at > d::timestamp AT TIME ZONE 'Europe/Istanbul';
        IF v_busy >= v_units THEN
          RAISE EXCEPTION 'bu tarih dolu' USING ERRCODE = '23P01';
        END IF;
      END LOOP;
    ELSE
      IF b.starts_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      IF core.booking_full(b.listing_id, v_cfg, b.resource ->> 'key', b.starts_at, b.ends_at, ARRAY[b.id, b.moves], false) THEN
        RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
      END IF;
      -- Saat değişikliği onaylandı: eski saat boşa çıkar (yenisi onaylanmadan önce, aynı işlemde)
      UPDATE core.bookings SET status = 'cancelled', decided_at = now()
       WHERE id = b.moves AND status = 'confirmed' AND customer_id = b.customer_id;
    END IF;
  END IF;
  UPDATE core.bookings SET status = v_new, decided_at = now() WHERE id = b.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (b.customer_id,
          (SELECT id FROM core.intents WHERE id = b.customer_intent_id AND owner_id = b.customer_id),
          'user', p_actor, 'platform', 'inbound', 'booking_' || v_new,
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (b.customer_id, 'notify_owner', jsonb_build_object('booking_id', b.id));
  RETURN v_new;
END $$;

REVOKE ALL ON FUNCTION core.share_put(uuid, uuid, uuid, text, bigint, uuid, uuid), core.share_hold(uuid, uuid, text, bigint, integer), core.share_mandate(uuid, uuid, integer),
  core.result_share_fix(), core.result_share_ready(uuid), core.result_share_hold(), core.result_share_over(), core.order_share_back(),
  core.decide_booking_as(uuid, uuid, uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.listing_share_ready(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_share_ready(uuid, text) TO n3_app;
RESET ROLE;
COMMIT;
