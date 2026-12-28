-- =============================================================================
-- 122 — Katalogda resim temizliği saatlerce sürmesin (Anayasa 13.19; app/supply/worker.py).
--
-- 118'deki işlev, silinecek mi diye baktığı her resim için hesabın bütün ürünlerini baştan okuyordu. 14 bin ürün ve on
-- binlerce resimde sorgu bitmiyor, görev her çalıştığında üstüne bir yenisi biniyor ve sunucunun işlemcisini dolduruyordu.
-- Kural aynıdır: hiçbir üründe kalmayan, bir saatten eski katalog resmi silinir. Ürünler artık bir kez okunur.
--
-- Çalıştırma (121'den sonra, tekrar çalıştırılabilir; bir saniyeden kısa sürer):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/122_supply_sweep.sql
-- Dosyadan önce başlamış temizlikler eski sorguyla sürer; onlar ayrıca durdurulur (README, Tedarikçi kataloğu).
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.supply_photos_sweep(p_feed uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_job uuid;
  v_n   integer;
BEGIN
  SELECT intent_id INTO v_job FROM core.supply_feeds WHERE id = p_feed AND owner_id = v_me;
  IF v_job IS NULL THEN
    RETURN 0;
  END IF;
  -- used silinen resme bağlı değildir: bir kez hesaplanır, resimlerle tek seferde karşılaştırılır
  WITH used AS MATERIALIZED (
    SELECT DISTINCT p AS id FROM core.nodes n, jsonb_array_elements_text(coalesce(n.attributes -> 'photos', '[]')) p
     WHERE n.owner_id = v_me AND n.kind = 'listing' AND n.source = 'supply')
  DELETE FROM core.page_images g
   WHERE g.intent_id = v_job AND g.created_at < now() - interval '1 hour'
     AND NOT EXISTS (SELECT 1 FROM used u WHERE u.id = g.id::text);
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

COMMIT;
