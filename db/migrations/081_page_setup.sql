-- =============================================================================
-- 081 — Sayfa kurulumu veriden gelir ve kullanımla öğrenir (031, 078, 079'un devamı; Anayasa 1.2, 16.2).
--
--   * Kurulumun adım sırası, fiyat birimleri, boş formun gün ve saatleri, hangi sözcükte hangi modülün önerileceği
--     sayfa kurma işleminin kaydındadır (`setup`). Ana ekranın örnek cümleleri (`examples`) ve karşı tarafa sorulan
--     zamanın seçenekleri (adımın `options` alanı) da işlemin kaydındadır. Kodda sektör adı ve seçenek listesi kalmaz.
--   * Katalog yöneticisi sözcükleri, örnekleri ve kurulumu düzenler (core.admin_action_edit); düzenlediği, tohum yeniden
--     çalışınca da kalır (core.action_edits). Bu kurallar 031'dedir; bu dosya onu yeniden çalıştırır.
--   * core.setup_use: yayınlanan sayfanın türü, açık yetenekleri, saatleri, birimleri ve sunulanların adları, işletme
--     başına bir kayıt. Bir değer aynı türde 5 farklı işletmede görülünce o türde öneri olur (core.setup_learned).
--     Fiyat, ad, konum ve kişi bilgisi yazılmaz; kimin kullandığı döndürülmez.
--
-- Çalıştırma (depo klasöründen, 080'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/081_page_setup.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.setup_use (
  type_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  caps     text[] NOT NULL DEFAULT '{}',
  hours    jsonb,                          -- {"days","open","close"}; yalnız randevulu sayfada
  step     smallint,
  units    text[] NOT NULL DEFAULT '{}',
  items    jsonb NOT NULL DEFAULT '[]',    -- [{"k","name","minutes"?,"unit"?}] (birim 083)
  at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (type_id, owner_id)
);
CREATE INDEX IF NOT EXISTS setup_use_owner_idx ON core.setup_use (owner_id);
ALTER TABLE core.setup_use ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.setup_use FORCE ROW LEVEL SECURITY;

-- Uygulama: yayınlanan sayfanın kaydı (kişi başına tür başına tek satır; en çok 20 tür).
CREATE OR REPLACE FUNCTION core.setup_observe(p_type text, p jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_type uuid;
  v_h    jsonb := p -> 'hours';
BEGIN
  SELECT id INTO v_type FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
  IF v_me IS NULL OR v_type IS NULL THEN
    RETURN false;
  END IF;
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR pg_column_size(p) > 8192 OR core.has_hidden_chars(p::text)
     OR p::text ~* '(https?://|www\.|javascript:|<\s*[a-z/!?])'
     OR jsonb_typeof(p -> 'caps') IS DISTINCT FROM 'array' OR jsonb_typeof(p -> 'units') IS DISTINCT FROM 'array'
     OR jsonb_typeof(p -> 'items') IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'sayfa kaydi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF jsonb_array_length(p -> 'caps') > 10 OR jsonb_array_length(p -> 'units') > 30 OR jsonb_array_length(p -> 'items') > 30
     OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'caps') c WHERE c !~ '^[a-z][a-z0-9_]{1,39}$')
     OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'units') u WHERE NOT core.unit_ok(u))
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(p -> 'items') i
                 WHERE coalesce(i ->> 'k', '') !~ '^[a-z0-9]{1,40}$' OR length(btrim(coalesce(i ->> 'name', ''))) NOT BETWEEN 2 AND 40
                    OR coalesce(i ->> 'minutes', '30') !~ '^[0-9]{1,3}$'
                    OR (i ? 'unit' AND NOT core.unit_ok(i ->> 'unit')))
     OR (v_h IS NOT NULL AND (jsonb_typeof(v_h -> 'days') IS DISTINCT FROM 'array'
         OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof(v_h -> 'days') = 'array' THEN v_h -> 'days' ELSE '[]' END) d
                     WHERE d !~ '^[1-7]$')
         OR coalesce(v_h ->> 'open', '') !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
         OR coalesce(v_h ->> 'close', '') !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'))
     OR coalesce(p ->> 'step', '30') NOT IN ('10', '15', '20', '30', '60') THEN
    RAISE EXCEPTION 'sayfa kaydi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.setup_use WHERE owner_id = v_me AND type_id <> v_type) >= 20 THEN
    RETURN false;
  END IF;
  INSERT INTO core.setup_use (type_id, owner_id, caps, hours, step, units, items)
  VALUES (v_type, v_me, array(SELECT DISTINCT jsonb_array_elements_text(p -> 'caps')),
          CASE WHEN v_h IS NOT NULL THEN jsonb_build_object('days', v_h -> 'days', 'open', v_h ->> 'open', 'close', v_h ->> 'close') END,
          (p ->> 'step')::smallint, array(SELECT DISTINCT jsonb_array_elements_text(p -> 'units')), p -> 'items')
  ON CONFLICT (type_id, owner_id) DO UPDATE SET caps = EXCLUDED.caps, hours = EXCLUDED.hours, step = EXCLUDED.step,
     units = EXCLUDED.units, items = EXCLUDED.items, at = now();
  RETURN true;
