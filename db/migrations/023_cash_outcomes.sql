-- =============================================================================
-- 023 — Defter kaynakları veriye taşındı: işlemler sonuç yazar, defter yalnız okur.
--
-- 022'de "Deftere yaz" adayları core.cash_candidates içinde sabit sorgulardı (sipariş, randevu, mal gelişi).
-- Yeni bir işlem türü tutar ürettiğinde defter kodunun değişmesi gerekiyordu. Artık her işlem türü kendi
-- sonucunu ortak bir tabloya yazar (core.cash_outcomes); defter yalnız bu tabloyu okur. Yeni bir işlem türü
-- (iş emri, abonelik ...) yalnız core.cash_outcome_put / core.cash_outcome_void çağırır; defter, arayüz ve
-- API değişmez. Kaynak adı veridir (küçük harf anahtar); etiket sonucun kategorisidir.
--
-- Bir sonuç: hangi işletmenin, hangi işi (source + ref_id), gelir mi gider mi, tutar (işin kendisinden,
-- işletmenin fiyatı ya da yazdığı maliyet), hangi gün, ne zaman deftere yazılabilir olduğu (due_at: randevu
-- saati geçince), geçersiz kaldıysa ne zaman (voided_at: onaylı randevu sonradan iptal). Tutarı model yazmaz.
--
-- Bu migration mevcut üç kaynağı tetikleyicilere çevirir ve son 90 günü geriye doldurur.
--
-- Çalıştırma (022'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/023_cash_outcomes.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.cash_outcomes (
  source       text NOT NULL CHECK (source ~ '^[a-z][a-z_]{0,29}$' AND source <> 'manual'),
  ref_id       uuid NOT NULL,
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id   uuid NOT NULL,
  kind         text NOT NULL CHECK (kind IN ('income', 'expense')),
  amount_kurus bigint NOT NULL CHECK (amount_kurus BETWEEN 1 AND 1000000000),
  category     text NOT NULL CHECK (length(category) BETWEEN 1 AND 40),
  note         text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  occurred_on  date NOT NULL,
  due_at       timestamptz NOT NULL DEFAULT now(),
  voided_at    timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source, ref_id),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS cash_outcomes_listing_idx ON core.cash_outcomes (listing_id, occurred_on DESC) WHERE voided_at IS NULL;
ALTER TABLE core.cash_outcomes ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.cash_outcomes FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS cash_outcomes_select ON core.cash_outcomes;
CREATE POLICY cash_outcomes_select ON core.cash_outcomes FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.cash_outcomes TO n3_app, n3_worker;   -- yazma yalnız işlem modüllerinin fonksiyonlarıyla

-- Defter kaydının kaynağı artık veri (yeni işlem türü için şema değişmez).
ALTER TABLE core.cashbook_entries DROP CONSTRAINT IF EXISTS cashbook_entries_source_check;
ALTER TABLE core.cashbook_entries ADD CONSTRAINT cashbook_entries_source_check CHECK (source ~ '^[a-z][a-z_]{0,29}$');

-- İşlem modülü: sonucunu yaz ya da güncelle (aynı iş tek satır). Dışarı açılmaz; modüllerin
-- SECURITY DEFINER fonksiyonları ve tetikleyicileri çağırır.
CREATE OR REPLACE FUNCTION core.cash_outcome_put(p_source text, p_ref uuid, p_owner uuid, p_listing uuid, p_kind text,
                                                 p_amount bigint, p_category text, p_note text, p_on date,
                                                 p_due timestamptz DEFAULT now()) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_amount IS NULL OR p_amount < 1 OR p_amount > 1000000000 THEN
    RETURN;   -- fiyatı olmayan ya da sınır dışı iş deftere aday olmaz
  END IF;
  INSERT INTO core.cash_outcomes (source, ref_id, owner_id, listing_id, kind, amount_kurus, category, note, occurred_on, due_at)
  VALUES (p_source, p_ref, p_owner, p_listing, p_kind, p_amount, left(p_category, 40), nullif(left(p_note, 200), ''),
          p_on, coalesce(p_due, now()))
  ON CONFLICT (source, ref_id) DO UPDATE
     SET kind = EXCLUDED.kind, amount_kurus = EXCLUDED.amount_kurus, category = EXCLUDED.category,
         note = EXCLUDED.note, occurred_on = EXCLUDED.occurred_on, due_at = EXCLUDED.due_at, voided_at = NULL;
