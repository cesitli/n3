-- =============================================================================
-- 026 — Ön süzgeç sinyalleri (Anayasa 16.1, katman 0: kural).
--
-- Niyet çıkarımından ÖNCE, modelsiz ve bedava çalışan Türkçe anahtar kelime ipuçları: aciliyet, zaman,
-- bütçe yönü, konum biçimi ("acil", "yarın", "ucuz", "eve gelsin" ...). Sonuç bir KARAR değil İPUCUDUR:
-- modele "on_sinyaller" olarak gider (zaten söylenmiş olanı yeniden sormasın) ve talebin kaydına yazılır
-- (katmanın payı ölçülsün). Fiyat değildir; bütçe yalnız kullanıcının kendi ifadesinin kabaca yönüdür.
--
-- Kodda değil veridedir: core.nodes içinde sahipsiz (owner_id NULL) kind='signal' düğümleri.
--   attributes = {label, dimension: urgency|time|budget|location, value, weight 0..1, words[]}
--   words: Türkçe kelime ya da kelime grubu; sonda * varsa ek alabilir ("mahalle*" -> "mahallemde").
-- Sektöre bağlı değildir; yeni sinyal yalnız veriyle eklenir.
--
-- Durum: tohum 'proposed' + 'private' yüklenir; uygulama GÖRMEZ (RLS: yalnız public düğümler).
-- Katalog yöneticisi (017, rol 'catalog') onaylarsa 'active' + 'public' olur; arşivlerse kullanılmaz.
-- Her karar denetim izine yazılır. Tohum yalnız EKSİK kayıtları ekler; yöneticinin kararını ezmez.
-- Kaynak: n3-matrix-system detectors/ (urgency, time, budget, location) kelime listeleri, ayıklanmış.
--
-- Çalıştırma (depo klasöründen, 017'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/026_signals.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set signals `cat db/seed/signals.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Sinyal kaydının biçimi (tohum ve yönetici kararı aynı kurala bakar).
CREATE OR REPLACE FUNCTION core.signal_check(p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'sinyal: anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 8192
     OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 80
     OR coalesce(p_attrs ->> 'dimension', '') NOT IN ('urgency', 'time', 'budget', 'location')
     OR coalesce(p_attrs ->> 'value', '') !~ '^[a-z][a-z0-9_]{1,29}$'
     OR jsonb_typeof(p_attrs -> 'weight') IS DISTINCT FROM 'number'
     OR (p_attrs ->> 'weight')::numeric NOT BETWEEN 0 AND 1
     OR jsonb_typeof(p_attrs -> 'words') IS DISTINCT FROM 'array'
     OR jsonb_array_length(p_attrs -> 'words') NOT BETWEEN 1 AND 60
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'words') w
                 WHERE jsonb_typeof(w) IS DISTINCT FROM 'string'
                    OR length(btrim(w #>> '{}')) NOT BETWEEN 2 AND 40
                    OR (w #>> '{}') ~ '[^[:alnum:] *çğıöşüÇĞİÖŞÜâîû]') THEN
    RAISE EXCEPTION 'sinyal: nitelikler gecersiz (label, dimension, value, weight 0..1, words[1..60])'
      USING ERRCODE = '22023';
  END IF;
END $$;

-- Katalog yöneticisi: sinyaller (önerilenler önce).
CREATE OR REPLACE FUNCTION core.admin_signals()
RETURNS TABLE (key text, label text, dimension text, value text, weight numeric, words jsonb, status text,
               updated_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT n.name, n.attributes ->> 'label', n.attributes ->> 'dimension', n.attributes ->> 'value',
         (n.attributes ->> 'weight')::numeric, n.attributes -> 'words', n.status, n.updated_at
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'signal'
   ORDER BY n.status = 'proposed' DESC, n.status = 'active' DESC, n.attributes ->> 'dimension', n.name;
END $$;

-- Katalog yöneticisi: onayla (etkin, herkese açık) ya da arşivle. Arşivlenen yeniden onaylanabilir.
CREATE OR REPLACE FUNCTION core.admin_signal_decide(p_key text, p_action text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.admin_need('catalog');
  v_row core.nodes;
BEGIN
  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = 'signal' AND name = p_key FOR UPDATE;
  IF NOT FOUND OR p_action NOT IN ('activate', 'archive') THEN
    RAISE EXCEPTION 'sinyal bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_action = 'activate' THEN
    PERFORM core.signal_check(v_row.name, v_row.attributes);
    UPDATE core.nodes SET status = 'active', visibility = 'public' WHERE id = v_row.id;
  ELSE
    UPDATE core.nodes SET status = 'archived', visibility = 'private' WHERE id = v_row.id;
  END IF;
  PERFORM core.admin_write_log(v_me, 'signal.' || p_action, 'signal', v_row.id, p_reason,
                               jsonb_build_object('key', p_key));
END $$;

REVOKE ALL ON FUNCTION core.signal_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_signals() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_signal_decide(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_signals() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_signal_decide(text, text, text) TO n3_app;

-- Tohum: yalnız eksik kayıtlar, 'proposed' + 'private'. Biçimi bozuk kayıt yüklenmez (hata verir).
SELECT count(*) AS denetlenen_sinyal
  FROM (SELECT core.signal_check(s ->> 'key', s - 'key')
          FROM jsonb_array_elements((:'signals'::jsonb) -> 'signals') s) c;
WITH ins AS (
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  SELECT NULL, 'signal', s ->> 'key', 'private', 'proposed', 'seed', s - 'key'
    FROM jsonb_array_elements((:'signals'::jsonb) -> 'signals') s
  ON CONFLICT DO NOTHING
  RETURNING 1)
SELECT count(*) AS eklenen_sinyal FROM ins;

COMMIT;