END $$;

-- Uygulama: türlerin öğrenilmiş kurulumu. Her değer en az 5 farklı işletmeden; yetenek, işletmelerin yarısından çoğu açtıysa.
CREATE OR REPLACE FUNCTION core.setup_learned(p_types text[]) RETURNS TABLE (type text, data jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, jsonb_strip_nulls(jsonb_build_object(
      'caps', (SELECT jsonb_agg(c ORDER BY k DESC, c) FROM (SELECT c, count(*) AS k FROM core.setup_use u, unnest(u.caps) c
                WHERE u.type_id = n.id GROUP BY c HAVING count(*) >= 5 AND count(*) * 2 > x.total) q),
      'hours', (SELECT u.hours FROM core.setup_use u WHERE u.type_id = n.id AND u.hours IS NOT NULL
                 GROUP BY u.hours HAVING count(*) >= 5 ORDER BY count(*) DESC, u.hours LIMIT 1),
      'step', (SELECT u.step FROM core.setup_use u WHERE u.type_id = n.id AND u.step IS NOT NULL
                GROUP BY u.step HAVING count(*) >= 5 ORDER BY count(*) DESC, u.step LIMIT 1),
      'units', (SELECT jsonb_agg(c ORDER BY k DESC, c) FROM (SELECT c, count(*) AS k FROM core.setup_use u, unnest(u.units) c
                 WHERE u.type_id = n.id GROUP BY c HAVING count(*) >= 5) q),
      'items', (SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object('name', q.name, 'minutes', q.minutes,
                         -- 083: kalemin birimi; o kalemde en az 5 işletme aynı birimi yazdıysa
                         'unit', (SELECT z.x ->> 'unit' FROM (SELECT u.owner_id, jsonb_array_elements(u.items) AS x
                                                                FROM core.setup_use u WHERE u.type_id = n.id) z
                                   WHERE z.x ->> 'k' = q.k AND z.x ? 'unit' GROUP BY z.x ->> 'unit'
                                  HAVING count(DISTINCT z.owner_id) >= 5
                                   ORDER BY count(DISTINCT z.owner_id) DESC, z.x ->> 'unit' LIMIT 1))) ORDER BY q.c DESC, q.k)
                  FROM (SELECT i ->> 'k' AS k, count(DISTINCT u.owner_id) AS c, mode() WITHIN GROUP (ORDER BY i ->> 'name') AS name,
                               mode() WITHIN GROUP (ORDER BY (i ->> 'minutes')::integer) AS minutes
                          FROM core.setup_use u, jsonb_array_elements(u.items) i WHERE u.type_id = n.id
                         GROUP BY i ->> 'k' HAVING count(DISTINCT u.owner_id) >= 5 ORDER BY 2 DESC, 1 LIMIT 20) q)))
    FROM core.nodes n CROSS JOIN LATERAL (SELECT count(*) AS total FROM core.setup_use u WHERE u.type_id = n.id) x
   WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.status = 'active' AND n.name = ANY (p_types[1:20]) AND x.total >= 5
$$;

REVOKE ALL ON core.setup_use FROM PUBLIC;
REVOKE ALL ON FUNCTION core.setup_observe(text, jsonb), core.setup_learned(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.setup_observe(text, jsonb), core.setup_learned(text[]) TO n3_app;

RESET ROLE;
COMMIT;
