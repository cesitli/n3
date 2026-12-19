-- =============================================================================
-- 027 — Esnaf ve sanatkâr meslek kolları: rol sözlüğü (taksonomi) olarak resmî liste.
--
-- Kaynak: T.C. Ticaret Bakanlığı, Esnaf ve Sanatkârlar Genel Müdürlüğü "Sektör - Meslek - NACE Kodları"
-- (2026.03 sürümü: 11 sektör, 184 meslek kolu, 1534 NACE Rev. 2.1 kodu). Excel'den
-- db/seed/esnaf_meslek_build.py ile db/seed/esnaf_meslek.json üretilir; bu migration onu yükler.
--
-- Kodda değil veridedir (Anayasa 1.2): core.nodes içinde sahipsiz (owner_id NULL) platform düğümleri.
--   kind='sector'      sektör           attributes = {label, code, official_label, scheme, source_version}
--   kind='occupation'  meslek kolu      attributes = {label, code, parents: [sektör anahtarı],
--                                                     nace: {"47.79.04": "tanım", ...}, scheme, source_version}
-- Anahtar resmî koddan türer: sektör 'A' -> esnaf_a, meslek kolu 'A.01' -> esnaf_a01.
-- Bağ 009'daki türlerle aynı biçimde attributes.parents ile kurulur (sabit ağaç kodu yok).
-- scheme = 'esnaf_meslek': başka bir resmî sınıflama (oda, borsa, MYK ...) aynı kind'larla, kendi
-- scheme'iyle eklenir; hiçbir sektör veya meslek koda yazılmaz.
--
-- Rol sözlüğüdür, kapı değildir: kullanıcının rolü (kind='role', 016/roles.py) ve platform türleri
-- (kind='type', 009) buraya ileride `occupation` anahtarıyla bağlanabilir; bu migration yalnız sözlüğü kurar.
-- NACE kodları referanstır (işletme rehberi ve resmî kayıtla eşleştirme için); karar vermez.
--
-- Resmî liste olduğu için tohum 'active' + 'public' yüklenir (026'daki sinyallerden farklı olarak onay
-- beklemez); uygulama okuyabilir, yazamaz. Liste yenilendiğinde (yeni Excel -> yeni JSON) aynı migration
-- yeniden çalıştırılır: değişen tanımlar güncellenir, listeden düşen kayıtlar arşivlenir (silinmez),
-- geri gelen kayıt yeniden açılır. Yöneticinin elle arşivlediği kayıt yeniden açılmaz.
--
-- Çalıştırma (depo klasöründen, 003'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/027_esnaf_meslek.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set meslek `cat db/seed/esnaf_meslek.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Sözlük kaydının biçimi (sektör ve meslek kolu).
CREATE OR REPLACE FUNCTION core.occupation_check(p_kind text, p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_kind NOT IN ('sector', 'occupation') OR coalesce(p_key, '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'meslek: tur sector | occupation, anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 49152
     OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 80
     OR length(btrim(coalesce(p_attrs ->> 'code', ''))) NOT BETWEEN 1 AND 20
     OR coalesce(p_attrs ->> 'scheme', '') !~ '^[a-z][a-z0-9_]{1,39}$'
     OR core.has_hidden_chars(p_attrs::text) THEN
    RAISE EXCEPTION 'meslek: % nitelikleri gecersiz (label, code, scheme)', p_key USING ERRCODE = '22023';
  END IF;
  IF p_kind = 'occupation' AND (
       jsonb_typeof(p_attrs -> 'parents') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_attrs -> 'parents') NOT BETWEEN 1 AND 5
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'parents') p
                   WHERE jsonb_typeof(p) IS DISTINCT FROM 'string' OR (p #>> '{}') !~ '^[a-z][a-z0-9_]{1,39}$')
       OR jsonb_typeof(p_attrs -> 'nace') IS DISTINCT FROM 'object'
       OR EXISTS (SELECT 1 FROM jsonb_each(p_attrs -> 'nace') x
                   WHERE x.key !~ '^\d{2}\.\d{2}\.\d{2}$' OR jsonb_typeof(x.value) IS DISTINCT FROM 'string'
                      OR length(btrim(x.value #>> '{}')) NOT BETWEEN 1 AND 500)) THEN
    RAISE EXCEPTION 'meslek: % icin parents[] ve nace {kod: tanim} gecersiz', p_key USING ERRCODE = '22023';
  END IF;
END $$;

-- Tohum yükleyici: belge {source: {version}, sectors: [...], occupations: [...]}; scheme belgeye verilir.
-- Yalnız bu scheme'in tohum kayıtlarına dokunur (source = 'seed'). Dönüş: eklenen, güncellenen, arşivlenen.
CREATE OR REPLACE FUNCTION core.occupation_seed(p_scheme text, p_doc jsonb,
  OUT added integer, OUT updated integer, OUT archived integer)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ver  text := p_doc #>> '{source,version}';
  v_rows jsonb;
BEGIN
  IF coalesce(v_ver, '') = '' OR p_scheme !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'meslek: kaynak surumu ve scheme zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT jsonb_agg(r) INTO v_rows FROM (
    SELECT jsonb_build_object('kind', 'sector', 'key', s ->> 'key',
             'attrs', (s - 'key') || jsonb_build_object('scheme', p_scheme, 'source_version', v_ver)) AS r
      FROM jsonb_array_elements(coalesce(p_doc -> 'sectors', '[]')) s
    UNION ALL
    SELECT jsonb_build_object('kind', 'occupation', 'key', o ->> 'key',
             'attrs', (o - 'key') || jsonb_build_object('scheme', p_scheme, 'source_version', v_ver))
      FROM jsonb_array_elements(coalesce(p_doc -> 'occupations', '[]')) o) q;
  IF v_rows IS NULL THEN
    RAISE EXCEPTION 'meslek: belge bos' USING ERRCODE = '22023';
  END IF;

  -- Biçim, anahtar tekliği ve üst bağ belgenin içinde denetlenir; bozuk belge hiçbir şey yazmaz.
  PERFORM core.occupation_check(r ->> 'kind', r ->> 'key', r -> 'attrs') FROM jsonb_array_elements(v_rows) r;
  IF (SELECT count(DISTINCT (r ->> 'kind', r ->> 'key')) FROM jsonb_array_elements(v_rows) r)
     <> jsonb_array_length(v_rows) THEN
    RAISE EXCEPTION 'meslek: ayni anahtar iki kez' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r, jsonb_array_elements_text(r #> '{attrs,parents}') p
              WHERE r ->> 'kind' = 'occupation'
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) s
                                 WHERE s ->> 'kind' = 'sector' AND s ->> 'key' = p)) THEN
    RAISE EXCEPTION 'meslek: ust sektor belgede yok' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.nodes n, jsonb_array_elements(v_rows) r
              WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key'
                AND (n.source IS DISTINCT FROM 'seed' OR n.attributes ->> 'scheme' IS DISTINCT FROM p_scheme)) THEN
    RAISE EXCEPTION 'meslek: anahtar baska bir kayitta kullaniliyor' USING ERRCODE = '23505';
  END IF;

  WITH ins AS (
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    SELECT NULL, r ->> 'kind', r ->> 'key', 'public', 'active', 'seed', r -> 'attrs'
      FROM jsonb_array_elements(v_rows) r
    ON CONFLICT (kind, name) WHERE owner_id IS NULL DO NOTHING
    RETURNING 1)
  SELECT count(*) INTO added FROM ins;

  -- Değişen tanım güncellenir; listeden düşüp geri gelen yeniden açılır (elle arşivlenen kapalı kalır).
  WITH upd AS (
    UPDATE core.nodes n
       SET attributes = r -> 'attrs',
           status = CASE WHEN n.attributes ? 'dropped_in' THEN 'active' ELSE n.status END,
           visibility = CASE WHEN n.attributes ? 'dropped_in' THEN 'public' ELSE n.visibility END
      FROM jsonb_array_elements(v_rows) r
     WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key' AND n.source = 'seed'
       AND n.attributes IS DISTINCT FROM r -> 'attrs'
    RETURNING 1)
  SELECT count(*) INTO updated FROM upd;

  -- Listeden düşenler arşivlenir (bağları kopmasın diye silinmez).
  WITH arc AS (
    UPDATE core.nodes n
       SET status = 'archived', attributes = n.attributes || jsonb_build_object('dropped_in', v_ver)
     WHERE n.owner_id IS NULL AND n.kind IN ('sector', 'occupation') AND n.source = 'seed'
       AND n.attributes ->> 'scheme' = p_scheme AND NOT n.attributes ? 'dropped_in'
       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
                        WHERE r ->> 'kind' = n.kind AND r ->> 'key' = n.name)
    RETURNING 1)
  SELECT count(*) INTO archived FROM arc;
END $$;

-- NACE kodundan meslek koluna (işletme rehberi ve resmî kayıt eşleştirmesi). Tam kod (47.79.04) ya da
-- üst düzey önek (47 / 47.79) kabul edilir. Yalnız etkin kayıtlar; uygulama RLS ile okur (herkese açık).
CREATE INDEX IF NOT EXISTS nodes_occupation_nace_idx ON core.nodes USING gin ((attributes -> 'nace'))
  WHERE owner_id IS NULL AND kind = 'occupation';

CREATE OR REPLACE FUNCTION core.occupations_for_nace(p_code text)
RETURNS TABLE (key text, label text, code text, sector_key text, sector_label text, nace_code text, nace_label text)
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_code text := btrim(coalesce(p_code, ''));
BEGIN
  IF v_code !~ '^\d{2}(\.\d{2}(\.\d{2})?)?$' THEN
    RAISE EXCEPTION 'NACE kodu 47, 47.79 ya da 47.79.04 biciminde olmali' USING ERRCODE = '22023';
  END IF;
  RETURN QUERY
  SELECT o.name, o.attributes ->> 'label', o.attributes ->> 'code', s.name, s.attributes ->> 'label',
         x.key, x.value #>> '{}'
    FROM core.nodes o
    CROSS JOIN LATERAL jsonb_each(o.attributes -> 'nace') x
    LEFT JOIN core.nodes s ON s.owner_id IS NULL AND s.kind = 'sector' AND s.status = 'active'
                          AND s.name = o.attributes #>> '{parents,0}'
   WHERE o.owner_id IS NULL AND o.kind = 'occupation' AND o.status = 'active'
     AND (CASE WHEN length(v_code) = 8 THEN o.attributes -> 'nace' ? v_code ELSE true END)
     AND (x.key = v_code OR x.key LIKE v_code || '.%')
   ORDER BY o.attributes ->> 'code', x.key;
END $$;

REVOKE ALL ON FUNCTION core.occupation_check(text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.occupation_seed(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.occupations_for_nace(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.occupations_for_nace(text) TO n3_app, n3_worker;

SELECT * FROM core.occupation_seed('esnaf_meslek', :'meslek'::jsonb);

COMMIT;
