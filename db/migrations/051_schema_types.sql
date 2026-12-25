-- =============================================================================
-- 051 — Koddaki sektör listeleri sözlüğe: arama motoru tipi türün kaydında.
--
-- İşletme sayfasının yapılandırılmış verisindeki schema.org tipi ("HairSalon", "Plumber") bugüne kadar
-- app/seo.py içinde tür anahtarından tipe bir tabloydu. Yeni bir sektör eklemek kod değişikliği istiyordu
-- (Anayasa 1.2). Artık tip, sahipsiz `type` düğümünün attributes'undadır:
--
--   schema_org  isteğe bağlı, ^[A-Z][A-Za-z]{2,40}$ (schema.org tip adı)
--
-- Türün kendisinde yoksa üst türlerinden gelir (berber -> kuaför -> kişisel bakım), hiçbirinde yoksa
-- LocalBusiness (app/seo.py schema_type). Yönetici bir türe tip verebilir; core.catalog_check biçimi denetler.
--
-- Tohum: db/seed/catalog.json'daki schema_org değerleri, var olan tohum türlerine yalnız türde henüz yoksa
-- eklenir (yöneticinin verdiği tip ezilmez).
--
-- Aynı adımda koddaki öteki sektör listeleri de veri dosyalarına taşındı (veritabanı değişikliği yok):
--   db/seed/local_cards.json  hassas konu sözcükleri ve modelsiz yerel kartlar (app/agent/local_cards.py, split.py)
--   db/seed/chat_hints.json   model yokken iş yolu tahmini ve ana ekran örnek cümleleri
--
-- Çalıştırma (depo kökünden, 050'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/051_schema_types.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 045'teki katalog kuralı + schema_org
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
    -- 051: arama motoru tipi (schema.org yerel işletme alt tipi), isteğe bağlı
    IF p_attrs ? 'schema_org' AND (jsonb_typeof(p_attrs -> 'schema_org') IS DISTINCT FROM 'string'
                                   OR (p_attrs ->> 'schema_org') !~ '^[A-Z][A-Za-z]{2,40}$') THEN
      RAISE EXCEPTION 'katalog: schema_org bir schema.org tip adi olmali (or. HairSalon)' USING ERRCODE = '22023';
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

REVOKE ALL ON FUNCTION core.catalog_check(text, jsonb) FROM PUBLIC;

-- Var olan tohum türüne arama motoru tipi: yalnız türde henüz yoksa.
WITH s AS (
  SELECT item ->> 'key' AS k, item ->> 'schema_org' AS v
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
   WHERE item ? 'schema_org'
)
UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{schema_org}', to_jsonb(s.v))
  FROM s
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = s.k
   AND NOT t.attributes ? 'schema_org';

COMMIT;
