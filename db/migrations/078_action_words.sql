-- =============================================================================
-- 078 — Yol kartı ve modelsiz tahmin işlem sözlüğünden (031'in devamı).
--
--   * "Ne yapmak istiyorsun?" kartının seçenekleri koddaki listeden değil etkin işlemlerden kurulur. `choice`
--     bu kartta görünen metindir (yoksa işlemin adı).
--   * Model yokken cümleden işlemi bulan kökler (`words`, `weak_words`) db/seed/chat_hints.json'dan işlemin kendi
--     kaydına taşındı: yeni işlem eklenince tahmin de onu tanır, kod değişmez.
--
-- 031'i yeniden çalıştırır: yeni alanlar tanınır ve işlem tohumu yazılır (yöneticinin kapattığı işlem açılmaz).
-- Çalıştırma (depo klasöründen, 077'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/078_action_words.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
