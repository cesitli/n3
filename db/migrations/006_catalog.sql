-- =============================================================================
-- N3 006: Platform kataloğu (iş türleri, işletme türleri ve hazır hizmet listeleri, yol metinleri)
--
-- Bu listeler artık kodda değil, core.nodes içinde sahipsiz (owner_id NULL) platform düğümleridir:
--   kind='trade'          iş türü <-> Overture kategorileri, talep metninde aranan kökler
--   kind='service_type'   randevu sayfası işletme türü + hazır hizmet listesi (ad, süre)
--   kind='journey'        yol metinleri (onay sorusu, esnafa giden mesaj, ...); yolların kendisi koddadır
--   kind='place_category' Overture kategorisinin Türkçe adı
-- name = anahtar ('boya', 'kuafor', 'get_service', ...), içerik attributes'tadır.
--
-- Durum:
--   active   + public : uygulama okur ve kullanır (RLS: herkese açık düğüm)
--   proposed + private: model ya da kullanıcı önerdi; uygulama GÖRMEZ, yönetici onaylar ya da reddeder
--   archived          : kullanım dışı
-- Uygulama (n3_app) katalogda yalnız öneri açabilir (core.catalog_propose). Etkinleştirme, düzenleme ve
-- reddetme yalnız yöneticidir (süper kullanıcı / n3_admin): core.catalog_put, catalog_approve, catalog_reject.
-- Uygulama değişiklikleri en geç 5 dakikada kendiliğinden alır (yeniden başlatmak da yeter).
--
-- Çalıştırma (süper kullanıcıyla, depo klasöründen, 001-005'ten sonra; tekrar çalıştırılabilir):
--   cd /home/cesitliilanlar.com/n3
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/006_catalog.sql
-- Tohum (db/seed/catalog.json) yalnız EKSİK kayıtları ekler; yöneticinin düzenlemelerini ezmez.
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Etkin kaydın asgari biçimi. Uygulama bozuk satırı ayrıca atlar; bu kontrol yöneticiyi erken uyarır.
CREATE OR REPLACE FUNCTION core.catalog_check(p_kind text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f text;
BEGIN
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 16384 THEN
    RAISE EXCEPTION 'katalog: nitelikler nesne olmali (en cok 16 KB)' USING ERRCODE = '22023';
  END IF;
  IF coalesce(btrim(p_attrs ->> 'label'), '') = '' THEN
    RAISE EXCEPTION 'katalog: label zorunlu' USING ERRCODE = '22023';
  END IF;
  IF p_kind = 'trade' THEN
    IF jsonb_typeof(p_attrs -> 'words') IS DISTINCT FROM 'array' OR jsonb_array_length(p_attrs -> 'words') = 0
       OR jsonb_typeof(p_attrs -> 'cats') IS DISTINCT FROM 'array' OR jsonb_array_length(p_attrs -> 'cats') = 0 THEN
      RAISE EXCEPTION 'katalog: is turu icin words ve cats (Overture kategorileri) zorunlu' USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'service_type' THEN
    IF jsonb_typeof(p_attrs -> 'services') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_attrs -> 'services') > 30
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'services') s
                   WHERE length(coalesce(s ->> 'name', '')) NOT BETWEEN 2 AND 40
                      OR jsonb_typeof(s -> 'minutes') IS DISTINCT FROM 'number'
                      OR (s ->> 'minutes')::numeric NOT BETWEEN 5 AND 480) THEN
      RAISE EXCEPTION 'katalog: services [{name, minutes}] listesi gecersiz' USING ERRCODE = '22023';
    END IF;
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
END $$;

-- Yönetici: ekle ya da güncelle ve etkinleştir. p_replace=false ise var olan kayda dokunmaz (tohum).
CREATE OR REPLACE FUNCTION core.catalog_put(p_kind text, p_key text, p_attrs jsonb, p_replace boolean DEFAULT true)
RETURNS uuid
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id uuid;
BEGIN
  IF p_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'katalog: anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  PERFORM core.catalog_check(p_kind, p_attrs);
  SELECT id INTO v_id FROM core.nodes WHERE owner_id IS NULL AND kind = p_kind AND name = p_key FOR UPDATE;
  IF v_id IS NULL THEN
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (NULL, p_kind, p_key, 'public', 'active', 'catalog', p_attrs)
    RETURNING id INTO v_id;
  ELSIF p_replace THEN
    UPDATE core.nodes
       SET attributes = p_attrs || CASE WHEN attributes ? 'proposal'
                                        THEN jsonb_build_object('proposal', attributes -> 'proposal') ELSE '{}' END,
           visibility = 'public', status = 'active'
     WHERE id = v_id;
  END IF;
  RETURN v_id;
END $$;

