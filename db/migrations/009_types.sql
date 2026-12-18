-- =============================================================================
-- N3 009: Kullanımla büyüyen tür kataloğu (kind='type')
--
-- 006'daki iki ayrı liste (kind='trade' iş türleri, kind='service_type' işletme türleri) tek yapıda
-- birleşir: her ürün / hizmet / işletme türü bir 'type' düğümüdür. Üst kategoriler de türdür;
-- bağ attributes.parents ile kurulur (birden çok üst olabilir, sabit ağaç yok).
--
-- Katalog bir KAPI değil, İPUCUDUR:
--   - Uyan tür yoksa model türü o anda kurar; çekirdek denetler ve açar (core.type_create).
--     Tür onu kuranın işinde HEMEN çalışır. Üst kategori ve Overture kategorisi yalnız var olanlardan seçilir.
--   - Aynı türü başka kullanıcılar da kullandıkça sayaç artar (core.type_use, kişi başı bir kez).
--     SHARE_USERS (5) farklı kullanıcıya ulaşan tür kendiliğinden ortak listeye geçer (tier='shared').
--   - Yönetici istediği türü düzenler (catalog_put) ya da arşivler (catalog_archive); onay beklenmez.
-- Kademe: attributes.tier = 'seed' (tohum) | 'shared' (ortak liste) | 'emerging' (yeni, kullanımda).
-- Kimin hangi türü kullandığı core.type_usage'dadır; uygulama okuyamaz (yalnız sayaç işler).
--
-- 006'nın öneri akışı (catalog_propose, onay bekleyen gizli kayıtlar) kaldırılır: artık beklemek yok.
--
-- Çalıştırma (süper kullanıcıyla, depo klasöründen, 006'dan sonra; tekrar çalıştırılabilir):
--   cd /home/cesitliilanlar.com/n3
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/009_types.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Etkin kaydın asgari biçimi (006'daki sürümün yerini alır; eski türler de tanınır).
CREATE OR REPLACE FUNCTION core.catalog_check(p_kind text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f text;
  v_svc jsonb;
BEGIN
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 16384 THEN
    RAISE EXCEPTION 'katalog: nitelikler nesne olmali (en cok 16 KB)' USING ERRCODE = '22023';
  END IF;
  IF length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 80 THEN
    RAISE EXCEPTION 'katalog: label zorunlu (en cok 80 karakter)' USING ERRCODE = '22023';
  END IF;
  IF p_kind = 'type' THEN
    FOREACH f IN ARRAY ARRAY['parents', 'words', 'business_words', 'capabilities', 'offerings'] LOOP
      IF p_attrs ? f AND jsonb_typeof(p_attrs -> f) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'katalog: % bir liste olmali', f USING ERRCODE = '22023';
      END IF;
    END LOOP;
    IF p_attrs ? 'overture' AND (jsonb_typeof(p_attrs -> 'overture') IS DISTINCT FROM 'object'
        OR jsonb_typeof(coalesce(p_attrs #> '{overture,cats}', '[]')) IS DISTINCT FROM 'array') THEN
      RAISE EXCEPTION 'katalog: overture {cats: [...]} olmali' USING ERRCODE = '22023';
    END IF;
    IF coalesce(p_attrs ->> 'tier', 'shared') NOT IN ('seed', 'shared', 'emerging') THEN
      RAISE EXCEPTION 'katalog: tier seed | shared | emerging olmali' USING ERRCODE = '22023';
    END IF;
    v_svc := coalesce(p_attrs -> 'offerings', '[]');
  ELSIF p_kind = 'trade' THEN
    IF jsonb_typeof(p_attrs -> 'words') IS DISTINCT FROM 'array' OR jsonb_array_length(p_attrs -> 'words') = 0
       OR jsonb_typeof(p_attrs -> 'cats') IS DISTINCT FROM 'array' OR jsonb_array_length(p_attrs -> 'cats') = 0 THEN
      RAISE EXCEPTION 'katalog: is turu icin words ve cats zorunlu' USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'service_type' THEN
    v_svc := p_attrs -> 'services';
  ELSIF p_kind = 'journey' THEN
    FOREACH f IN ARRAY ARRAY['confirm_label','consequence','pick_title','pick_purpose','wa_text',
                             'provider_subtitle','price_label','when_label'] LOOP
      IF coalesce(btrim(p_attrs ->> f), '') = '' THEN
        RAISE EXCEPTION 'katalog: yol metninde % eksik', f USING ERRCODE = '22023';
      END IF;
    END LOOP;
  ELSIF p_kind <> 'place_category' THEN
    RAISE EXCEPTION 'katalog: bilinmeyen tur %', p_kind USING ERRCODE = '22023';
  END IF;
  IF v_svc IS NOT NULL AND (jsonb_typeof(v_svc) IS DISTINCT FROM 'array' OR jsonb_array_length(v_svc) > 30
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_svc) s
                   WHERE length(coalesce(s ->> 'name', '')) NOT BETWEEN 2 AND 40
                      OR jsonb_typeof(s -> 'minutes') IS DISTINCT FROM 'number'
                      OR (s ->> 'minutes')::numeric NOT BETWEEN 5 AND 480)) THEN
    RAISE EXCEPTION 'katalog: hazir hizmet listesi [{name, minutes}] gecersiz' USING ERRCODE = '22023';
  END IF;
END $$;

-- Yönetici: ekle ya da güncelle (etkin). Türde tier verilmezse 'shared' olur.
-- p_replace=false ise var olan kayda dokunmaz (tohum).
CREATE OR REPLACE FUNCTION core.catalog_put(p_kind text, p_key text, p_attrs jsonb, p_replace boolean DEFAULT true)
RETURNS uuid
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id uuid;
  v_attrs jsonb := p_attrs;
BEGIN
  IF p_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'katalog: anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  IF p_kind = 'type' AND NOT v_attrs ? 'tier' THEN
    v_attrs := v_attrs || '{"tier": "shared"}';
  END IF;
  PERFORM core.catalog_check(p_kind, v_attrs);
  SELECT id INTO v_id FROM core.nodes WHERE owner_id IS NULL AND kind = p_kind AND name = p_key FOR UPDATE;
  IF v_id IS NULL THEN
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (NULL, p_kind, p_key, 'public', 'active', 'catalog', v_attrs)
    RETURNING id INTO v_id;
  ELSIF p_replace THEN
    UPDATE core.nodes SET attributes = v_attrs, visibility = 'public', status = 'active' WHERE id = v_id;
  END IF;
  RETURN v_id;
END $$;

-- Yönetici: arşivle (hiçbir akışta kullanılmaz; model aynı anahtarı yeniden açamaz).
CREATE OR REPLACE FUNCTION core.catalog_archive(p_kind text, p_key text) RETURNS void
LANGUAGE sql SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.nodes SET status = 'archived'
   WHERE owner_id IS NULL AND kind = p_kind AND name = p_key;
$$;

-- Kim hangi türü kullandı (yalnız sayaç için; uygulama okuyamaz).
CREATE TABLE IF NOT EXISTS core.type_usage (
  type_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  created    boolean NOT NULL DEFAULT false,      -- bu kullanıcının işinde ilk kez kuruldu
  at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (type_id, owner_id)
);
CREATE INDEX IF NOT EXISTS type_usage_owner_idx ON core.type_usage (owner_id, at) WHERE created;
ALTER TABLE core.type_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.type_usage FORCE ROW LEVEL SECURITY;

-- Uygulama: bu kullanıcı bu türü kullandı. 5 farklı kullanıcıya ulaşan yeni tür ortak listeye geçer.
CREATE OR REPLACE FUNCTION core.type_use(p_key text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_row core.nodes;
  v_n   integer;
BEGIN
  SELECT * INTO v_row FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_key AND status = 'active';
  IF v_me IS NULL OR NOT FOUND THEN
    RETURN;
  END IF;
  INSERT INTO core.type_usage (type_id, owner_id) VALUES (v_row.id, v_me) ON CONFLICT DO NOTHING;
  IF FOUND AND v_row.attributes ->> 'tier' = 'emerging' THEN
    SELECT count(*) INTO v_n FROM core.type_usage WHERE type_id = v_row.id;
    IF v_n >= 5 THEN
      UPDATE core.nodes SET attributes = attributes || '{"tier": "shared"}' WHERE id = v_row.id;
    END IF;
  END IF;
END $$;

-- Uygulama: modelin önerdiği yeni türü açar (model önerir, çekirdek karar verir).
--   - Anahtar zaten etkinse yenisi açılmaz, o kullanılır; arşivlenmişse NULL döner.
--   - Üst kategori yalnız var olan etkin bir tür; Overture kategorisi yalnız katalogda zaten geçenler.
--   - Kullanıcı başına günde en çok 20 yeni tür.
-- Dönüş: kullanılacak tür anahtarı ya da NULL.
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
  IF NOT coalesce(v_keys, '{}') <@ ARRAY['label','words','parents','overture','offerings','capabilities','origin'] THEN
    RAISE EXCEPTION 'turde bilinmeyen alan' USING ERRCODE = '22023';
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

-- Yönetici için: türler, kademe ve kullanıcı sayısıyla (yeni ve çok kullanılan önce).
CREATE OR REPLACE VIEW core.catalog_types AS
SELECT n.name AS key, n.attributes ->> 'label' AS label, n.attributes ->> 'tier' AS tier, n.status,
       (SELECT count(*) FROM core.type_usage u WHERE u.type_id = n.id) AS users,
       n.attributes -> 'parents' AS parents, n.attributes #> '{overture,cats}' AS overture,
       n.attributes -> 'offerings' AS offerings, n.source, n.created_at
  FROM core.nodes n
 WHERE n.owner_id IS NULL AND n.kind = 'type'
 ORDER BY (n.attributes ->> 'tier') = 'emerging' DESC, users DESC, n.created_at DESC;

-- 006'nın öneri akışı kalkar.
DROP VIEW IF EXISTS core.catalog_proposals;
DROP FUNCTION IF EXISTS core.catalog_propose(text, text, text, text, jsonb);
DROP FUNCTION IF EXISTS core.catalog_approve(text, text, jsonb, text);
DROP FUNCTION IF EXISTS core.catalog_reject(text, text);

REVOKE ALL ON FUNCTION core.catalog_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_put(text, text, jsonb, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_archive(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_use(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_create(text, jsonb) FROM PUBLIC;
REVOKE ALL ON core.catalog_types FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_use(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.type_create(text, jsonb) TO n3_app;

-- Tohum (db/seed/catalog.json): yalnız eksik kayıtları ekler; yöneticinin düzenlemelerini ezmez.
SELECT count(core.catalog_put(k.kind, item ->> 'key', item - 'key', false)) AS katalog_kaydi
  FROM jsonb_each(:'catalog'::jsonb) AS k(kind, items),
       jsonb_array_elements(k.items) AS item;

-- 006'da yöneticinin sonradan eklediği (tohumda olmayan) iş/işletme türleri yeni yapıya taşınır.
SELECT count(core.catalog_put('type', t.name, jsonb_strip_nulls(jsonb_build_object(
         'label', t.attributes ->> 'label', 'words', t.attributes -> 'words', 'routes', t.attributes -> 'routes',
         'overture', jsonb_strip_nulls(jsonb_build_object('cats', t.attributes -> 'cats', 'near', t.attributes -> 'near',
                     'name_words', t.attributes -> 'name_words', 'avoid', t.attributes -> 'avoid')),
         'tier', 'shared')), false)) AS tasinan_is_turu
  FROM core.nodes t
 WHERE t.owner_id IS NULL AND t.kind = 'trade' AND t.status = 'active'
   AND NOT EXISTS (SELECT 1 FROM core.nodes x WHERE x.owner_id IS NULL AND x.kind = 'type' AND x.name = t.name);
SELECT count(core.catalog_put('type', s.name, jsonb_strip_nulls(jsonb_build_object(
         'label', s.attributes ->> 'label', 'business_words', s.attributes -> 'words',
         'offerings', s.attributes -> 'services', 'capabilities', '["booking"]'::jsonb,
         'parents', CASE WHEN s.attributes ->> 'trade' IS NOT NULL
                         AND EXISTS (SELECT 1 FROM core.nodes p WHERE p.owner_id IS NULL AND p.kind = 'type'
                                        AND p.name = s.attributes ->> 'trade')
                         THEN jsonb_build_array(s.attributes ->> 'trade') END,
         'tier', 'shared')), false)) AS tasinan_isletme_turu
  FROM core.nodes s
 WHERE s.owner_id IS NULL AND s.kind = 'service_type' AND s.status = 'active' AND s.name <> 'diger'
   AND NOT EXISTS (SELECT 1 FROM core.nodes x WHERE x.owner_id IS NULL AND x.kind = 'type' AND x.name = s.name);
UPDATE core.nodes SET status = 'archived'
 WHERE owner_id IS NULL AND kind IN ('trade', 'service_type') AND status <> 'archived';

COMMIT;
