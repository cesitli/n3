-- =============================================================================
-- 120 — Katalog ürünlerine özgün metin (Anayasa 13.19 f, l; v1.45). Proje sahibi istedi (2026-12-27).
--
-- Tedarikçinin hazır metni yüzlerce bayide aynıdır; Google böyle sayfayı kopya sayar. Yayındaki her ürüne dosyadaki
-- bilgiden yeni bir metin yazılır ve denetlenir (app/supply/texts.py). Satıcı bir kez onaylar; metin ürünün sayfasına
-- ondan sonra girer ve yalnız denetimi geçen ürün Google'a açılır.
--
-- state: making (yazılıyor) · ready (hazır) · alike (başka ürünün metnine çok benziyor, Google'a açılmaz) ·
--        short (bilgisi az) · copy (tedarikçinin metnine çok benziyor) · doubt (denetimi geçmedi) · off (satıcı istemedi)
--
-- Çalıştırma (depo kökünden, 119'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/120_supply_texts.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.supply_texts (
  listing_id  uuid PRIMARY KEY REFERENCES core.nodes (id) ON DELETE CASCADE,
  feed_id     uuid NOT NULL REFERENCES core.supply_feeds (id) ON DELETE CASCADE,
  src         text NOT NULL,                                           -- metnin yazıldığı bilginin izi: bilgi değişirse yeniden bakılır
  state       text NOT NULL CHECK (state IN ('making', 'ready', 'alike', 'short', 'copy', 'doubt', 'off')),
  body        text CHECK (length(body) <= 1000),
  tries       smallint NOT NULL DEFAULT 0,
  at          timestamptz NOT NULL DEFAULT now(),
  ok_at       timestamptz                                              -- satıcının onayı; boşsa sitede görünmez
);
CREATE INDEX IF NOT EXISTS supply_texts_feed_idx ON core.supply_texts (feed_id, state);
ALTER TABLE core.supply_texts ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.supply_texts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS supply_texts_own ON core.supply_texts;
CREATE POLICY supply_texts_own ON core.supply_texts TO n3_app
  USING (EXISTS (SELECT 1 FROM core.supply_feeds f WHERE f.id = feed_id AND f.owner_id = (SELECT core.current_owner())))
  WITH CHECK (EXISTS (SELECT 1 FROM core.supply_feeds f WHERE f.id = feed_id AND f.owner_id = (SELECT core.current_owner()))
              AND EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = listing_id AND n.owner_id = (SELECT core.current_owner()) AND n.source = 'supply'));
REVOKE ALL ON core.supply_texts FROM PUBLIC, n3_app, n3_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.supply_texts TO n3_app;

-- Metin görevinin bakacağı kataloglar: yalnız kimlikleri döner, içerik sahibinin oturumuyla okunur.
CREATE OR REPLACE FUNCTION core.supply_live() RETURNS TABLE (id uuid, owner_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT f.id, f.owner_id FROM core.supply_feeds f WHERE f.state = 'live' AND f.read_at IS NOT NULL ORDER BY f.created_at
$$;
REVOKE ALL ON FUNCTION core.supply_live() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.supply_live() TO n3_app;

COMMIT;
