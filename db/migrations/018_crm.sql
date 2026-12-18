-- =============================================================================
-- 018 — Müşteri defteri (CRM): randevu, kiralama ve siparişlerden kendiliğinden oluşur.
--
-- Defter ayrı bir kişi kaydı tutmaz: müşterinin işletmeye bıraktığı ad ve numara zaten randevu/sipariş
-- kaydındadır (contact) ve yalnız işletme görür (RLS). Defter bunları müşteri başına toplar (geçmiş, sayılar,
-- son ziyaret, bilinen tutar). İşletmenin kendi eklediği tek şey: not, etiketler ve takip tarihi
-- (core.customer_notes). Fiyat tahmini yok; tutar yalnız işletmenin yazdığı fiyatlardan.
--
-- KVKK: işletme bir müşteriyi defterden çıkarabilir (forgotten_at): notu silinir, defterde ve takipte
-- görünmez. Toplu mesaj yok (ticari ileti izni İYS gerektirir; platform göndermez).
--
-- Çalıştırma (017'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/018_crm.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.customer_notes (
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme
  customer_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  note         text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 500),
  tags         text[] NOT NULL DEFAULT '{}' CHECK (cardinality(tags) <= 10 AND length(array_to_string(tags, '|')) <= 300),
  follow_up    date,
  forgotten_at timestamptz,
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, customer_id),
  CHECK (customer_id <> owner_id),
  CHECK (forgotten_at IS NULL OR (note IS NULL AND follow_up IS NULL AND tags = '{}'))
);
CREATE INDEX IF NOT EXISTS customer_notes_follow_idx ON core.customer_notes (owner_id, follow_up)
  WHERE follow_up IS NOT NULL AND forgotten_at IS NULL;
ALTER TABLE core.customer_notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.customer_notes FORCE ROW LEVEL SECURITY;
DO $$
DECLARE op text;
BEGIN
  FOREACH op IN ARRAY ARRAY['select', 'insert', 'update', 'delete'] LOOP
    EXECUTE format('DROP POLICY IF EXISTS customer_notes_%s ON core.customer_notes', op);
  END LOOP;
END $$;
CREATE POLICY customer_notes_select ON core.customer_notes FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
CREATE POLICY customer_notes_insert ON core.customer_notes FOR INSERT TO n3_app
  WITH CHECK (owner_id = (SELECT core.current_owner()));
CREATE POLICY customer_notes_update ON core.customer_notes FOR UPDATE TO n3_app
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
CREATE POLICY customer_notes_delete ON core.customer_notes FOR DELETE TO n3_app
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT, INSERT, UPDATE, DELETE ON core.customer_notes TO n3_app;
GRANT SELECT ON core.customer_notes TO n3_worker;

-- Defterin müşteri listesi için: işletmenin müşteri başına kayıtları (RLS ile yalnız kendi işletmesi).
CREATE INDEX IF NOT EXISTS bookings_owner_customer_idx ON core.bookings (owner_id, customer_id, starts_at DESC);
CREATE INDEX IF NOT EXISTS shop_orders_owner_customer_idx ON core.shop_orders (owner_id, customer_id, created_at DESC);

COMMIT;
