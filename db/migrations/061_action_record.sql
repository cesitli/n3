-- =============================================================================
-- 061 — Sözlükte olmayan işlem: model önerir, çekirdek denetler, öneren hemen kullanır.
--
-- Kullanıcı sözlükte olmayan bir iş istediğinde ("fatura kesmek", "dilekçe yazmak") iş eskiden hiçbir yola
-- bağlanamıyor ve sonuçsuz kalıyordu. Şimdi model işlemi JSON kaydı olarak önerir (ad, sorular, akış, risk);
-- çekirdek kaydı 031 kuralıyla denetler ve `core.action_need` ile önerir. Öneren kullanıcının işi bu tanımla
-- hemen yürür; işlemin herkese açılması 031'deki kanıt eşiğine (5 kullanıcı) ya da yönetici onayına bağlı kalır.
--
-- Dördüncü sohbet akışı:
--   flow = 'record'  bilgiler işlemin sorularıyla toplanır, özet onaylanınca belge (özet metin) hazırlanır ve
--                    iş `prepared` ("Hazırlandı") sonucuyla kapanır. Kimseye bir şey gönderilmez, teklif istenmez,
--                    ilan açılmaz. Yasal belge (e-fatura gibi) kesilmez; yalnız bilgiler toplanır.
--
-- Değişiklik iki tekrar çalıştırılabilir migration'dadır; bu dosya onları yeniden çalıştırır (032 gibi):
--   - 030: yeni sonuç türü `prepared` ("Hazırlandı").
--   - 031: action_check 'record' akışını tanır; öneri plan ve record akışlarını da kullanabilir;
--          core.action_need (öner + kayıtlı tanımı al) ve core.action_proposals (önerilenlerin tanımı).
--
-- Çalıştırma (depo klasöründen, 031'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/061_action_record.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 030_outcomes.sql
\ir 031_actions.sql
