-- =============================================================================
-- 052 — Yerel model (Bilge) 1. aşama: veri setinde eğitim / değerlendirme ayrımı ve yönetimde sayaç.
--
-- Anayasa 16.3: "Eğitim ve değerlendirme kümeleri ayrı tutulur." 034'ün anonim örnekleri artık bir kümeye
-- bir kez ve kalıcı olarak ayrılır: kümeyi örnek kimliği belirler (md5 ilk baytı < 26, yaklaşık %10 değerlendirme).
-- Kimlik rastgele (uuid v4) olduğundan ayrım rastgeledir; hesaplanan sütun olduğu için hiçbir örnek sonradan küme
-- değiştiremez. Dışa aktarma (app/learning/export.py) aynı metni iki kümeye yazmaz.
--
-- core.admin_learning(): veri setinin sayıları (bekleyen, küme, iş/sohbet, sonuçla kapanan, ay ve iş yolu dökümü).
-- Yalnız sayı döner, örnek metni dönmez; katalog ya da denetim yöneticisi görür (/yonetim › Öğrenme veri seti).
-- Uygulama rolleri tabloyu yine okuyamaz.
--
-- Çalıştırma (depo kökünden, 051'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/052_learning_split.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.learning_samples ADD COLUMN IF NOT EXISTS split text
  GENERATED ALWAYS AS (CASE WHEN get_byte(decode(md5(id::text), 'hex'), 0) < 26 THEN 'eval' ELSE 'train' END) STORED;

CREATE OR REPLACE FUNCTION core.admin_learning() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_roles text[] := core.admin_me();
BEGIN
  IF NOT (v_roles && ARRAY['catalog', 'owner']) THEN
    RAISE EXCEPTION 'yonetici yetkisi yok' USING ERRCODE = '42501';
  END IF;
  RETURN jsonb_build_object(
    'inbox', (SELECT count(*) FROM core.learning_inbox),
    'samples', (SELECT count(*) FROM core.learning_samples),
    'train', (SELECT count(*) FROM core.learning_samples WHERE split = 'train'),
    'eval', (SELECT count(*) FROM core.learning_samples WHERE split = 'eval'),
    'jobs', (SELECT count(*) FROM core.learning_samples WHERE sample ->> 'scope' = 'job'),
    'chats', (SELECT count(*) FROM core.learning_samples WHERE sample ->> 'scope' = 'chat'),
    'confirmed', (SELECT count(*) FROM core.learning_samples
                   WHERE sample ->> 'scope' = 'job' AND (sample ->> 'state' = 'closed'
                         OR jsonb_array_length(coalesce(sample -> 'answers', '[]')) > 0)),
    'months', (SELECT coalesce(jsonb_agg(jsonb_build_object('month', to_char(month, 'YYYY-MM'), 'n', n) ORDER BY month DESC), '[]')
                 FROM (SELECT month, count(*) AS n FROM core.learning_samples GROUP BY month ORDER BY month DESC LIMIT 6) m),
    'kinds', (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', k, 'n', n) ORDER BY n DESC, k), '[]')
                FROM (SELECT sample ->> 'kind' AS k, count(*) AS n FROM core.learning_samples
                       WHERE sample ->> 'scope' = 'job' AND sample ? 'kind' GROUP BY 1) x));
END $$;

REVOKE ALL ON FUNCTION core.admin_learning() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_learning() TO n3_app;

COMMIT;
