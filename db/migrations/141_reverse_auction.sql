-- =============================================================================
-- 141 — Ters ihale ve her işleme tür.
--   1. Ters ihale: alan kişi tavan fiyatını yazar, verenler düşürerek teklif verir, süre bitince en düşük teklif kazanır.
--      Aynı teklif toplama (140) yürütür; yönü işlem kaydındaki `bid.best` söyler (high | low). Teklif gelmezse "Teklif gelmedi".
--   2. Sohbette kurulan her işlem bir ürün ya da hizmet türüne bağlanır (typed). Eskiden önerilenler de.
--
-- Çalıştırma (depo klasöründen, 139'dan sonra; tekrar çalıştırılabilir; 140 çalıştırılmadıysa onu da kurar):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/141_reverse_auction.sql
-- Ardından site yeniden başlatılır.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 140_auctions.sql
BEGIN;
SET ROLE n3_admin;
UPDATE core.nodes SET attributes = attributes || '{"typed": true}'
 WHERE owner_id IS NULL AND kind = 'action' AND source = 'model' AND status IN ('proposed', 'active') AND NOT attributes ? 'typed';
RESET ROLE;
COMMIT;
