-- =============================================================================
-- 146 — Teklif toplayan vazgeçerse.
--
--   1. Kazanan belliyken ilan sahibi işten tümüyle vazgeçerse ("Ben vazgeçtim" ya da işi kapatma) teklif verenlerin ücreti döner ve
--      hepsine haber gider. Depozito da döner: açıkça söyleyen, susandan (144) daha kötü duruma düşmez.
--   2. Kayıt: teklif aldıktan sonra ilanını kaldıran ya da kazanan belliyken vazgeçen kişinin sonraki ilanlarında, teklif vermeden
--      önce yazar. Aynı roldeki işlerden sayılır. Yönetimin gizlediği ilan ve kazananın bıraktığı iş sayılmaz.
--
-- Çalıştırma (depo klasöründen, 145'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/146_owner_quits.sql
-- Ardından site yeniden başlatılır.
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS quit_at timestamptz;      -- ilan sahibi, teklif geldikten sonra kendisi vazgeçti

CREATE OR REPLACE FUNCTION core.bidding_quit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
BEGIN
  SELECT owner_id INTO v_owner FROM core.nodes WHERE id = NEW.listing_id AND NOT attributes ? 'moderation';
  IF v_owner IS NULL OR v_owner IS DISTINCT FROM core.current_owner() OR NOT EXISTS (SELECT 1 FROM core.bids WHERE listing_id = NEW.listing_id) THEN
    RETURN NULL;
  END IF;
  IF NEW.status = 'dropped' THEN
    -- "Bu kişiyle olmadı" demek vazgeçmek değildir: iş açık kalır, sıradakine sorulabilir (145)
    IF NEW.silent OR NOT EXISTS (SELECT 1 FROM core.intents WHERE owner_id = v_owner AND constraints ->> 'listing_id' = NEW.listing_id::text AND state = 'cancelled') THEN
      RETURN NULL;
    END IF;
    PERFORM core.bid_fees_back(NEW.listing_id, 'ilan sahibi vazgeçti');
    INSERT INTO core.jobs (owner_id, job_type, payload)
    SELECT DISTINCT bidder_id, 'notify_owner', jsonb_build_object('bidding', 'quit', 'listing_id', NEW.listing_id) FROM core.bids WHERE listing_id = NEW.listing_id;
  END IF;
  UPDATE core.biddings SET quit_at = now() WHERE listing_id = NEW.listing_id;
  RETURN NULL;
END $$;
-- Adı biddings_over'dan sonra gelir: önce ücretleri ve depozitoyu o kapatır
DROP TRIGGER IF EXISTS biddings_quit ON core.biddings;
CREATE TRIGGER biddings_quit AFTER UPDATE OF status ON core.biddings
  FOR EACH ROW WHEN (OLD.status = 'won' AND NEW.status = 'dropped' OR OLD.status = 'open' AND NEW.status = 'cancelled') EXECUTE FUNCTION core.bidding_quit();

-- Teklif durumuna eklenen: bu ilandan vazgeçildi mi, sahibi daha önce kaç kez vazgeçti (sayfası açık ilanda, aynı rolde)
CREATE OR REPLACE FUNCTION core.bid_quits(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('quit', CASE WHEN b.quit_at IS NOT NULL THEN true END,
           'owner_quit', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id
                                  WHERE o.owner_id = n.owner_id AND s.best = b.best AND s.listing_id <> b.listing_id AND s.quit_at IS NOT NULL), 0)))
    FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id
   WHERE b.listing_id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation'
$$;
REVOKE ALL ON FUNCTION core.bidding_quit(), core.bid_quits(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.bid_quits(uuid) TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
