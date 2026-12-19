-- =============================================================================
-- 032 — Planlama akışı: "planlamak" bir teklif ya da ilan değildir.
--
-- "Bu akşam iş yemeği", "arkadaşlarla yarın akşam buluşmak" gibi işler bugüne kadar ticari bir yola
-- (hizmet almak: "teklif iste") düşüyordu. Bu migration işlem sözlüğüne üçüncü sohbet akışını ekler:
--
--   flow = 'plan'   kimlerle / ne zaman / nerede toplanır (sorular işlemin `steps` etiketlerinden gelir),
--                   özet onaylanınca iş işlemin ilk sonucuyla kapanır; kimseden teklif istenmez, ilan açılmaz.
--
-- Değişiklik veride ve iki tekrar çalıştırılabilir migration'dadır; bu dosya onları yeniden çalıştırır:
--   - 030: yeni sonuç türü `plan_made` ("Plan yapıldı").
--   - 031: core.action_check 'plan' akışını tanır; tohum (db/seed/actions.json) `plan_event` işlemini yazar.
-- Yeni kurulumda 030 ve 031 zaten bu hâliyle çalışır; 032 yalnız eski kurulumu günceller.
--
-- Çalıştırma (depo klasöründen, 031'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/032_plan_flow.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 030_outcomes.sql
\ir 031_actions.sql
