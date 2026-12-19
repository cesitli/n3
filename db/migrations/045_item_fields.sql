-- =============================================================================
-- 045 — Kalem alanları: sayfadaki her ürün/hizmet kendi türünün alanlarıyla.
--
-- Bugüne kadar işletme sayfasındaki her kalem aynı kalıptaydı: ad, fiyat, birim, stok, kiralık adet, seçenek.
-- Konut, gömlek, otomobil, telefon, ders ve konaklama ayrı şeylerdir; her birinin sorulacak alanları başkadır.
-- Alanlar kodda değil türün kaydındadır (Anayasa 1.2): sahipsiz `type` düğümünün attributes'unda
--
--   fields      [{id, label, type, unit?, options?}]  en çok 12
--               id     ^[a-z][a-z0-9_]{0,29}$ (kart bileşeni id'leriyle aynı biçim; 010 seçenekleri bu id ile büyür)
--               label  1-30 karakter
--               type   text | number | choice (tek seçim) | multi (çok seçim)
--               unit   isteğe bağlı, 1-10 karakter (m², km, kişi)
--               options choice/multi için 1-24 öneri (her biri 1-30); işletme listede olmayanı da yazar
--   item_words  sayfadaki kalem adından türü bulan kökler ("gomlek", "daire"); talep yönlendirmesindeki
--               `words`ten ayrıdır, böylece yeni kalem türü talep eşleşmesini değiştirmez
--
-- Alanlar üst türden miras gelir (uygulama: catalog.fields_for); çocuk aynı id ile üstünü ezer.
-- Kalemin cevapları (specs) kalemin kendisinde etiketiyle durur; katalog değişse de sayfa bozulmaz.
-- Model bilinmeyen kalem türünü alanlarıyla önerebilir (core.type_create artık fields ve item_words alır);
-- çekirdek aynı kuralla denetler.
--
-- Tohum: db/seed/catalog.json'daki yeni türler (konut, arsa, otomobil, cep telefonu, giyim, gömlek, kol saati,
-- konaklama ve üst kategorileri) eklenir; var olan tohum türüne (özel ders) alanları yalnız alanı yoksa eklenir.
-- Yöneticinin düzenlemeleri ezilmez.
--
-- Çalıştırma (depo kökünden, 044'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/045_item_fields.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Kalem alanlarının biçimi (tohum, yönetici ve modelin önerisi aynı kurala bakar).
CREATE OR REPLACE FUNCTION core.type_fields_check(p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f     jsonb;
  v_ids text[] := '{}';
  v_t   text;
BEGIN
  IF p_attrs ? 'item_words' AND (jsonb_typeof(p_attrs -> 'item_words') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_attrs -> 'item_words') > 20
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'item_words') w
                   WHERE jsonb_typeof(w) IS DISTINCT FROM 'string' OR length(w #>> '{}') NOT BETWEEN 2 AND 40)) THEN
    RAISE EXCEPTION 'katalog: item_words en cok 20 kok (2-40 karakter) olmali' USING ERRCODE = '22023';
  END IF;
  IF NOT p_attrs ? 'fields' THEN
    RETURN;
  END IF;
  IF jsonb_typeof(p_attrs -> 'fields') IS DISTINCT FROM 'array' OR jsonb_array_length(p_attrs -> 'fields') > 12 THEN
    RAISE EXCEPTION 'katalog: fields en cok 12 alanlik liste olmali' USING ERRCODE = '22023';
  END IF;
  FOR f IN SELECT * FROM jsonb_array_elements(p_attrs -> 'fields') LOOP
    v_t := coalesce(f ->> 'type', 'text');
    IF jsonb_typeof(f) IS DISTINCT FROM 'object'
       OR NOT (SELECT coalesce(array_agg(k), '{}') FROM jsonb_object_keys(f) k) <@ ARRAY['id','label','type','unit','options']
       OR coalesce(f ->> 'id', '') !~ '^[a-z][a-z0-9_]{0,29}$' OR (f ->> 'id') = ANY(v_ids)
       OR length(btrim(coalesce(f ->> 'label', ''))) NOT BETWEEN 1 AND 30
       OR v_t NOT IN ('text', 'number', 'choice', 'multi')
       OR (f ? 'unit' AND length(btrim(coalesce(f ->> 'unit', ''))) NOT BETWEEN 1 AND 10) THEN
      RAISE EXCEPTION 'katalog: gecersiz kalem alani %', left(f::text, 80) USING ERRCODE = '22023';
    END IF;
    IF f ? 'options' AND (jsonb_typeof(f -> 'options') IS DISTINCT FROM 'array'
         OR jsonb_array_length(f -> 'options') > 24
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(f -> 'options') o
                     WHERE jsonb_typeof(o) IS DISTINCT FROM 'string' OR length(btrim(o #>> '{}')) NOT BETWEEN 1 AND 30)) THEN
      RAISE EXCEPTION 'katalog: % alaninin secenekleri gecersiz', f ->> 'id' USING ERRCODE = '22023';
    END IF;
    IF v_t IN ('choice', 'multi') AND jsonb_array_length(coalesce(f -> 'options', '[]')) = 0 THEN
      RAISE EXCEPTION 'katalog: % secimli alan, en az bir secenek ister', f ->> 'id' USING ERRCODE = '22023';
    END IF;
    IF (f ->> 'label') ~* '(https?://|www\.|<|>)' OR (f -> 'options')::text ~* '(https?://|www\.|<|>)' THEN
      RAISE EXCEPTION 'katalog: alanda baglanti ya da HTML olamaz' USING ERRCODE = '22023';
    END IF;
    v_ids := v_ids || (f ->> 'id');
  END LOOP;
END $$;

-- 009'daki katalog kuralı + kalem alanları.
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
    PERFORM core.type_fields_check(p_attrs);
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

-- 036'daki tür açma + fields ve item_words (model önerir, yukarıdaki kural denetler).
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
  IF NOT coalesce(v_keys, '{}') <@ ARRAY['label','words','parents','overture','offerings','capabilities','origin','routes',
                                         'fields','item_words'] THEN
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

REVOKE ALL ON FUNCTION core.type_fields_check(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_create(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_create(text, jsonb) TO n3_app;

-- Tohum: eksik türler (yeni kalem türleri ve üst kategorileri) sırayla eklenir; var olana dokunulmaz.
SELECT count(core.catalog_put('type', item ->> 'key', item - 'key', false)) AS yeni_tur
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') WITH ORDINALITY AS x(item, n)
 WHERE NOT EXISTS (SELECT 1 FROM core.nodes t WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = item ->> 'key');

-- Var olan tohum türüne alanları: yalnız türde henüz alan yoksa (yönetici düzenlediyse ezilmez).
WITH s AS (
  SELECT item ->> 'key' AS k, jsonb_strip_nulls(jsonb_build_object('fields', item -> 'fields',
                                                                   'item_words', item -> 'item_words')) AS add
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
   WHERE item ? 'fields'
)
UPDATE core.nodes t SET attributes = t.attributes || s.add
  FROM s
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = s.k
   AND NOT t.attributes ? 'fields';

COMMIT;
