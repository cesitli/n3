-- =============================================================================
-- 143 — İlan sayfasında teklifler tek tek.
--
-- Teklif bölümünde yalnız en iyi tutar ve sayı yazıyordu; ilan sahibi kaç kişiden ne geldiğini açıp göremiyordu.
--   * core.bid_list: tekliflerin tutarı ve zamanı, en iyiden başlayarak. Bakan kendi teklifini tanır.
--   * Yalnız ilan sahibine: hangi teklifler aynı kişinin (1., 2. teklif veren) ve o kişinin burada tamamladığı iş sayısı.
--     İş sayısı yalnız bunu teklif verirken koşullarda okumuş olanlar için döner (koşul sürümü b2 ve sonrası).
--   * Ad ve numara burada hiç dönmez; kazananınki eskisi gibi yalnız ilan sahibine, süre bitince gider (140).
-- Çalıştırılmazsa ayrıntı açılınca "henüz kurulmadı" yazar, teklif toplama bugünkü gibi sürer.
--
-- Çalıştırma (depo klasöründen, 141'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/143_bid_list.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.bid_list(p_listing uuid, p_limit integer DEFAULT 50) RETURNS SETOF jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH a AS (
    SELECT b.listing_id, b.best, b.winner_bid, n.owner_id = core.current_owner() AS own
      FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id
     WHERE b.listing_id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation'
  ), who AS (
    SELECT x.bidder_id, row_number() OVER (ORDER BY min(x.created_at), min(x.id::text)) AS no, max(x.terms) >= 'b2' AS told FROM core.bids x WHERE x.listing_id = p_listing GROUP BY 1
  ), top AS (
    SELECT x.* FROM core.bids x, a WHERE x.listing_id = a.listing_id
     ORDER BY CASE a.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC LIMIT least(greatest(p_limit, 1), 200)
  )
  SELECT jsonb_strip_nulls(jsonb_build_object(
           'amount', x.amount_try, 'at', x.created_at,
           'mine', CASE WHEN x.bidder_id = core.current_owner() THEN true END,
           'won', CASE WHEN x.id = a.winner_bid THEN true END,
           'who', CASE WHEN a.own THEN w.no END,
           'done', CASE WHEN a.own AND w.told THEN
              (SELECT count(*) FROM core.results r WHERE r.state = 'confirmed' AND x.bidder_id IN (r.provider_id, r.customer_id))
            + (SELECT count(*) FROM core.biddings d JOIN core.bids y ON y.id = d.winner_bid WHERE d.status = 'sold' AND y.bidder_id = x.bidder_id) END))
    FROM top x JOIN a ON true JOIN who w USING (bidder_id)
   ORDER BY CASE a.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC
$$;
CREATE INDEX IF NOT EXISTS biddings_winner_idx ON core.biddings (winner_bid) WHERE winner_bid IS NOT NULL;
REVOKE ALL ON FUNCTION core.bid_list(uuid, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.bid_list(uuid, integer) TO n3_app;

RESET ROLE;
COMMIT;