-- Yönetici: öneriyi onayla. p_attrs öneriyi tamamlar (or. iş türü için words/cats);
-- p_new_key verilirse anahtar değişir. Önerinin örnekleri attributes.proposal içinde kalır.
CREATE OR REPLACE FUNCTION core.catalog_approve(p_kind text, p_key text, p_attrs jsonb DEFAULT '{}',
                                                p_new_key text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_row  core.nodes;
  v_attr jsonb;
  v_key  text := coalesce(p_new_key, p_key);
BEGIN
  SELECT * INTO v_row FROM core.nodes
   WHERE owner_id IS NULL AND kind = p_kind AND name = p_key AND status = 'proposed' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'katalog: bekleyen oneri yok: %/%', p_kind, p_key USING ERRCODE = 'P0002';
  END IF;
  v_attr := (v_row.attributes - 'proposal') || p_attrs || jsonb_build_object('proposal', v_row.attributes -> 'proposal');
  PERFORM core.catalog_check(p_kind, v_attr);
  IF v_key <> p_key THEN
    IF v_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
      RAISE EXCEPTION 'katalog: anahtar a-z0-9_ olmali: %', v_key USING ERRCODE = '22023';
    END IF;
    IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = p_kind AND name = v_key) THEN
      RAISE EXCEPTION 'katalog: % zaten var; once onu duzenleyin ya da bu oneriyi reddedin', v_key
        USING ERRCODE = '23505';
    END IF;
  END IF;
  UPDATE core.nodes SET name = v_key, attributes = v_attr, visibility = 'public', status = 'active'
   WHERE id = v_row.id;
  RETURN v_row.id;
END $$;

CREATE OR REPLACE FUNCTION core.catalog_reject(p_kind text, p_key text) RETURNS void
LANGUAGE sql SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.nodes SET status = 'archived', visibility = 'private'
   WHERE owner_id IS NULL AND kind = p_kind AND name = p_key AND status = 'proposed';
$$;

-- Uygulama: katalogda olmayan bir türü ÖNERİ olarak kaydeder. Gizli kalır, hiçbir akışta kullanılmaz.
-- Aynı anahtar tekrar önerilirse sayaç artar (aynı kaynak iki kez sayılmaz); son 10 örnek tutulur.
-- Etkin ya da reddedilmiş bir kayıt varsa hiçbir şey yapmaz.
CREATE OR REPLACE FUNCTION core.catalog_propose(p_kind text, p_key text, p_label text, p_ref text, p_example jsonb)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_row  core.nodes;
  v_prop jsonb;
  v_ex   jsonb := jsonb_build_object('at', now(), 'example', p_example);
BEGIN
  IF p_kind NOT IN ('trade', 'service_type') OR p_key !~ '^[a-z][a-z0-9_]{1,39}$'
     OR length(coalesce(p_label, '')) NOT BETWEEN 2 AND 80 OR length(coalesce(p_ref, '')) > 80
     OR jsonb_typeof(p_example) IS DISTINCT FROM 'object' OR pg_column_size(p_example) > 2048
     OR core.has_hidden_chars(p_label) OR core.has_hidden_chars(p_example::text) THEN
    RAISE EXCEPTION 'katalog onerisi gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = p_kind AND name = p_key FOR UPDATE;
  IF NOT FOUND THEN
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (NULL, p_kind, p_key, 'private', 'proposed', 'proposal', jsonb_build_object(
      'label', p_label,
      'proposal', jsonb_build_object('count', 1, 'refs', jsonb_build_array(p_ref), 'examples', jsonb_build_array(v_ex))))
    ON CONFLICT DO NOTHING;
    RETURN;
  END IF;
  IF v_row.status <> 'proposed' THEN
    RETURN;
  END IF;
  v_prop := coalesce(v_row.attributes -> 'proposal', '{}');
  IF coalesce(v_prop -> 'refs', '[]') ? p_ref THEN
    RETURN;
  END IF;
  v_prop := v_prop || jsonb_build_object(
    'count', coalesce((v_prop ->> 'count')::int, 0) + 1,
    'refs', (SELECT coalesce(jsonb_agg(x), '[]') FROM (
               SELECT x FROM jsonb_array_elements(coalesce(v_prop -> 'refs', '[]') || to_jsonb(p_ref))
                        WITH ORDINALITY AS t(x, i) ORDER BY i DESC LIMIT 200) s),
    'examples', (SELECT coalesce(jsonb_agg(x), '[]') FROM (
               SELECT x FROM jsonb_array_elements(coalesce(v_prop -> 'examples', '[]') || jsonb_build_array(v_ex))
                        WITH ORDINALITY AS t(x, i) ORDER BY i DESC LIMIT 10) s));
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('proposal', v_prop) WHERE id = v_row.id;
END $$;

-- Yönetici için: bekleyen öneriler, en çok istenen önce.
CREATE OR REPLACE VIEW core.catalog_proposals AS
SELECT kind, name AS key, attributes ->> 'label' AS label,
       (attributes #>> '{proposal,count}')::int AS count,
       attributes #> '{proposal,examples}' AS examples, created_at, updated_at
  FROM core.nodes
 WHERE owner_id IS NULL AND status = 'proposed'
   AND kind IN ('trade', 'service_type', 'journey', 'place_category')
 ORDER BY count DESC NULLS LAST, updated_at DESC;

REVOKE ALL ON FUNCTION core.catalog_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_put(text, text, jsonb, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_approve(text, text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_reject(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.catalog_propose(text, text, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON core.catalog_proposals FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.catalog_propose(text, text, text, text, jsonb) TO n3_app;

-- Tohum: kodda duran listeler (db/seed/catalog.json). Yalnız eksik kayıtları ekler.
SELECT count(core.catalog_put(k.kind, item ->> 'key', item - 'key', false)) AS katalog_kaydi
  FROM jsonb_each(:'catalog'::jsonb) AS k(kind, items),
       jsonb_array_elements(k.items) AS item
 WHERE k.kind IN ('trade', 'service_type', 'journey', 'place_category');  -- 009 'type' kaydını kendisi yükler

COMMIT;
