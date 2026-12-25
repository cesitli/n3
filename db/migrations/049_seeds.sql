-- =============================================================================
-- 049 — Veri tohumları: dış kaynaklardan sözlük doldurmanın tek yolu (yol haritası 6. adım).
--
-- Her kaynak bir "tohum paketi"dir: db/seed/sources/<kaynak>.json. Paket kodda değil veridedir; yeni bir kaynak
-- (marka listesi, araç marka/model, kooperatif türleri...) yalnız yeni bir paket dosyasıdır, bu migration
-- yeniden çalıştırılır. Hiçbir sektör, marka ya da tür koda yazılmaz (Anayasa 1.2, çekirdek denklem).
--
-- Paket: {"source": {...}, "records": [{"kind", "key", ...nitelikler}]}
--   source   Anayasa 14.1 dış veri kaydı: key, label, publisher, version, license, use (ne için), retention
--            (ne kadar), official (resmî liste mi), isteğe bağlı url, terms_url, attribution, stored.
--            Kaynak, sahipsiz bir `data_source` düğümü olur (004'teki Overture kaydı gibi).
--   records  Yalnız izinli sözlük türleri yazılır (aşağıda core.seed_kinds):
--     actor_type  Aktör alt türü (039). Üst tür zorunlu ve var olmalı: tohum yeni bir ana aktör türü
--                 açamaz (Kişi | İşletme | Yarı kurum | Kurum | AI sabittir). Üst türün onay şartı alt türe
--                 geçer (belediye altına eklenen tür de onayla açılır).
--     option      Türün seçenek değeri (010): tür · alan · değer, bağlıysa üst değer (otomobil · model ·
--                 "Egea" ← marka "Fiat"). Kartta ve sayfa kalem formunda kullanımla biriken değerlerin
--                 yanında görünür; kullanım sayısı yine yalnız gerçek seçimlerden gelir. Fiyat taşımaz (17.1).
--     qualification  Resmî yeterlilik ya da belge (MYK ulusal yeterlilikleri gibi): scheme (sınıflama), code,
--                 label, isteğe bağlı level (1..8), sector (sınıflamanın kendi sektör adı), mandatory (belge
--                 zorunluluğunun dayanağı), hazardous. Anahtar kuraldan gelir: scheme_kod (12UY0046-4 ->
--                 myk_12uy0046_4). Kişi rolünde "bu belgem var" beyanı buna bağlanır (050).
--     product_class  Ürün sınıflama ağacının bir düğümü (GS1 GPC gibi): scheme, code, level (1 en üst), label
--                 (Türkçe ad), isteğe bağlı label_en (kaynağın özgün adı), parent (üst düğümün anahtarı; en üst
--                 düzeyde yok). Üst düğüm aynı pakette ya da sözlükte olmalı. Model yeni tür kurarken ürünü
--                 bu ağaçta bir sınıfa bağlar (050); sınıf kapı değil, adres verir.
--     public_body Devlet teşkilatındaki bir birim (DETSİS): scheme, code (DETSİS no), label (resmî ad), isteğe
--                 bağlı label_en, level (1 en üst), parent (üst birimin anahtarı), status (statü adı), hierarchy
--                 (kurum hiyerarşisi metni). Kurum doğrulamasında güven yöneticisine "DETSİS'te kayıtlı adı" olarak
--                 gösterilir (050); kendiliğinden onay vermez.
--     classification  Resmî bir istatistik sınıflamasının düğümü (TÜİK Sınıflama Sunucusu: NACE faaliyet, ISCO
--                 meslek, ISCED eğitim, ICD sağlık, GTİP dış ticaret, COICOP amaç, İBBS bölge, kamu sektörü...):
--                 scheme, code, level (1..8, 1 en üst), label, isteğe bağlı label_en, description (kısaltılan
--                 adın tamamı), parent (aynı sınıflamada üst düğümün anahtarı; en üst düzeyde yok). Üst düğüm aynı
--                 pakette ya da sözlükte olmalı. Kayıtlar (tür, rol, işletme, kurum) resmî koda bağlanabilsin diye
--                 adres verir (050 classification_lookup / classification_search); kendiliğinden bir şey açmaz.
--
-- Durum: resmî liste (official=true) 'active' + 'public' yüklenir; değilse 'proposed' + 'private' (uygulama
-- görmez), katalog yöneticisi /yonetim › Veri tohumları'ndan kaynağın önerilenlerini açar ya da kaynağı kapatır
-- (denetim izine yazılır). Kapatılan kaynak yeniden yüklenmez ve kayıtları arşivde kalır.
--
-- Yenileme: paket yeniden üretilip migration yeniden çalıştırılınca değişen kayıt güncellenir, listeden düşen
-- arşivlenir (silinmez; dropped_in), geri gelen yeniden açılır. Yöneticinin elle kapattığı kayıt kapalı kalır.
-- Bir anahtar yalnız kendi kaynağının kaydını değiştirebilir (başka kaynağın ya da çekirdek tohumun kaydına
-- dokunmaz, hata verir). Bozuk paket hiçbir şey yazmaz.
--
-- Paketler: db/seed/sources/*.json (README › Veri tohumları; üreticiler app/seeds/*.py).
--
-- Çalıştırma (depo kökünden, 048'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/049_seeds.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set seeds `echo '['; awk 'FNR == 1 && NR != 1 { print "," } { print }' db/seed/sources/*.json; echo ']'`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Seçenek okuma (her kart ve kalem formu): türe göre.
CREATE INDEX IF NOT EXISTS nodes_option_type_idx ON core.nodes ((attributes ->> 'type'))
  WHERE owner_id IS NULL AND kind = 'option';

-- Tohumun yazabileceği sözlük türleri (yeni bir tür ancak burada denetim kuralıyla birlikte eklenir).
CREATE OR REPLACE FUNCTION core.seed_kinds() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT ARRAY['actor_type', 'option', 'qualification', 'product_class', 'public_body', 'classification']
$$;

-- Kaynak kaydı (Anayasa 14.1): kullanım şartı, saklama ve etiket olmadan kaynak yüklenmez.
CREATE OR REPLACE FUNCTION core.seed_source_check(p_src jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f text;
BEGIN
  IF jsonb_typeof(p_src) IS DISTINCT FROM 'object' OR coalesce(p_src ->> 'key', '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'tohum: source.key a-z0-9_ olmali' USING ERRCODE = '22023';
  END IF;
  FOREACH f IN ARRAY ARRAY['label', 'publisher', 'version', 'license', 'use', 'retention'] LOOP
    IF length(btrim(coalesce(p_src ->> f, ''))) NOT BETWEEN 1 AND 600 THEN
      RAISE EXCEPTION 'tohum: % icin source.% zorunlu (Anayasa 14.1)', p_src ->> 'key', f USING ERRCODE = '22023';
    END IF;
  END LOOP;
  IF jsonb_typeof(p_src -> 'official') IS DISTINCT FROM 'boolean' THEN
    RAISE EXCEPTION 'tohum: % icin source.official true/false olmali', p_src ->> 'key' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(ARRAY['url', 'terms_url']) u
              WHERE p_src ? u AND ((p_src ->> u) !~ '^https://[^\s]{4,}$' OR length(p_src ->> u) > 500)) THEN
    RAISE EXCEPTION 'tohum: % baglantilari https olmali', p_src ->> 'key' USING ERRCODE = '22023';
  END IF;
  IF core.has_hidden_chars(p_src::text) OR pg_column_size(p_src) > 8192 THEN
    RAISE EXCEPTION 'tohum: % kaynak bilgisi gecersiz', p_src ->> 'key' USING ERRCODE = '22023';
  END IF;
END $$;

-- Seçenek kaydının anahtarı: tür.alan.üst_değer.değer (üst yoksa boş). Anahtarı kaynak değil kural kurar.
CREATE OR REPLACE FUNCTION core.seed_option_key(p_attrs jsonb) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT concat_ws('.', p_attrs ->> 'type', p_attrs ->> 'field', coalesce(p_attrs ->> 'under_k', ''), p_attrs ->> 'k')
$$;

-- Kodlu sınıflama kaydının (yeterlilik, ürün sınıfı) anahtarı: scheme_kod, kod küçük harf ve harf/rakam dışı '_'
-- (12UY0046-4 -> myk_12uy0046_4, 10001674 -> gpc_10001674).
CREATE OR REPLACE FUNCTION core.seed_code_key(p_attrs jsonb) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT (p_attrs ->> 'scheme') || '_' || lower(regexp_replace(p_attrs ->> 'code', '[^A-Za-z0-9]+', '_', 'g'))
$$;

-- Tek kaydın biçimi (türe göre). Üst bağlar (aktör türünün üstü, seçeneğin üst değeri) seed_apply'da denetlenir.
CREATE OR REPLACE FUNCTION core.seed_record_check(p_kind text, p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT p_kind = ANY (core.seed_kinds()) THEN
    RAISE EXCEPTION 'tohum: % turunde kayit yazilamaz', p_kind USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 4096
     OR core.has_hidden_chars(p_attrs::text) OR coalesce(p_key, '') = '' OR length(p_key) > 200 THEN
    RAISE EXCEPTION 'tohum: % nitelikleri gecersiz', p_key USING ERRCODE = '22023';
  END IF;
  IF p_attrs ? 'refs' AND (jsonb_typeof(p_attrs -> 'refs') IS DISTINCT FROM 'object'
       OR EXISTS (SELECT 1 FROM jsonb_each(p_attrs -> 'refs') r
                   WHERE r.key !~ '^[a-z][a-z0-9_]{1,19}$' OR jsonb_typeof(r.value) IS DISTINCT FROM 'string'
                      OR length(r.value #>> '{}') NOT BETWEEN 1 AND 60)) THEN
    RAISE EXCEPTION 'tohum: % refs {ad: kimlik} olmali', p_key USING ERRCODE = '22023';
  END IF;

  IF p_kind = 'actor_type' THEN
    IF p_key !~ '^[a-z][a-z0-9_]{1,39}$'
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 60
       OR jsonb_typeof(p_attrs -> 'parents') IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_attrs -> 'parents') <> 1
       OR jsonb_typeof(p_attrs -> 'parents' -> 0) IS DISTINCT FROM 'string'
       OR EXISTS (SELECT 1 FROM jsonb_each(p_attrs) f
                   WHERE f.key IN ('org', 'approval') AND jsonb_typeof(f.value) <> 'boolean')
       OR (p_attrs ? 'order' AND jsonb_typeof(p_attrs -> 'order') IS DISTINCT FROM 'number')
       OR (p_attrs ? 'authority' AND length(btrim(p_attrs ->> 'authority')) NOT BETWEEN 1 AND 120) THEN
      RAISE EXCEPTION 'tohum: aktor turu % icin anahtar, label ve tek ust tur (parents) gerekir', p_key
        USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'qualification' THEN
    IF coalesce(p_attrs ->> 'scheme', '') !~ '^[a-z][a-z0-9]{1,9}$'
       OR coalesce(p_attrs ->> 'code', '') !~ '^[0-9A-Za-z][0-9A-Za-z./-]{0,29}$'
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 120
       OR (p_attrs ? 'level' AND (jsonb_typeof(p_attrs -> 'level') IS DISTINCT FROM 'number'
                                  OR (p_attrs ->> 'level')::numeric NOT IN (1, 2, 3, 4, 5, 6, 7, 8)))
       OR (p_attrs ? 'sector' AND length(btrim(coalesce(p_attrs ->> 'sector', ''))) NOT BETWEEN 1 AND 80)
       OR (p_attrs ? 'mandatory' AND length(btrim(coalesce(p_attrs ->> 'mandatory', ''))) NOT BETWEEN 1 AND 160)
       OR (p_attrs ? 'hazardous' AND jsonb_typeof(p_attrs -> 'hazardous') IS DISTINCT FROM 'boolean')
       OR (p_attrs ? 'url' AND ((p_attrs ->> 'url') !~ '^https://[^\s]{4,}$' OR length(p_attrs ->> 'url') > 500)) THEN
      RAISE EXCEPTION 'tohum: yeterlilik % icin scheme, code, label (seviye 1..8) gerekir', p_key USING ERRCODE = '22023';
    END IF;
    IF p_key IS DISTINCT FROM core.seed_code_key(p_attrs) OR p_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
      RAISE EXCEPTION 'tohum: yeterlilik anahtari % olmali', core.seed_code_key(p_attrs) USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'product_class' THEN
    IF coalesce(p_attrs ->> 'scheme', '') !~ '^[a-z][a-z0-9]{1,9}$'
       OR coalesce(p_attrs ->> 'code', '') !~ '^[0-9A-Za-z][0-9A-Za-z./-]{0,29}$'
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 120
       OR (p_attrs ? 'label_en' AND length(btrim(coalesce(p_attrs ->> 'label_en', ''))) NOT BETWEEN 1 AND 200)
       OR jsonb_typeof(p_attrs -> 'level') IS DISTINCT FROM 'number'
       OR (p_attrs ->> 'level')::numeric NOT IN (1, 2, 3, 4, 5, 6)
       OR ((p_attrs ->> 'level')::numeric = 1) <> (coalesce(p_attrs ->> 'parent', '') = '')
       OR (p_attrs ? 'parent' AND (p_attrs ->> 'parent') !~ ('^' || (p_attrs ->> 'scheme') || '_[a-z0-9_]{1,30}$')) THEN
      RAISE EXCEPTION 'tohum: urun sinifi % icin scheme, code, level, label (ust duzey disinda parent) gerekir', p_key
        USING ERRCODE = '22023';
    END IF;
    IF p_key IS DISTINCT FROM core.seed_code_key(p_attrs) OR p_key !~ '^[a-z][a-z0-9_]{1,39}$' THEN
      RAISE EXCEPTION 'tohum: urun sinifi anahtari % olmali', core.seed_code_key(p_attrs) USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'public_body' THEN
    IF coalesce(p_attrs ->> 'scheme', '') !~ '^[a-z][a-z0-9]{1,9}$'
       OR coalesce(p_attrs ->> 'code', '') !~ '^[0-9]{4,12}$'
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 200
       OR (p_attrs ? 'label_en' AND length(btrim(coalesce(p_attrs ->> 'label_en', ''))) NOT BETWEEN 1 AND 200)
       OR jsonb_typeof(p_attrs -> 'level') IS DISTINCT FROM 'number'
       OR (p_attrs ->> 'level')::numeric NOT IN (1, 2, 3, 4, 5, 6, 7, 8)
       OR (p_attrs ? 'parent' AND (p_attrs ->> 'parent') !~ ('^' || (p_attrs ->> 'scheme') || '_[0-9]{4,12}$'))
       OR (p_attrs ? 'status' AND length(btrim(coalesce(p_attrs ->> 'status', ''))) NOT BETWEEN 1 AND 80)
       OR (p_attrs ? 'hierarchy' AND length(btrim(coalesce(p_attrs ->> 'hierarchy', ''))) NOT BETWEEN 1 AND 600) THEN
      RAISE EXCEPTION 'tohum: kamu birimi % icin scheme, code (numara), level, label gerekir', p_key USING ERRCODE = '22023';
    END IF;
    IF p_key IS DISTINCT FROM core.seed_code_key(p_attrs) THEN
      RAISE EXCEPTION 'tohum: kamu birimi anahtari % olmali', core.seed_code_key(p_attrs) USING ERRCODE = '22023';
    END IF;
  ELSIF p_kind = 'classification' THEN
    IF coalesce(p_attrs ->> 'scheme', '') !~ '^[a-z][a-z0-9]{1,19}$'
       OR coalesce(p_attrs ->> 'code', '') !~ '^[0-9A-Za-z][0-9A-Za-z./_-]{0,29}$'
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 200
       OR (p_attrs ? 'label_en' AND length(btrim(coalesce(p_attrs ->> 'label_en', ''))) NOT BETWEEN 1 AND 200)
       OR (p_attrs ? 'description' AND length(btrim(coalesce(p_attrs ->> 'description', ''))) NOT BETWEEN 1 AND 1000)
       OR jsonb_typeof(p_attrs -> 'level') IS DISTINCT FROM 'number'
       OR (p_attrs ->> 'level')::numeric NOT IN (1, 2, 3, 4, 5, 6, 7, 8)
       OR ((p_attrs ->> 'level')::numeric = 1) <> (coalesce(p_attrs ->> 'parent', '') = '')
       OR (p_attrs ? 'parent' AND (p_attrs ->> 'parent') !~ ('^' || (p_attrs ->> 'scheme') || '_[a-z0-9_]{1,40}$')) THEN
      RAISE EXCEPTION 'tohum: siniflama dugumu % icin scheme, code, level, label (ust duzey disinda parent) gerekir', p_key
        USING ERRCODE = '22023';
    END IF;
    IF p_key IS DISTINCT FROM core.seed_code_key(p_attrs) OR p_key !~ '^[a-z][a-z0-9_]{1,59}$' THEN
      RAISE EXCEPTION 'tohum: siniflama anahtari % olmali', core.seed_code_key(p_attrs) USING ERRCODE = '22023';
    END IF;
  ELSE  -- option
    IF coalesce(p_attrs ->> 'type', '') !~ '^[a-z][a-z0-9_]{1,39}$'
       OR coalesce(p_attrs ->> 'field', '') !~ '^[a-z][a-z0-9_]{0,39}$'
       OR coalesce(p_attrs ->> 'k', '') !~ '^[a-z0-9]{1,40}$'
       OR coalesce(p_attrs ->> 'under_field', '') !~ '^([a-z][a-z0-9_]{0,39})?$'
       OR coalesce(p_attrs ->> 'under_k', '') !~ '^[a-z0-9]{0,40}$'
       OR (coalesce(p_attrs ->> 'under_field', '') = '') <> (coalesce(p_attrs ->> 'under_k', '') = '')
       OR (p_attrs ->> 'under_field') = (p_attrs ->> 'field')
       OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 60
       OR length(btrim(coalesce(p_attrs ->> 'field_label', ''))) NOT BETWEEN 1 AND 80
       OR (p_attrs ? 'rank' AND (jsonb_typeof(p_attrs -> 'rank') IS DISTINCT FROM 'number'
                                 OR (p_attrs ->> 'rank')::numeric NOT BETWEEN 1 AND 100000)) THEN
      RAISE EXCEPTION 'tohum: secenek % icin type, field, k, label, field_label (bagliysa under_field + under_k) gerekir',
        p_key USING ERRCODE = '22023';
    END IF;
    IF p_key IS DISTINCT FROM core.seed_option_key(p_attrs) THEN
      RAISE EXCEPTION 'tohum: secenek anahtari % olmali', core.seed_option_key(p_attrs) USING ERRCODE = '22023';
    END IF;
  END IF;
END $$;

-- Paketi yükle. Dönüş: kaynak, eklenen, güncellenen, arşivlenen (kapatılmış kaynakta hepsi 0 ve skipped).
CREATE OR REPLACE FUNCTION core.seed_apply(p_doc jsonb,
  OUT source text, OUT added integer, OUT updated integer, OUT archived integer, OUT skipped boolean)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_src  jsonb := p_doc -> 'source';
  v_key  text;
  v_ver  text;
  v_off  boolean;
  v_rows jsonb;
  v_ds   core.nodes;
BEGIN
  PERFORM core.seed_source_check(v_src);
  v_key := v_src ->> 'key';
  v_ver := v_src ->> 'version';
  v_off := (v_src ->> 'official')::boolean;
  source := v_key; added := 0; updated := 0; archived := 0; skipped := false;

  IF jsonb_typeof(p_doc -> 'records') IS DISTINCT FROM 'array' OR jsonb_array_length(p_doc -> 'records') = 0
     OR jsonb_array_length(p_doc -> 'records') > 50000 THEN
    RAISE EXCEPTION 'tohum: % icin records 1..50000 kayit olmali', v_key USING ERRCODE = '22023';
  END IF;
  SELECT jsonb_agg(jsonb_build_object('kind', r ->> 'kind', 'key', r ->> 'key',
                     'attrs', (r - 'kind' - 'key') || jsonb_build_object('source_version', v_ver)))
    INTO v_rows FROM jsonb_array_elements(p_doc -> 'records') r;

  PERFORM core.seed_record_check(r ->> 'kind', r ->> 'key', r -> 'attrs') FROM jsonb_array_elements(v_rows) r;
  IF (SELECT count(DISTINCT (r ->> 'kind', r ->> 'key')) FROM jsonb_array_elements(v_rows) r)
     <> jsonb_array_length(v_rows) THEN
    RAISE EXCEPTION 'tohum: % icinde ayni anahtar iki kez', v_key USING ERRCODE = '22023';
  END IF;

  -- Aktör alt türü: üst tür belgede ya da sözlükte (etkin) olmalı; tohum ana tür açamaz.
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' = 'actor_type'
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) s
                                 WHERE s ->> 'kind' = 'actor_type' AND s ->> 'key' = r #>> '{attrs,parents,0}')
                AND NOT EXISTS (SELECT 1 FROM core.nodes p
                                 WHERE p.owner_id IS NULL AND p.kind = 'actor_type' AND p.status = 'active'
                                   AND p.name = r #>> '{attrs,parents,0}')) THEN
    RAISE EXCEPTION 'tohum: % icinde ust aktor turu bulunamadi', v_key USING ERRCODE = '22023';
  END IF;
  -- Seçenek: tür sözlükte olmalı; bağlı değerin üst değeri aynı paketde ya da sözlükte bulunmalı.
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' = 'option'
                AND NOT EXISTS (SELECT 1 FROM core.nodes t WHERE t.owner_id IS NULL AND t.kind = 'type'
                                   AND t.status = 'active' AND t.name = r #>> '{attrs,type}')) THEN
    RAISE EXCEPTION 'tohum: % icinde katalogda olmayan tur var', v_key USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' = 'option' AND coalesce(r #>> '{attrs,under_field}', '') <> ''
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) s
                                 WHERE s ->> 'kind' = 'option'
                                   AND s ->> 'key' = concat_ws('.', r #>> '{attrs,type}', r #>> '{attrs,under_field}',
                                                               '', r #>> '{attrs,under_k}'))
                AND NOT EXISTS (SELECT 1 FROM core.nodes o WHERE o.owner_id IS NULL AND o.kind = 'option'
                                   AND o.status = 'active'
                                   AND o.name = concat_ws('.', r #>> '{attrs,type}', r #>> '{attrs,under_field}',
                                                          '', r #>> '{attrs,under_k}'))) THEN
    RAISE EXCEPTION 'tohum: % icinde ust degeri olmayan bagli secenek var', v_key USING ERRCODE = '22023';
  END IF;
  -- Ürün sınıfı ve sınıflama düğümü: üst düğüm (aynı türde) aynı pakette ya da sözlükte (arşivde olmayan) bulunmalı.
  -- (Ağaç on binlerce düğüm olabilir: anahtarlar bir kez çıkarılır; paket içinde bulunmayan üstler EXCEPT ile
  -- (hash/sıralama) ayrılır. İç içe döngülü karşılaştırma 30 bin düğümde dakikalar sürüyordu.)
  IF EXISTS (WITH pc AS MATERIALIZED (
               SELECT r ->> 'kind' AS kd, r ->> 'key' AS k, r #>> '{attrs,parent}' AS p
                 FROM jsonb_array_elements(v_rows) r
                WHERE r ->> 'kind' IN ('product_class', 'classification')),
             out_of_pkg AS (SELECT kd, p FROM pc WHERE coalesce(p, '') <> '' EXCEPT SELECT kd, k FROM pc)
             SELECT 1 FROM out_of_pkg m
              WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = m.kd
                                   AND n.status <> 'archived' AND n.name = m.p)) THEN
    RAISE EXCEPTION 'tohum: % icinde ust sinifi olmayan sinif var', v_key USING ERRCODE = '22023';
  END IF;
  -- Anahtar başka bir kaynağın (ya da çekirdek tohumun) kaydıysa dokunulmaz.
  IF EXISTS (SELECT 1 FROM core.nodes n, jsonb_array_elements(v_rows) r
              WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key'
                AND n.source IS DISTINCT FROM v_key) THEN
    RAISE EXCEPTION 'tohum: % icindeki bir anahtar baska bir kayitta kullaniliyor', v_key USING ERRCODE = '23505';
  END IF;

  -- Kaynak kaydı. Yönetici kapattıysa (archived) paket yüklenmez.
  SELECT * INTO v_ds FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source' AND name = v_key FOR UPDATE;
  IF FOUND AND v_ds.status = 'archived' THEN
    skipped := true;
    RETURN;
  END IF;
  IF FOUND AND v_ds.source IS DISTINCT FROM 'seed_pkg' THEN
    RAISE EXCEPTION 'tohum: % adli veri kaynagi baska bir yolla kayitli', v_key USING ERRCODE = '23505';
  END IF;
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  VALUES (NULL, 'data_source', v_key, 'private', 'active', 'seed_pkg', v_src - 'key')
  ON CONFLICT (kind, name) WHERE owner_id IS NULL
  DO UPDATE SET attributes = EXCLUDED.attributes;

  -- Aktör alt türü: üstü (ya da onun üstü) onay istiyorsa alt tür de ister; üstü kurumsa alt tür de kurumdur.
  WITH RECURSIVE up AS (
    SELECT r ->> 'key' AS k, r #>> '{attrs,parents,0}' AS p, 1 AS depth FROM jsonb_array_elements(v_rows) r
     WHERE r ->> 'kind' = 'actor_type'
    UNION ALL
    SELECT up.k, coalesce(n.attributes #>> '{parents,0}', d #>> '{attrs,parents,0}'), up.depth + 1
      FROM up
      LEFT JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'actor_type' AND n.name = up.p
      LEFT JOIN LATERAL (SELECT s AS d FROM jsonb_array_elements(v_rows) s
                          WHERE s ->> 'kind' = 'actor_type' AND s ->> 'key' = up.p) x ON true
     WHERE up.p IS NOT NULL AND up.depth < 6
  ), flags AS (
    SELECT up.k,
           bool_or(coalesce((n.attributes ->> 'approval')::boolean, false)
                   OR coalesce((s #>> '{attrs,approval}')::boolean, false)) AS appr,
           bool_or(up.depth = 1 AND (coalesce((n.attributes ->> 'org')::boolean, false)
                                     OR coalesce((s #>> '{attrs,org}')::boolean, false))) AS org
      FROM up
      LEFT JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'actor_type' AND n.name = up.p
      LEFT JOIN LATERAL (SELECT s FROM jsonb_array_elements(v_rows) s
                          WHERE s ->> 'kind' = 'actor_type' AND s ->> 'key' = up.p) x ON true
     GROUP BY up.k
  )
  SELECT jsonb_agg(CASE WHEN r ->> 'kind' = 'actor_type' THEN
           jsonb_set(r, '{attrs}', (r -> 'attrs')
             || CASE WHEN f.appr THEN '{"approval": true}'::jsonb ELSE '{}'::jsonb END
             || CASE WHEN f.org THEN '{"org": true}'::jsonb ELSE '{}'::jsonb END)
         ELSE r END)
    INTO v_rows
    FROM jsonb_array_elements(v_rows) r
    LEFT JOIN flags f ON r ->> 'kind' = 'actor_type' AND f.k = r ->> 'key';

  WITH ins AS (
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, source_ref, attributes)
    SELECT NULL, r ->> 'kind', r ->> 'key', CASE WHEN v_off THEN 'public' ELSE 'private' END,
           CASE WHEN v_off THEN 'active' ELSE 'proposed' END, v_key, left(r ->> 'key', 200), r -> 'attrs'
      FROM jsonb_array_elements(v_rows) r
    ON CONFLICT (kind, name) WHERE owner_id IS NULL DO NOTHING
    RETURNING 1)
  SELECT count(*) INTO added FROM ins;

  -- Değişen kayıt güncellenir; listeden düşüp geri gelen yeniden açılır (elle kapatılan kapalı kalır).
  WITH upd AS (
    UPDATE core.nodes n
       SET attributes = r -> 'attrs',
           status = CASE WHEN n.attributes ? 'dropped_in' THEN (CASE WHEN v_off THEN 'active' ELSE 'proposed' END)
                         ELSE n.status END,
           visibility = CASE WHEN n.attributes ? 'dropped_in' THEN (CASE WHEN v_off THEN 'public' ELSE 'private' END)
                             ELSE n.visibility END
      FROM jsonb_array_elements(v_rows) r
     WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key' AND n.source = v_key
       AND n.attributes IS DISTINCT FROM r -> 'attrs'
    RETURNING 1)
  SELECT count(*) INTO updated FROM upd;

  WITH arc AS (
    UPDATE core.nodes n
       SET status = 'archived', visibility = 'private',
           attributes = n.attributes || jsonb_build_object('dropped_in', v_ver)
     WHERE n.owner_id IS NULL AND n.kind = ANY (core.seed_kinds()) AND n.source = v_key
       AND NOT n.attributes ? 'dropped_in'
       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
                        WHERE r ->> 'kind' = n.kind AND r ->> 'key' = n.name)
    RETURNING 1)
  SELECT count(*) INTO archived FROM arc;

  UPDATE core.nodes SET attributes = attributes || jsonb_build_object(
           'loaded_at', now(), 'records', jsonb_array_length(v_rows))
   WHERE owner_id IS NULL AND kind = 'data_source' AND name = v_key;
END $$;

-- Paket listesi: her biri ayrı yüklenir; biri bozuksa hiçbiri yazılmaz (tek işlem).
CREATE OR REPLACE FUNCTION core.seed_apply_all(p_docs jsonb)
RETURNS TABLE (source text, added integer, updated integer, archived integer, skipped boolean)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  d jsonb;
BEGIN
  IF jsonb_typeof(p_docs) IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'tohum: paket listesi bekleniyor' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(DISTINCT x #>> '{source,key}') FROM jsonb_array_elements(p_docs) x) <> jsonb_array_length(p_docs) THEN
    RAISE EXCEPTION 'tohum: ayni kaynak iki pakette' USING ERRCODE = '22023';
  END IF;
  -- Aktör türleri önce (alt türler üstlerini), sonra seçenekler.
  FOR d IN SELECT x FROM jsonb_array_elements(p_docs) x
            ORDER BY NOT EXISTS (SELECT 1 FROM jsonb_array_elements(x -> 'records') r WHERE r ->> 'kind' = 'actor_type'),
                     x #>> '{source,key}' LOOP
    RETURN QUERY SELECT * FROM core.seed_apply(d);
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- 010'un seçenek okuyucusu: kullanımla biriken değerlerin yanında etkin tohum değerleri.
-- n yalnız gerçek seçimlerdir (tohumda 0). Sıra: çok seçilen önce, eşitlikte kaynaktaki sıra (rank), sonra ad.
-- Alan başına bağımsız 15, bağlı alanda üst değer başına 15 değer; en çok 12 alan. Dönüş biçimi 010 ile aynı.
CREATE OR REPLACE FUNCTION core.type_options(p_key text)
RETURNS TABLE (field text, field_label text, k text, label text, under_field text, under_k text, n integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH t AS (
    SELECT id FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_key AND status = 'active'
  ), g AS (
    SELECT v.field, v.k, v.under_field, v.under_k, count(*)::integer AS n, bool_and(v.other) AS other,
           mode() WITHIN GROUP (ORDER BY v.label) AS label,
           mode() WITHIN GROUP (ORDER BY v.field_label) AS field_label
      FROM core.type_values v JOIN t ON t.id = v.type_id
     GROUP BY v.field, v.k, v.under_field, v.under_k
  ), used AS (
    SELECT * FROM g WHERE g.n >= CASE WHEN g.other THEN 3 ELSE 2 END
  ), s AS (
    SELECT o.attributes ->> 'field' AS field, o.attributes ->> 'k' AS k,
           coalesce(o.attributes ->> 'under_field', '') AS under_field, coalesce(o.attributes ->> 'under_k', '') AS under_k,
           o.attributes ->> 'label' AS label, o.attributes ->> 'field_label' AS field_label,
           coalesce((o.attributes ->> 'rank')::integer, 100000) AS seed_rank
      FROM core.nodes o
     WHERE o.owner_id IS NULL AND o.kind = 'option' AND o.status = 'active' AND o.attributes ->> 'type' = p_key
  ), ok AS (
    SELECT coalesce(u.field, s.field) AS field, coalesce(u.k, s.k) AS k,
           coalesce(u.under_field, s.under_field) AS under_field, coalesce(u.under_k, s.under_k) AS under_k,
           coalesce(s.label, u.label) AS label, coalesce(s.field_label, u.field_label) AS field_label,
           coalesce(u.n, 0) AS n, s.seed_rank
      FROM used u
      FULL JOIN s ON s.field = u.field AND s.k = u.k AND s.under_field = u.under_field AND s.under_k = u.under_k
  ), fields AS (
    SELECT ok.field, sum(ok.n) AS total, count(*) AS vals FROM ok GROUP BY ok.field
     ORDER BY total DESC, vals DESC, ok.field LIMIT 12
  ), ranked AS (
    SELECT ok.*, row_number() OVER (PARTITION BY ok.field, ok.under_field, ok.under_k
                                    ORDER BY ok.n DESC, ok.seed_rank NULLS LAST, ok.k) AS r
      FROM ok JOIN fields f ON f.field = ok.field
  )
  SELECT r.field, r.field_label, r.k, r.label, r.under_field, r.under_k, r.n
    FROM ranked r WHERE r.r <= 15
   ORDER BY r.field, r.under_field, r.under_k, r.n DESC, r.seed_rank NULLS LAST, r.k
$$;
-- ---------------------------------------------------------------------------
-- Yönetim: kaynaklar ve kayıt sayıları; önerilenleri açma ve kaynağı kapatma (katalog yöneticisi).
-- sample: önerilen kayıtlardan sabit bir örneklem (en çok 8; ad ve varsa kaynağın özgün adı) — açmadan önce
-- çeviri ya da kuralla çıkarılan adların neye benzediği görülsün.
DROP FUNCTION IF EXISTS core.admin_seed_sources();
CREATE FUNCTION core.admin_seed_sources()
RETURNS TABLE (key text, label text, publisher text, version text, license text, official boolean, url text,
               status text, active integer, proposed integer, archived integer, loaded_at timestamptz,
               sample jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT d.name, d.attributes ->> 'label', d.attributes ->> 'publisher', d.attributes ->> 'version',
         d.attributes ->> 'license', coalesce((d.attributes ->> 'official')::boolean, false), d.attributes ->> 'url',
         d.status,
         count(n.id) FILTER (WHERE n.status = 'active')::integer,
         count(n.id) FILTER (WHERE n.status = 'proposed')::integer,
         count(n.id) FILTER (WHERE n.status = 'archived')::integer,
         (d.attributes ->> 'loaded_at')::timestamptz,
         (SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                    'label', coalesce(x.attributes ->> 'label', x.name), 'en', x.attributes ->> 'label_en'))), '[]')
            FROM (SELECT s.name, s.attributes FROM core.nodes s
                   WHERE s.owner_id IS NULL AND s.source = d.name AND s.kind = ANY (core.seed_kinds())
                     AND s.status = 'proposed'
                   ORDER BY md5(s.name) LIMIT 8) x)
    FROM core.nodes d
    LEFT JOIN core.nodes n ON n.owner_id IS NULL AND n.source = d.name AND n.kind = ANY (core.seed_kinds())
   WHERE d.owner_id IS NULL AND d.kind = 'data_source' AND d.source = 'seed_pkg'
   GROUP BY d.id
   ORDER BY count(n.id) FILTER (WHERE n.status = 'proposed') > 0 DESC, d.name;
END $$;

-- activate: kaynağın önerilen kayıtlarını açar (yeniden açılan kaynak da). archive: kaynağı ve bütün kayıtlarını
-- kapatır; sonraki yüklemeler atlanır. Kurum türü kullanılıyorsa kurumlar etkilenmez (tür adı kayıtta kalır).
CREATE OR REPLACE FUNCTION core.admin_seed_decide(p_source text, p_action text, p_reason text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.admin_need('catalog');
  v_ds  core.nodes;
  v_n   integer;
BEGIN
  SELECT * INTO v_ds FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'data_source' AND name = p_source AND source = 'seed_pkg' FOR UPDATE;
  IF NOT FOUND OR p_action NOT IN ('activate', 'archive') THEN
    RAISE EXCEPTION 'veri kaynagi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_action = 'activate' THEN
    UPDATE core.nodes SET status = 'active' WHERE id = v_ds.id;
    UPDATE core.nodes n SET status = 'active', visibility = 'public'
     WHERE n.owner_id IS NULL AND n.source = p_source AND n.kind = ANY (core.seed_kinds())
       AND (n.status = 'proposed' OR (n.status = 'archived' AND n.attributes ? 'source_off'))
       AND NOT n.attributes ? 'dropped_in';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    UPDATE core.nodes n SET attributes = n.attributes - 'source_off'
     WHERE n.owner_id IS NULL AND n.source = p_source AND n.attributes ? 'source_off';
  ELSE
    UPDATE core.nodes SET status = 'archived' WHERE id = v_ds.id;
    UPDATE core.nodes n SET status = 'archived', visibility = 'private',
                            attributes = n.attributes || '{"source_off": true}'::jsonb
     WHERE n.owner_id IS NULL AND n.source = p_source AND n.kind = ANY (core.seed_kinds()) AND n.status <> 'archived';
    GET DIAGNOSTICS v_n = ROW_COUNT;
  END IF;
  PERFORM core.admin_write_log(v_me, 'seed.' || p_action, 'data_source', v_ds.id, p_reason,
                               jsonb_build_object('source', p_source, 'records', v_n));
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.seed_kinds() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_source_check(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_option_key(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_code_key(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_record_check(text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_apply(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.seed_apply_all(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_seed_sources() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_seed_decide(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_seed_sources() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_seed_decide(text, text, text) TO n3_app;

SELECT * FROM core.seed_apply_all(:'seeds'::jsonb);
-- Binlerce kayıt birden gelince planlayıcı eski istatistikle yavaş plan seçmesin (ürün sınıfı önerisi gibi).
ANALYZE core.nodes;

COMMIT;
