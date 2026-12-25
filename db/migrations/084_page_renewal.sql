-- =============================================================================
-- 084 — Yayın süresi biten sayfa: iletişim ve formlar kapanır, sahibi aynı sayfayı yeniler (005, 076 ve 082'nin devamı;
--       Anayasa 13.11, 13.13).
--
--   * Süresi biten işletme sayfası 30 gün daha kendi bağlantısıyla açılır; telefon, adres ve istek formları görünmez.
--   * Yenileme aynı kaydı uzatır: adres, yorumlar ve randevu geçmişi yerinde kalır. Yayın ücreti açıksa yenileme de o
--     ücrettir; ödeme gelince core.paid_publish aynı kaydı yeniden açar (`on_payment.listing_id`, 076).
--   * Sayfanın işi (intents) sayfadan 30 gün sonra kapanır; daha önce ikisi aynı anda bitiyor, sahibi yenileyemiyordu.
--
-- Uygulama tarafındaki süre: app/agent/booking.py ENDED_DAYS. Yeni tablo ya da alan yoktur: işletmenin yazıp açtığı
-- iletişim `attributes.contact` altındadır (app/agent/booking.py Contact).
-- Çalıştırma (depo klasöründen, 083'ten sonra; tekrar çalıştırılabilir; 076'yı da çalıştırır):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/084_page_renewal.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 076_pay_and_publish.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.intents i SET ttl_expires_at = (n.attributes ->> 'expires_at')::timestamptz + interval '30 days'
  FROM core.nodes n
 WHERE i.kind = 'offer_booking' AND i.phase = 'booking_live' AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled')
   AND n.id::text = i.constraints ->> 'listing_id' AND n.owner_id = i.owner_id AND n.kind = 'listing' AND n.status = 'active'
   AND i.ttl_expires_at < (n.attributes ->> 'expires_at')::timestamptz + interval '30 days';

RESET ROLE;
COMMIT;
