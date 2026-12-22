-- =============================================================================
-- 087 — Yönetim ekranında kişi adı "Bilgilerim"den gelir (069 düzeltmesi).
--
-- "Bilgilerim"e yazılan ad kişinin düğümünde attributes.profile.name alanında durur (029, app/profile.py).
-- core.admin_name yalnız düğümün name sütununa bakıyordu; misafir olarak başlayan her hesapta bu sütun
-- 'Misafir' kaldığı için adını yazmış yönetici de "Adı yazılmamış hesap" görünüyordu. Sıra app/profile.py
-- ile aynıdır: önce Bilgilerim'deki ad, yoksa düğümün adı, 'Misafir' ise NULL.
-- Yönetici listesi, kişi arama, bekleyen öneriler ve denetim izi bu fonksiyonu kullanır. Yetkisi değişmez:
-- uygulama onu doğrudan çağıramaz (069).
--
-- Çalıştırma (depo klasöründen, 069'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/087_admin_names.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.admin_name(p_node uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT left(coalesce(nullif(btrim(attributes #>> '{profile,name}'), ''), nullif(name, 'Misafir')), 80)
    FROM core.nodes WHERE id = p_node AND kind = 'person'
$$;
REVOKE ALL ON FUNCTION core.admin_name(uuid) FROM PUBLIC;

RESET ROLE;
COMMIT;
