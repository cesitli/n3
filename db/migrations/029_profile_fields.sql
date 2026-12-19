-- =============================================================================
-- 029 — Hesap bilgileri: alan sözlüğü ve gereksinim setleri (aşamalı toplama).
--
-- Hangi bilginin ne zaman isteneceği kodda değil veridedir (Anayasa 1.2): db/seed/profile_fields.json
-- core.nodes içinde sahipsiz (owner_id NULL) platform düğümleri olarak yüklenir.
--   kind='profile_field'  alan       attributes = {label, type, store, max, pattern, ...}
--   kind='requirement'    gereksinim attributes = {label, stage, applies_to, fields: [{key, required, hint}], grants}
-- applies_to bir seti neye bağlar: {"stage": "signup"} herkes, {"role": "*"} her rol, {"role": "<anahtar>"},
-- {"occupation": "<027 anahtarı>"}, {"sector": "..."}, {"action": "order"}. "Usta" gibi özel bir adım yoktur:
-- meslek kolu, kurum, kooperatif ya da AI vekil kendi setini aynı biçimde alır.
-- store: profile (hesapta), auth (giriş tabloları), role (rol kaydında), system (kendiliğinden),
--        external (ödeme kuruluşunda), vault (şifreli kasa; ödeme sistemiyle açılır, o zamana dek toplanmaz).
--
-- Kullanıcının değerleri kendi kişi düğümündedir: name sütunu (ad soyad), attributes.profile (e-posta, il/ilçe,
-- adresler, fatura). Uygulama kendi düğümünü RLS altında yazar; ek tablo yoktur.
--
-- Çalıştırma (depo klasöründen; tekrar çalıştırılabilir, değişen tanımları günceller):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/029_profile_fields.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set profile_fields `cat db/seed/profile_fields.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;
SELECT set_config('n3.profile_fields', :'profile_fields', true) IS NOT NULL AS yuklendi;

DO $$
DECLARE
  v_doc  jsonb := current_setting('n3.profile_fields')::jsonb;
  v_rows jsonb;
BEGIN
  SELECT jsonb_agg(jsonb_build_object('kind', 'profile_field', 'key', f.key, 'attrs', f.value))
    INTO v_rows FROM jsonb_each(v_doc -> 'fields') f;
  v_rows := v_rows || (SELECT jsonb_agg(jsonb_build_object('kind', 'requirement', 'key', r.key, 'attrs', r.value))
                         FROM jsonb_each(v_doc -> 'requirements') r);

  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r WHERE r ->> 'key' !~ '^[a-z][a-z0-9_]{1,39}$') THEN
    RAISE EXCEPTION 'profil alanlari: anahtar a-z0-9_ olmali' USING ERRCODE = '22023';
  END IF;
  -- Gereksinimdeki her alan sözlükte olmalı
  IF EXISTS (SELECT 1 FROM jsonb_each(v_doc -> 'requirements') r, jsonb_array_elements(r.value -> 'fields') f
              WHERE NOT (v_doc -> 'fields') ? (f ->> 'key')) THEN
    RAISE EXCEPTION 'gereksinimde sozlukte olmayan alan var' USING ERRCODE = '22023';
  END IF;

  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  SELECT NULL, r ->> 'kind', r ->> 'key', 'public', 'active', 'seed', r -> 'attrs'
    FROM jsonb_array_elements(v_rows) r
  ON CONFLICT (kind, name) WHERE owner_id IS NULL
  DO UPDATE SET attributes = EXCLUDED.attributes, updated_at = now();
END $$;

RESET ROLE;
COMMIT;
