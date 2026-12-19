-- =============================================================================
-- 036 — Tür her işte: satış, alım ve kiralama işlerine de tür bağlanır.
--
-- Bugüne kadar tür yalnız hizmet işlerinde atanıyordu (işlem sözlüğünde typed=true olanlar: hizmet almak,
-- randevu). İşlem sözlüğünde (031) alım, kiralama, satış ve ilan da artık typed=true. Böylece bu işlerde de
-- seçenekler kullanımla büyür (010) ve ürün kaydı (015) türden çalışabilir.
--
-- Türün hangi işlemlerde geçerli olduğu türün kendi `routes` alanındadır (009 tohumunda emlak gibi).
-- `routes` alanı olmayan eski tür kayıtları hizmet türüdür (hizmet almak + randevu). Modelin o anda kurduğu
-- yeni tür (core.type_create) artık `routes` alanını taşıyabilir: yalnız sözlükte etkin ve tür bağlanan
-- işlemler kabul edilir. Örnek: "cep telefonu" türü alım, satış, kiralama ve ilanda geçerli; "kombi tamiri"
-- türü yalnız hizmette. Böylece "kombimi satıyorum" işine kombi tamiri türü bağlanmaz.
--
-- Çalıştırma (depo klasöründen, 031'den sonra; tekrar çalıştırılabilir). İşlem sözlüğünün tohumu da
-- değiştiği için önce 031 yeniden çalıştırılır:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/031_actions.sql
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/036_typed_routes.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.type_create(p_key text, p_attrs jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_row   core.nodes;
  v_keys  text[];
  v_attrs jsonb;
  v_id    uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'tur acmak icin oturum gerekir' USING ERRCODE = '42501';
  END IF;
  IF p_key !~ '^[a-z][a-z0-9_]{1,39}$' OR jsonb_typeof(p_attrs) IS DISTINCT FROM 'object'
     OR pg_column_size(p_attrs) > 8192 OR core.has_hidden_chars(p_attrs::text) THEN
    RAISE EXCEPTION 'gecersiz tur' USING ERRCODE = '22023';
  END IF;
  SELECT array_agg(k) INTO v_keys FROM jsonb_object_keys(p_attrs) k;
  IF NOT coalesce(v_keys, '{}') <@ ARRAY['label','words','parents','overture','offerings','capabilities','origin','routes'] THEN
    RAISE EXCEPTION 'turde bilinmeyen alan' USING ERRCODE = '22023';
  END IF;
  -- Türün geçerli olduğu işlemler: yalnız işlem sözlüğünde (031) etkin ve tür bağlanan işlemler.
  IF p_attrs ? 'routes' AND (jsonb_typeof(p_attrs -> 'routes') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_attrs -> 'routes') NOT BETWEEN 1 AND 8
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'routes') r
                   WHERE jsonb_typeof(r) IS DISTINCT FROM 'string'
                      OR NOT EXISTS (SELECT 1 FROM core.nodes n
                                      WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.status = 'active'
                                        AND n.name = r #>> '{}'
                                        AND coalesce((n.attributes ->> 'typed')::boolean, false)))) THEN
    RAISE EXCEPTION 'turun islemleri gecersiz' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_key;
  IF FOUND THEN
    IF v_row.status <> 'active' THEN
      RETURN NULL;
    END IF;
    PERFORM core.type_use(p_key);
    RETURN p_key;
  END IF;

  IF EXISTS (SELECT 1 FROM jsonb_array_elements_text(coalesce(p_attrs -> 'parents', '[]')) p
              WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'type'
                                   AND n.name = p AND n.status = 'active')) THEN
    RAISE EXCEPTION 'ust kategori katalogda yok' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements_text(coalesce(p_attrs #> '{overture,cats}', '[]')) c
              WHERE NOT EXISTS (
                SELECT 1 FROM core.nodes n
                 WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.status = 'active'
                   AND n.attributes ->> 'tier' IN ('seed', 'shared')
                   AND (coalesce(n.attributes #> '{overture,cats}', '[]') ? c
                        OR coalesce(n.attributes #> '{overture,near}', '[]') ? c))) THEN
    RAISE EXCEPTION 'Overture kategorisi katalogda yok' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(coalesce(p_attrs -> 'capabilities', '[]')) <> 'array'
     OR NOT ARRAY(SELECT jsonb_array_elements_text(coalesce(p_attrs -> 'capabilities', '[]'))) <@ ARRAY['booking'] THEN
    RAISE EXCEPTION 'bilinmeyen yetenek' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.type_usage WHERE owner_id = v_me AND created AND at > now() - interval '1 day') >= 20 THEN
    RAISE EXCEPTION 'gunluk yeni tur siniri' USING ERRCODE = '54000';
  END IF;

  v_attrs := p_attrs || '{"tier": "emerging"}';
  PERFORM core.catalog_check('type', v_attrs);
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  VALUES (NULL, 'type', p_key, 'public', 'active', 'model', v_attrs)
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN       -- aynı anda başkası açtı
    PERFORM core.type_use(p_key);
    RETURN p_key;
  END IF;
  INSERT INTO core.type_usage (type_id, owner_id, created) VALUES (v_id, v_me, true);
  RETURN p_key;
END $$;

REVOKE ALL ON FUNCTION core.type_create(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_create(text, jsonb) TO n3_app;

COMMIT;
