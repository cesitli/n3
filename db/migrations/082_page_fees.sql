-- =============================================================================
-- 082 — Sayfa yayını ve randevu formu iki ayrı ücret kalemi (031, 055, 070 ve 076'nın devamı; Anayasa 7).
--
--   * Fiyat sözlüğüne iki kalem eklenir: page_publish (sayfa yayını) ve booking_form (randevu ya da kiralama formu).
--     İkisi de fiyatsız ve kapalı yüklenir: yönetici fiyat açana kadar ücretsizdir.
--   * Hangi adımın ücretli olduğu ve hangi modülleri açtığı (`opens`) sayfa kurma işleminin kaydındadır
--     (db/seed/actions.json). Kurallar 031'dedir; bu dosya onu yeniden çalıştırır.
--   * Form ücreti ödenmeden sayfa yayına girer ama form kapalı durur (attributes.form_locked). Kredi yetiyorsa ücret
--     krediden düşer; yetmiyorsa yalnız o ücret ödenir ve ödeme gelince form açılır (076'daki core.paid_publish).
--   * Fiyat açılmadan yayına girmiş sayfaların formu, sayfanın süresi bitene kadar açık kalır.
--
-- 055 yeniden çalıştırılmaz (yalnız tohum işlevi çağrılır). 055, 074 ya da 076 yeniden çalıştırılırsa bu da çalıştırılmalı.
-- Çalıştırma (depo klasöründen, 081'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/082_page_fees.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
\ir 076_pay_and_publish.sql
\set credit `cat db/seed/credit.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT core.credit_seed(:'credit'::jsonb) AS fiyat_kalemi;
UPDATE core.nodes n SET attributes = n.attributes || jsonb_build_object('basis', p.value -> 'basis')
  FROM jsonb_each(:'credit'::jsonb -> 'prices') p
 WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p.key AND jsonb_typeof(p.value -> 'basis') = 'array'
   AND n.attributes -> 'basis' IS DISTINCT FROM p.value -> 'basis';

RESET ROLE;
COMMIT;