END $$;

-- İşlem modülü: iş geçersiz kaldı (iptal). Deftere yazılmışsa kayıt kalır; işletme ters kayıtla düzeltir.
CREATE OR REPLACE FUNCTION core.cash_outcome_void(p_source text, p_ref uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.cash_outcomes SET voided_at = now() WHERE source = p_source AND ref_id = p_ref AND voided_at IS NULL
$$;

-- --- Mevcut üç kaynak: kendi sonuçlarını yazar --------------------------------------------------------
CREATE OR REPLACE FUNCTION core.cash_from_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status THEN
    RETURN NEW;
  END IF;
  IF NEW.status = 'fulfilled' AND NEW.total_try > 0 THEN
    PERFORM core.cash_outcome_put('order', NEW.id, NEW.owner_id, NEW.listing_id, 'income', NEW.total_try::bigint * 100,
      'Sipariş', (SELECT string_agg((i ->> 'qty') || ' × ' || (i ->> 'name'), ', ') FROM jsonb_array_elements(NEW.items) i),
      (coalesce(NEW.decided_at, now()) AT TIME ZONE 'Europe/Istanbul')::date);
  ELSIF NEW.status IN ('cancelled', 'declined') THEN
    PERFORM core.cash_outcome_void('order', NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_cash ON core.shop_orders;
CREATE TRIGGER shop_orders_cash AFTER INSERT OR UPDATE OF status ON core.shop_orders
  FOR EACH ROW EXECUTE FUNCTION core.cash_from_order();

CREATE OR REPLACE FUNCTION core.cash_from_booking() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_total  numeric;
  v_priced boolean;
BEGIN
  IF NEW.status = 'confirmed' THEN
    SELECT sum(CASE WHEN jsonb_typeof(s -> 'price_try') = 'number' THEN (s ->> 'price_try')::numeric END),
           bool_and(jsonb_typeof(s -> 'price_try') = 'number')
      INTO v_total, v_priced FROM jsonb_array_elements(NEW.services) s;
    IF v_priced AND v_total > 0 THEN   -- saat geçince deftere yazılabilir (due_at)
      PERFORM core.cash_outcome_put('booking', NEW.id, NEW.owner_id, NEW.listing_id, 'income', round(v_total * 100)::bigint,
        CASE WHEN NEW.kind = 'rental' THEN 'Kiralama' ELSE 'Randevu' END,
        (SELECT string_agg(s ->> 'name', ', ') FROM jsonb_array_elements(NEW.services) s),
        (NEW.starts_at AT TIME ZONE 'Europe/Istanbul')::date, NEW.ends_at);
    END IF;
  ELSIF TG_OP = 'UPDATE' AND OLD.status = 'confirmed' THEN
    PERFORM core.cash_outcome_void('booking', NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_cash ON core.bookings;
CREATE TRIGGER bookings_cash AFTER INSERT OR UPDATE OF status ON core.bookings
  FOR EACH ROW EXECUTE FUNCTION core.cash_from_booking();

CREATE OR REPLACE FUNCTION core.cash_from_stock() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.kind = 'restock' AND NEW.unit_cost_try > 0 AND NEW.delta > 0 THEN
    PERFORM core.cash_outcome_put('stock', NEW.id, NEW.owner_id, NEW.listing_id, 'expense',
      NEW.delta::bigint * NEW.unit_cost_try * 100, 'Mal alımı', NEW.delta || ' × ' || NEW.item,
      (NEW.created_at AT TIME ZONE 'Europe/Istanbul')::date);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS stock_moves_cash ON core.stock_moves;
CREATE TRIGGER stock_moves_cash AFTER INSERT ON core.stock_moves
  FOR EACH ROW EXECUTE FUNCTION core.cash_from_stock();

-- Geriye doldurma (son 90 gün; tekrar çalıştırılırsa aynı satırlar güncellenir)
SELECT count(*) FROM (
  SELECT core.cash_outcome_put('order', o.id, o.owner_id, o.listing_id, 'income', o.total_try::bigint * 100, 'Sipariş',
           (SELECT string_agg((i ->> 'qty') || ' × ' || (i ->> 'name'), ', ') FROM jsonb_array_elements(o.items) i),
           (coalesce(o.decided_at, o.created_at) AT TIME ZONE 'Europe/Istanbul')::date)
    FROM core.shop_orders o
   WHERE o.status = 'fulfilled' AND o.total_try > 0 AND coalesce(o.decided_at, o.created_at) > now() - interval '90 days'
  UNION ALL
  SELECT core.cash_outcome_put('booking', b.id, b.owner_id, b.listing_id, 'income', round(p.total * 100)::bigint,
           CASE WHEN b.kind = 'rental' THEN 'Kiralama' ELSE 'Randevu' END,
           (SELECT string_agg(s ->> 'name', ', ') FROM jsonb_array_elements(b.services) s),
           (b.starts_at AT TIME ZONE 'Europe/Istanbul')::date, b.ends_at)
    FROM core.bookings b
   CROSS JOIN LATERAL (SELECT sum(CASE WHEN jsonb_typeof(s -> 'price_try') = 'number' THEN (s ->> 'price_try')::numeric END) AS total,
                              bool_and(jsonb_typeof(s -> 'price_try') = 'number') AS priced
                         FROM jsonb_array_elements(b.services) s) p
   WHERE b.status = 'confirmed' AND p.priced AND p.total > 0 AND b.ends_at > now() - interval '90 days'
  UNION ALL
  SELECT core.cash_outcome_put('stock', m.id, m.owner_id, m.listing_id, 'expense', m.delta::bigint * m.unit_cost_try * 100,
           'Mal alımı', m.delta || ' × ' || m.item, (m.created_at AT TIME ZONE 'Europe/Istanbul')::date)
    FROM core.stock_moves m
   WHERE m.kind = 'restock' AND m.unit_cost_try > 0 AND m.delta > 0 AND m.created_at > now() - interval '90 days'
) x \g /dev/null

-- Adaylar artık yalnız sonuç tablosundan (son 90 gün, saati gelmiş, geçersiz kalmamış, defterde canlı kaydı yok).
CREATE OR REPLACE FUNCTION core.cash_candidates(p_listing uuid)
RETURNS TABLE (source text, ref_id uuid, kind text, amount_kurus bigint, category text, note text, occurred_on date)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.write');
BEGIN
  RETURN QUERY
  SELECT c.source, c.ref_id, c.kind, c.amount_kurus, c.category, c.note, c.occurred_on
    FROM core.cash_outcomes c
   WHERE c.listing_id = p_listing AND c.owner_id = v_owner AND c.voided_at IS NULL AND c.due_at <= now()
     AND c.occurred_on > (now() AT TIME ZONE 'Europe/Istanbul')::date - 90
     AND NOT EXISTS (SELECT 1 FROM core.cashbook_entries e
                      WHERE e.listing_id = p_listing AND e.source = c.source AND e.ref_id = c.ref_id
                        AND e.reverses IS NULL
                        AND NOT EXISTS (SELECT 1 FROM core.cashbook_entries r WHERE r.reverses = e.id))
   ORDER BY c.occurred_on DESC
   LIMIT 50;
END $$;

-- Sayfa erişimi tek kural (sahip ya da izinli üye); 022'nin cash_access'i ve sonraki modüller kullanır.
CREATE OR REPLACE FUNCTION core.listing_access(p_listing uuid, p_perm text) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_owner uuid;
BEGIN
  SELECT n.owner_id INTO v_owner FROM core.nodes n WHERE n.id = p_listing AND n.kind = 'listing';
  IF v_me IS NULL OR v_owner IS NULL THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_owner = v_me OR EXISTS (SELECT 1 FROM core.members m
              WHERE m.listing_id = p_listing AND m.owner_id = v_owner AND m.member_id = v_me AND m.status = 'active'
                AND (m.access_until IS NULL OR m.access_until > now()) AND p_perm = ANY (m.perms)) THEN
    RETURN v_owner;
  END IF;
  RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
END $$;
CREATE OR REPLACE FUNCTION core.cash_access(p_listing uuid, p_perm text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.listing_access(p_listing, p_perm)
$$;

REVOKE ALL ON FUNCTION core.cash_outcome_put(text, uuid, uuid, uuid, text, bigint, text, text, date, timestamptz),
  core.cash_outcome_void(text, uuid), core.cash_from_order(), core.cash_from_booking(), core.cash_from_stock(),
  core.listing_access(uuid, text) FROM PUBLIC;

COMMIT;
