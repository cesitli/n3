-- =============================================================================
-- 118 — Tek ürün, altında tedarikçileri (Anayasa 13.19 k, v1.44; proje sahibi istedi).
--
-- Satıcının aynı ürünü birden çok tedarikçide varsa sitede tek ilanı olur. İlanın tedarikçileri core.supply_sources'tadır:
-- her biri kendi stoğu, alışı ve okunma saatiyle. O an satan (stoğu olan en ucuz) tedarikçi ilanın `supply` kaydındadır.
-- Aynılık: geçerli barkod (GTIN) aynıysa kendiliğinden; barkod yoksa satıcının onayıyla (app/supply/same.py).
-- Alış fiyatını yalnız satıcı görür.
--
-- Çalıştırma (depo kökünden, 117'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/118_supply_sources.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.supply_sources (
  feed_id     uuid NOT NULL REFERENCES core.supply_feeds (id) ON DELETE CASCADE,
  sku         text NOT NULL CHECK (length(sku) BETWEEN 1 AND 80),      -- tedarikçinin stok kodu
  listing_id  uuid NOT NULL REFERENCES core.nodes (id) ON DELETE CASCADE,
  gtin        text CHECK (gtin ~ '^[0-9]{8,14}$'),
  buy         numeric(12, 2),                                          -- dosyadaki alış
  cost        numeric(14, 4),                                          -- KDV kuralıyla maliyet: tedarikçiler bununla kıyaslanır
  stock       integer NOT NULL DEFAULT 0 CHECK (stock >= 0),           -- satılabilecek adet; 0: bu tedarikçiden satılmıyor
  read_at     timestamptz,
  PRIMARY KEY (feed_id, sku),
  UNIQUE (listing_id, feed_id)
);
CREATE INDEX IF NOT EXISTS supply_sources_gtin_idx ON core.supply_sources (gtin) WHERE gtin IS NOT NULL;
ALTER TABLE core.supply_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.supply_sources FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS supply_sources_own ON core.supply_sources;
CREATE POLICY supply_sources_own ON core.supply_sources TO n3_app
  USING (EXISTS (SELECT 1 FROM core.supply_feeds f WHERE f.id = feed_id AND f.owner_id = (SELECT core.current_owner())))
  WITH CHECK (EXISTS (SELECT 1 FROM core.supply_feeds f WHERE f.id = feed_id AND f.owner_id = (SELECT core.current_owner()))
              AND EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = listing_id AND n.owner_id = (SELECT core.current_owner()) AND n.source = 'supply'));
REVOKE ALL ON core.supply_sources FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.supply_sources TO n3_app;

RESET ROLE;
SET search_path = core, extensions, pg_catalog;
-- Bugüne kadar açılan katalog ürünleri: tek tedarikçileri kendi katalogları. Rakamlar sonraki okumada dolar.
INSERT INTO core.supply_sources (feed_id, sku, listing_id)
SELECT (n.attributes #>> '{supply,feed}')::uuid, n.attributes #>> '{supply,sku}', n.id
  FROM core.nodes n JOIN core.supply_feeds f ON f.id = (n.attributes #>> '{supply,feed}')::uuid AND f.state <> 'closed'
 WHERE n.kind = 'listing' AND n.source = 'supply'
ON CONFLICT DO NOTHING;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 116'daki işlev; tek fark: ürün artık başka tedarikçiden satılıyor olsa da ilanda duran resim silinmez
CREATE OR REPLACE FUNCTION core.supply_photos_sweep(p_feed uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  DELETE FROM core.page_images g USING core.supply_feeds f
   WHERE f.id = p_feed AND f.owner_id = core.current_owner() AND g.intent_id = f.intent_id AND g.created_at < now() - interval '1 hour'
     AND g.id::text NOT IN (SELECT p FROM core.nodes n, jsonb_array_elements_text(coalesce(n.attributes -> 'photos', '[]')) p
                             WHERE n.owner_id = f.owner_id AND n.kind = 'listing' AND n.source = 'supply');
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- 116'daki işlev; tek fark: sipariş hangi tedarikçiden satıldığını da tutar (ilan sonra başka tedarikçiye geçebilir)
CREATE OR REPLACE FUNCTION core.supply_order_job() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  s jsonb;
BEGIN
  SELECT attributes -> 'supply' INTO s FROM core.nodes WHERE id = NEW.listing_id AND source = 'supply';
  IF s IS NOT NULL THEN
    NEW.owner_intent_id := (s ->> 'job')::uuid;
    NEW.supply := jsonb_build_object('sku', s ->> 'sku', 'feed', s ->> 'feed',
                                     'host', (SELECT host FROM core.supply_feeds WHERE id = (s ->> 'feed')::uuid));
  END IF;
  RETURN NEW;
END $$;

-- 116'daki işlev; fark: kapanan kataloğun ürününü başka tedarikçi de veriyorsa ilan ona geçer (sırası öne alınır)
CREATE OR REPLACE FUNCTION core.supply_job_state() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_feed uuid;
BEGIN
  IF OLD.owner_id IS DISTINCT FROM NEW.owner_id THEN
    UPDATE core.supply_feeds SET owner_id = NEW.owner_id WHERE intent_id = NEW.id;
  END IF;
  IF NEW.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    UPDATE core.supply_feeds SET state = 'closed', sealed = NULL, key_hash = NULL, snapshot = NULL, due_at = NULL, locked_at = NULL
     WHERE intent_id = NEW.id AND state <> 'closed' RETURNING id INTO v_feed;
    IF v_feed IS NOT NULL THEN
      UPDATE core.supply_feeds f SET due_at = now()
       WHERE f.state = 'live' AND EXISTS (SELECT 1 FROM core.supply_sources a JOIN core.supply_sources b USING (listing_id) WHERE a.feed_id = v_feed AND b.feed_id = f.id);
      UPDATE core.nodes SET status = 'archived', attributes = jsonb_set(attributes, '{photos}', '[]')
       WHERE owner_id = NEW.owner_id AND kind = 'listing' AND source = 'supply' AND attributes #>> '{supply,feed}' = v_feed::text;
      -- Başka tedarikçiden satılan ama resmi bu katalogdan gelen ürün: resmi yeni tedarikçisinden yeniden alınır
      UPDATE core.nodes n SET attributes = jsonb_set(n.attributes, '{photos}', '[]') FROM core.supply_sources s
       WHERE s.feed_id = v_feed AND n.id = s.listing_id AND n.attributes #>> '{supply,face}' = v_feed::text;
      DELETE FROM core.supply_sources WHERE feed_id = v_feed;
      DELETE FROM core.page_images WHERE intent_id = NEW.id;
    END IF;
  END IF;
  RETURN NULL;
END $$;

COMMIT;
