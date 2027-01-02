-- =============================================================================
-- 031 — İşlem sözlüğü (action_schema v1): çekirdek denklemin "n İşlem" çarpanı veride.
--
-- Bugüne kadar hangi işlemlerin olduğu (hizmet almak, satmak, randevu almak ...) koddaki listelerdeydi
-- (journeys.ROUTES, LOCAL_KINDS, SERVICE_ROUTES, SUPPLY_ROUTES ...). Bu migration onları veriye taşır
-- (Anayasa 1.2): sahipsiz `action` düğümleri. Kod yalnız üç ilkeli ve var olan akışları bilir; bir işlem
-- bu ilkeller ve akışlarla anlatılan bir JSON kaydıdır. Yeni işlem kod değişikliği istemez.
--
--   attributes = {
--     label        kullanıcıya görünen ad
--     side         demand (arayan/alan) | supply (satan/sunan)
--     entry        ["chat"] | ["page"] | ["chat","page"]  sohbetten mi, işletme sayfasından mı açılır
--     flow         sohbet akışı (entry chat ise zorunlu): quote | listing | plan | record | steps | page_setup
--                  (plan: 032; record: 061, bilgiler toplanır, özet belge hazırlanır, iş kapanır)
--     local, typed il + ilçe zorunlu mu; işe katalog türü bağlanır mı
--     counterpart  karşı tarafın adı ("ustalardan"); plan cümlesinde kullanılır
--     hint         modele giden tek satırlık tanım (flow quote/listing/plan ise zorunlu)
--     steps        [{id, primitive, dimension?, confirm?, label?, measure?}]
--                  measure (062, belge akisi): cevabin belgede kullanimi: text | money (tutar) | qty (adet) |
--                  rate_add (eklenen oran, or. KDV) | rate_sub (dusulen oran, or. stopaj) | included (oranlar tutarin
--                  icinde mi: evet/hayir) | date. Hesabi cekirdek yapar (core.doc_calc).
--     doc          belge akisinda belgenin adi (062; or. 'Fatura', 'Dilekce')
--     doc_parts    belgenin parcalari (064): issuer (duzenleyen), recipient (alici), items (kalemler)
--                  measure ayrica: recipient (alicinin adi), item (kalemin adi)
--                  primitive: hold (bir kaynağın kapasitesini tutar; dimension slot | day_range | quantity | usage)
--                             advance (durum ilerler; confirm self | counterpart | both | none)
--                             ledger (yalnız eklenen deftere yazar; bu adım varsa risk normal olamaz)
--     like         (140) türlerde bu işlem gibi sayılan işlem: o işlemin geçerli olduğu tür bunda da geçerlidir
--     bid          (140, ilan akışında bir adımda) süreli teklif toplama: {best, start, days, extend, asked, answer, fee, deposit, next}
--     after        eşleşmeden sonraki adımlar (teklif akışında ve bid adımı olan ilanda, 035): [{id, label, confirm}]
--                  teklif seçimi işi kapatmaz; bu adımlar sırayla, confirm'in istediği tarafların onayıyla
--                  ilerler (self: talep eden, counterpart: karşı taraf, both: ikisi; Anayasa 7.10).
--                  Son adım tamamlanınca iş 'quote_selected' sonucuyla kapanır.
--     outcomes     030 sonuç sözlüğünden bu işte seçilebilenler (iptal türündeki sonuçlar her işte geçerli)
--     choice       (078) "Ne yapmak istiyorsun?" kartında görünen metin; yoksa label
--     words, weak_words (078) model yokken cümleden bu işlemi bulan kökler; zayıf kök yalnız güçlü kök yoksa
--                  sayılır. Yoksa işlemin adından bulunur (app/actions.py: guess).
--     side_words   (100) işin eyleminde geçince işi bu işlemin tarafına koyan kökler ("sat" → supply)
--     requirements 029 gereksinim setleri; actors person | business | semi_institution | institution | ai
--     risk         normal | money | legal | health;  order  sıralama
--   }
--
--     result       (108) başarılı kapanışın adı ("Aidat toplandı"); yoksa sonuç sözlüğündeki ad
--     area         (108) kendiliğinden açılmayan alan (db/seed/action_areas.json: işe alım, bağış)
--
-- Açılış kuralı (19 Aralık 2026 kararı; para ve hukuk için 25 Aralık 2026'da değişti, 108, Anayasa 6.6):
--   - Sağlık ve kapalı alanlar (area) her zaman katalog yöneticisinin onayıyla açılır.
--   - Diğerleri, para ve hukuk dahil, kanıt eşiğiyle açılır: model yeni bir işlem önerir (core.action_propose), kayıt
--     'proposed' + 'private' durur ve uygulama görmez; 5 farklı kullanıcı aynı işleme ihtiyaç duyunca
--     çekirdek açar. Önerilen işlem yalnız sohbetten açılır ve var olan bir akışı (quote | listing | plan |
--     record) kullanır. Öneren kullanıcının kendi işi öneriyle hemen yürür (061, core.action_need); başkalarına
--     açılması yine bu kurala bağlıdır.
--   - Yönetici her işlemi açabilir ya da kapatabilir (core.admin_action_decide); her karar denetim izinde.
--
-- Sonuç bekçisi: bir iş, işleminin `outcomes` listesinde olmayan bir sonuçla kapatılamaz (tetikleyici).
--
-- Çalıştırma (depo klasöründen, 030'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/031_actions.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set actions `cat db/seed/actions.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 078: sözcük listesi (yoksa geçerli): en çok 40 kök, her biri 2-40 karakter.
CREATE OR REPLACE FUNCTION core.action_words_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN p IS NULL THEN true
              WHEN jsonb_typeof(p) <> 'array' THEN false
              WHEN jsonb_array_length(p) NOT BETWEEN 1 AND 40 THEN false
              ELSE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p) w
                                WHERE jsonb_typeof(w) <> 'string' OR length(btrim(w #>> '{}')) NOT BETWEEN 2 AND 40) END
$$;

-- 081: adımın seçenekleri: 2-8 tane {"id","label"}, kimlikler tekrarsız.
CREATE OR REPLACE FUNCTION core.step_opens_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(p) IS DISTINCT FROM 'array' THEN false
              ELSE jsonb_array_length(p) BETWEEN 1 AND 10
                   AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p) x
                                    WHERE jsonb_typeof(x) <> 'string' OR (x #>> '{}') !~ '^[a-z][a-z0-9_]{1,39}$') END
$$;
CREATE OR REPLACE FUNCTION core.step_options_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(p) IS DISTINCT FROM 'array' THEN false
              WHEN jsonb_array_length(p) NOT BETWEEN 2 AND 8 THEN false
              WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(p) o WHERE jsonb_typeof(o) <> 'object') THEN false
              ELSE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p) o
                                WHERE coalesce(o ->> 'id', '') !~ '^[a-z][a-z0-9_]{0,29}$'
                                   OR length(btrim(coalesce(o ->> 'label', ''))) NOT BETWEEN 1 AND 40
                                   OR (o - 'id' - 'label') <> '{}')
                   AND (SELECT count(DISTINCT o ->> 'id') FROM jsonb_array_elements(p) o) = jsonb_array_length(p) END
$$;

-- 140: süreli teklif toplama (açık artırma gibi): en iyi teklif hangisi, başlangıç sorusu, seçilebilecek süreler (gün),
-- son dakikada gelen teklifin uzattığı süre (dakika), sohbette aynı bilgiyi soran soruların sözcükleri.
CREATE OR REPLACE FUNCTION core.step_bid_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(p) IS DISTINCT FROM 'object' OR jsonb_typeof(p -> 'days') IS DISTINCT FROM 'array' THEN false
              WHEN p ? 'asked' AND jsonb_typeof(p -> 'asked') <> 'object' THEN false
              ELSE p - 'best' - 'start' - 'days' - 'extend' - 'asked' - 'answer' - 'fee' - 'deposit' - 'next' - 'places' - 'agree' - 'follow' - 'fail' = '{}'
                   -- 144: kazananla görüşme süresi ve hatırlatma (gün), teklif verenin ücreti ve ilan sahibinin depozitosu (fiyat kalemleri)
                   AND (NOT p ? 'answer' OR jsonb_typeof(p -> 'answer') = 'object' AND (p -> 'answer') - 'days' - 'remind' = '{}'
                        AND coalesce(p #>> '{answer,days}', '') ~ '^([2-9]|1[0-4])$' AND coalesce(p #>> '{answer,remind}', '') ~ '^([1-9]|1[0-3])$'
                        AND (p #>> '{answer,remind}')::int < (p #>> '{answer,days}')::int)
                   AND (NOT p ? 'deposit' OR p ? 'answer')
                   -- 145: depozitonun kaç kişilik ayrılabileceği (seçenekler)
                   AND (NOT p ? 'places' OR p ? 'deposit' AND jsonb_path_exists(p, 'strict $.places ? (@.size() >= 1 && @.size() <= 5)')
                        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'places') x WHERE x !~ '^([1-9][0-9]?|100)$'))
                   AND coalesce(p ->> 'next', '1') ~ '^[1-7]$'      -- 145: sıradaki teklifin cevap süresi (gün)
                   -- 147: iki onayla değişen koşullar (kimlik, ad, girdi türü) ve susan tarafa hatırlatma ile kapanış (gün)
                   AND (NOT p ? 'agree' OR jsonb_path_exists(p, 'strict $.agree ? (@.size() >= 1 && @.size() <= 6)')
                        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p -> 'agree') x WHERE jsonb_typeof(x) <> 'object' OR x - 'id' - 'label' - 'input' <> '{}'
                                           OR coalesce(x ->> 'id', '') !~ '^[a-z][a-z0-9_]{1,29}$' OR length(coalesce(x ->> 'label', '')) NOT BETWEEN 1 AND 40
                                           OR coalesce(x ->> 'input', '') NOT IN ('time', 'money', 'text')))
                   AND (NOT p ? 'follow' OR p ? 'answer' AND jsonb_typeof(p -> 'follow') = 'object' AND (p -> 'follow') - 'remind' - 'days' - 'close' = '{}'
                        AND coalesce(p #>> '{follow,remind}', '') ~ '^[1-9]$' AND coalesce(p #>> '{follow,days}', '') ~ '^([2-9]|1[0-4])$' AND coalesce(p #>> '{follow,close}', '') ~ '^([3-9]|[12][0-9]|30)$'
                        AND (p #>> '{follow,remind}')::int < (p #>> '{follow,days}')::int AND (p #>> '{follow,days}')::int < (p #>> '{follow,close}')::int)
                   -- 148: "olmadı" sebepleri (kimlik, ad, kusur, kim söyler, gün geçince mi) ve cevap süresi (gün)
                   AND (NOT p ? 'fail' OR p ? 'follow' AND jsonb_typeof(p -> 'fail') = 'object' AND (p -> 'fail') - 'remind' - 'close' - 'why' = '{}'
                        AND coalesce(p #>> '{fail,remind}', '') ~ '^[1-9]$' AND coalesce(p #>> '{fail,close}', '') ~ '^([2-9]|1[0-4])$'
                        AND (p #>> '{fail,remind}')::int < (p #>> '{fail,close}')::int
                        AND jsonb_path_exists(p, 'strict $.fail.why ? (@.size() >= 1 && @.size() <= 10)')
                        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p #> '{fail,why}') x WHERE jsonb_typeof(x) <> 'object' OR x - 'id' - 'label' - 'fault' - 'side' - 'late' <> '{}'
                                           OR coalesce(x ->> 'id', '') !~ '^[a-z][a-z0-9_]{1,29}$' OR length(coalesce(x ->> 'label', '')) NOT BETWEEN 1 AND 60
                                           OR coalesce(x ->> 'fault', '') NOT IN ('other', 'none') OR coalesce(x ->> 'side', 'provider') NOT IN ('requester', 'provider')
                                           OR coalesce(x -> 'late', 'true') NOT IN ('true', 'false')))
                   AND coalesce(p ->> 'fee', 'x1') ~ '^[a-z][a-z0-9_]{1,39}$' AND coalesce(p ->> 'deposit', 'x1') ~ '^[a-z][a-z0-9_]{1,39}$'
                   AND coalesce(p ->> 'best', '') IN ('high', 'low')
                   AND coalesce(p ->> 'start', '') ~ '^[a-z][a-z0-9_]{1,29}$'
                   AND jsonb_array_length(p -> 'days') BETWEEN 1 AND 8
                   AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'days') d WHERE d !~ '^([1-9]|1[0-4])$')
                   AND coalesce(p ->> 'extend', '0') ~ '^([0-9]|[1-5][0-9]|60)$'
                   AND NOT EXISTS (SELECT 1 FROM jsonb_each(coalesce(p -> 'asked', '{}')) a
                                    WHERE a.key NOT IN ('start', 'step', 'days') OR NOT core.action_words_ok(a.value)) END
$$;

-- 081: ana ekrandaki örnek cümleler (yoksa geçerli): en çok 6 cümle, her biri 3-80 karakter.
CREATE OR REPLACE FUNCTION core.action_examples_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN p IS NULL THEN true
              WHEN jsonb_typeof(p) <> 'array' THEN false
              WHEN jsonb_array_length(p) NOT BETWEEN 1 AND 6 THEN false
              ELSE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p) w
                                WHERE jsonb_typeof(w) <> 'string' OR length(btrim(w #>> '{}')) NOT BETWEEN 3 AND 80
                                   OR (w #>> '{}') ~* '(https?://|www\.|javascript:|<)') END
$$;

-- 081: sayfa kurulumunun verisi: adım sırası, birimler, boş formun gün ve saatleri, modülü öneren sözcükler.
-- 083: fiyat birimi: "kg", "m²", "yarım gün", "100 gr"; en çok 12 karakter, para birimi olamaz.
CREATE OR REPLACE FUNCTION core.unit_ok(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(length(p) <= 12 AND p ~ '^([1-9][0-9]{0,3} )?[[:alpha:]]{1,10}[²³]?( [[:alpha:]]{1,8})?$'
                  AND p !~* '(^| )(tl|try|lira)( |$)', false)
$$;

CREATE OR REPLACE FUNCTION core.action_setup_ok(p jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE h jsonb := p -> 'hours';
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR jsonb_typeof(h) IS DISTINCT FROM 'object'
     OR jsonb_typeof(p -> 'steps') IS DISTINCT FROM 'array' OR jsonb_typeof(p -> 'units') IS DISTINCT FROM 'array'
     OR jsonb_typeof(p -> 'module_words') IS DISTINCT FROM 'object' OR jsonb_typeof(h -> 'days') IS DISTINCT FROM 'array' THEN
    RETURN false;
  END IF;
  RETURN NOT EXISTS (SELECT 1 FROM jsonb_object_keys(p) k WHERE k NOT IN ('steps', 'units', 'hours', 'item_minutes', 'module_words', 'unit_words'))
     AND NOT EXISTS (SELECT 1 FROM jsonb_object_keys(h) k
                      WHERE k NOT IN ('days', 'open', 'close', 'step', 'capacity', 'horizon_days', 'min_notice'))
     AND jsonb_array_length(p -> 'steps') BETWEEN 1 AND 20
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'steps') s WHERE s !~ '^[a-z][a-z0-9_]{1,29}$')
     AND jsonb_array_length(p -> 'units') BETWEEN 1 AND 30
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(p -> 'units') u WHERE NOT core.unit_ok(u))
     AND jsonb_array_length(h -> 'days') BETWEEN 1 AND 7
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(h -> 'days') d WHERE d !~ '^[1-7]$')
     AND coalesce(h ->> 'open', '') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' AND coalesce(h ->> 'close', '') ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
     AND (h ->> 'open') < (h ->> 'close')
     AND coalesce(h ->> 'step', '') IN ('10', '15', '20', '30', '60') AND coalesce(h ->> 'capacity', '') ~ '^([1-9]|1[0-9]|20)$'
     AND coalesce(h ->> 'horizon_days', '') IN ('7', '14', '30', '60') AND coalesce(h ->> 'min_notice', '') IN ('0', '30', '60', '120', '1440')
     AND coalesce(p ->> 'item_minutes', '') IN ('10', '15', '20', '30', '40', '45', '60', '75', '90', '120', '150', '180', '240')
     AND NOT EXISTS (SELECT 1 FROM jsonb_each(p -> 'module_words') w WHERE w.key !~ '^[a-z][a-z0-9_]{1,39}$' OR NOT core.action_words_ok(w.value))
     -- 083: hangi sözcükteki kaleme hangi birim önerilsin
     AND (NOT p ? 'unit_words' OR jsonb_typeof(p -> 'unit_words') = 'object')
     AND NOT EXISTS (SELECT 1 FROM jsonb_each(CASE WHEN jsonb_typeof(p -> 'unit_words') = 'object' THEN p -> 'unit_words' ELSE '{}' END) w
                      WHERE NOT core.unit_ok(w.key) OR NOT core.action_words_ok(w.value));
END $$;

-- 081: yöneticinin düzenledikleri ayrı durur; tohum yeniden yazılınca üstüne eklenir (karar ezilmez).
CREATE TABLE IF NOT EXISTS core.action_edits (
  action_id  uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  patch      jsonb NOT NULL CHECK (jsonb_typeof(patch) = 'object'),
  updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.action_edits ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.action_edits FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.action_edits FROM PUBLIC;

-- İşlem kaydının biçimi (tohum, öneri ve yönetici kararı aynı kurala bakar).
-- 149: işlem ücreti, işlemin koşuludur. price: fiyat kalemi; who: payı olan roller (sayısı ve adı işleme göre); pays: hangi sonuçta
-- kimden kesilir (all: hepsi, fault: kusurlu olan, none: kimse, ya da rol listesi). Her sonucun karşılığı yazılır.
CREATE OR REPLACE FUNCTION core.action_share_ok(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN jsonb_typeof(p) IS DISTINCT FROM 'object' OR jsonb_typeof(p -> 'who') IS DISTINCT FROM 'array' OR jsonb_typeof(p -> 'pays') IS DISTINCT FROM 'object' THEN false
    ELSE p - 'price' - 'who' - 'pays' = '{}' AND coalesce(p ->> 'price', '') ~ '^[a-z][a-z0-9_]{1,39}$' AND jsonb_array_length(p -> 'who') BETWEEN 1 AND 8
         AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p -> 'who') w WHERE jsonb_typeof(w) <> 'string' OR w #>> '{}' !~ '^[a-z][a-z0-9_]{1,29}$')
         AND p -> 'pays' ?& ARRAY['done', 'left', 'clear', 'split'] AND (p -> 'pays') - 'done' - 'left' - 'clear' - 'split' = '{}'
         AND NOT EXISTS (SELECT 1 FROM jsonb_each(p -> 'pays') x WHERE NOT CASE jsonb_typeof(x.value)
               WHEN 'string' THEN x.value IN ('"all"', '"none"') OR x.value = '"fault"' AND x.key = 'left'
               WHEN 'array' THEN jsonb_array_length(x.value) > 0 AND p -> 'who' @> x.value ELSE false END) END
$$;

CREATE OR REPLACE FUNCTION core.action_check(p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_bad   text;
  v_entry jsonb := p_attrs -> 'entry';
  v_flow  text  := p_attrs ->> 'flow';
  v_steps jsonb := p_attrs -> 'steps';
  v_s     jsonb;
  v_ids   text[] := '{}';
  v_led   boolean := false;
  v_after jsonb := p_attrs -> 'after';
BEGIN
  IF coalesce(p_key, '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'islem: anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 16384
     OR core.has_hidden_chars(p_attrs::text) THEN
    RAISE EXCEPTION 'islem: nitelikler gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT string_agg(k, ', ') INTO v_bad FROM jsonb_object_keys(p_attrs) k
   WHERE k NOT IN ('label', 'side', 'entry', 'flow', 'local', 'typed', 'counterpart', 'hint', 'steps',
                   'outcomes', 'requirements', 'actors', 'risk', 'order', 'after', 'doc', 'doc_parts',
                   'choice', 'words', 'weak_words', 'side_words', 'examples', 'setup', 'result', 'area', 'like', 'share');
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'islem: bilinmeyen alan: %', v_bad USING ERRCODE = '22023';
  END IF;
  v_bad := CASE
    WHEN length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 60 THEN 'label'
    WHEN coalesce(p_attrs ->> 'side', '') NOT IN ('demand', 'supply') THEN 'side'
    WHEN jsonb_typeof(v_entry) IS DISTINCT FROM 'array' OR jsonb_array_length(v_entry) NOT BETWEEN 1 AND 2
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_entry) e WHERE e NOT IN ('"chat"', '"page"'))
         OR (SELECT count(DISTINCT e) FROM jsonb_array_elements(v_entry) e) <> jsonb_array_length(v_entry) THEN 'entry'
    WHEN (v_entry ? 'chat') AND coalesce(v_flow, '') NOT IN ('quote', 'listing', 'plan', 'record', 'steps', 'page_setup') THEN 'flow'
    WHEN NOT (v_entry ? 'chat') AND p_attrs ? 'flow' AND v_flow IS DISTINCT FROM 'catalog' THEN 'flow (yalniz sohbetten acilan islemde)'
    WHEN v_flow IN ('quote', 'listing', 'plan', 'record', 'steps') AND length(btrim(coalesce(p_attrs ->> 'hint', ''))) NOT BETWEEN 3 AND 300 THEN 'hint'
    -- hint modelin istemine girer: tek satir, yalniz harf, rakam ve sade noktalama (talimat sokulamasin diye dar)
    WHEN p_attrs ? 'hint' AND (jsonb_typeof(p_attrs -> 'hint') IS DISTINCT FROM 'string'
                              OR length(p_attrs ->> 'hint') > 300
                              OR (p_attrs ->> 'hint') ~ '[^[:alnum:] ,.;:/()''"!?+-]') THEN 'hint'
    -- 062: belge akisinda belgenin adi (isim, or. 'Fatura'); kullanici belgenin basliginda gorur
    WHEN p_attrs ? 'doc' AND (coalesce(v_flow, '') <> 'record' OR jsonb_typeof(p_attrs -> 'doc') IS DISTINCT FROM 'string'
                              OR length(btrim(p_attrs ->> 'doc')) NOT BETWEEN 2 AND 40
                              OR core.has_hidden_chars(p_attrs ->> 'doc')) THEN 'doc'
    -- 064: belgenin parcalari (duzenleyen, alici, kalemler)
    WHEN p_attrs ? 'doc_parts' AND (coalesce(v_flow, '') <> 'record' OR jsonb_typeof(p_attrs -> 'doc_parts') IS DISTINCT FROM 'array'
         OR jsonb_array_length(p_attrs -> 'doc_parts') > 3
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'doc_parts') o
                     WHERE o NOT IN ('"issuer"', '"recipient"', '"items"'))) THEN 'doc_parts'
    WHEN p_attrs ? 'share' AND core.action_share_ok(p_attrs -> 'share') IS NOT TRUE THEN 'share'
    -- 078: yol kartindaki metin ve modelsiz tahminin kokleri
    WHEN p_attrs ? 'choice' AND (jsonb_typeof(p_attrs -> 'choice') IS DISTINCT FROM 'string'
                                OR length(btrim(p_attrs ->> 'choice')) NOT BETWEEN 1 AND 60) THEN 'choice'
    -- 108: başarılı kapanışın adı ve kendiliğinden açılmayan alan
    WHEN p_attrs ? 'result' AND (jsonb_typeof(p_attrs -> 'result') IS DISTINCT FROM 'string'
                                OR length(btrim(p_attrs ->> 'result')) NOT BETWEEN 3 AND 40 OR (p_attrs ->> 'result') ~ '[0-9@/<>]') THEN 'result'
    WHEN p_attrs ? 'area' AND coalesce(p_attrs ->> 'area', '') !~ '^[a-z][a-z0-9_]{1,29}$' THEN 'area'
    WHEN NOT core.action_words_ok(p_attrs -> 'words') THEN 'words'
    WHEN NOT core.action_words_ok(p_attrs -> 'weak_words') THEN 'weak_words'
    WHEN NOT core.action_words_ok(p_attrs -> 'side_words') THEN 'side_words'
    WHEN NOT core.action_examples_ok(p_attrs -> 'examples') THEN 'examples'
    WHEN p_attrs ? 'setup' AND (coalesce(v_flow, '') <> 'page_setup' OR NOT core.action_setup_ok(p_attrs -> 'setup')) THEN 'setup'
    WHEN p_attrs ? 'local' AND jsonb_typeof(p_attrs -> 'local') IS DISTINCT FROM 'boolean' THEN 'local'
    WHEN p_attrs ? 'typed' AND jsonb_typeof(p_attrs -> 'typed') IS DISTINCT FROM 'boolean' THEN 'typed'
    WHEN p_attrs ? 'counterpart' AND (jsonb_typeof(p_attrs -> 'counterpart') IS DISTINCT FROM 'string'
                                     OR length(btrim(p_attrs ->> 'counterpart')) NOT BETWEEN 2 AND 40) THEN 'counterpart'
    WHEN coalesce(p_attrs ->> 'risk', '') NOT IN ('normal', 'money', 'legal', 'health') THEN 'risk'
    WHEN p_attrs ? 'order' AND jsonb_typeof(p_attrs -> 'order') IS DISTINCT FROM 'number' THEN 'order'
    WHEN p_attrs ? 'outcomes' AND (jsonb_typeof(p_attrs -> 'outcomes') IS DISTINCT FROM 'array'
         OR jsonb_array_length(p_attrs -> 'outcomes') NOT BETWEEN 1 AND 12
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'outcomes') o
                     WHERE jsonb_typeof(o) IS DISTINCT FROM 'string' OR (o #>> '{}') !~ '^[a-z][a-z0-9_]{1,39}$')) THEN 'outcomes'
    WHEN p_attrs ? 'requirements' AND (jsonb_typeof(p_attrs -> 'requirements') IS DISTINCT FROM 'array'
         OR jsonb_array_length(p_attrs -> 'requirements') NOT BETWEEN 1 AND 12
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'requirements') o
                     WHERE jsonb_typeof(o) IS DISTINCT FROM 'string' OR (o #>> '{}') !~ '^[a-z][a-z0-9_]{1,39}$')) THEN 'requirements'
    WHEN p_attrs ? 'actors' AND (jsonb_typeof(p_attrs -> 'actors') IS DISTINCT FROM 'array'
         OR jsonb_array_length(p_attrs -> 'actors') NOT BETWEEN 1 AND 5
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_attrs -> 'actors') o
                     WHERE o NOT IN ('"person"', '"business"', '"semi_institution"', '"institution"', '"ai"'))) THEN 'actors'
    WHEN jsonb_typeof(v_steps) IS DISTINCT FROM 'array' OR jsonb_array_length(v_steps) NOT BETWEEN 1 AND 12 THEN 'steps'
    -- 140: teklif toplayan ilanda da eslesmeden sonraki adimlar vardir (kazananla teslim)
    WHEN v_after IS NOT NULL AND coalesce(v_flow, '') <> 'quote'
         AND NOT (coalesce(v_flow, '') = 'listing' AND jsonb_path_exists(v_steps, '$[*].bid')) THEN 'after (yalniz teklif toplanan akista)'
    WHEN p_attrs ? 'like' AND coalesce(p_attrs ->> 'like', '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN 'like'
    WHEN jsonb_array_length(jsonb_path_query_array(v_steps, '$[*] ? (exists(@.bid))')) > 1 THEN 'bid (bir adimda olur)'
    WHEN v_after IS NOT NULL AND (jsonb_typeof(v_after) IS DISTINCT FROM 'array'
         OR jsonb_array_length(v_after) NOT BETWEEN 1 AND 8
         OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_after) a
                     WHERE jsonb_typeof(a) IS DISTINCT FROM 'object'
                        OR EXISTS (SELECT 1 FROM jsonb_object_keys(a) k WHERE k NOT IN ('id', 'label', 'confirm'))
                        OR coalesce(a ->> 'id', '') !~ '^[a-z][a-z0-9_]{1,29}$'
                        OR length(btrim(coalesce(a ->> 'label', ''))) NOT BETWEEN 1 AND 60
                        OR core.has_hidden_chars(coalesce(a ->> 'label', ''))
                        OR coalesce(a ->> 'confirm', '') NOT IN ('self', 'counterpart', 'both'))
         OR (SELECT count(DISTINCT a ->> 'id') FROM jsonb_array_elements(v_after) a) <> jsonb_array_length(v_after)) THEN 'after'
    ELSE NULL END;
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'islem: % gecersiz (%)', v_bad, p_key USING ERRCODE = '22023';
  END IF;
  FOR v_s IN SELECT s FROM jsonb_array_elements(v_steps) s LOOP
    -- not: IF kosulunun icinde CASE ... THEN kullanilamaz (plpgsql ilk THEN'de keser); once ayri hesaplanir.
    IF jsonb_typeof(v_s) IS DISTINCT FROM 'object' THEN
      RAISE EXCEPTION 'islem: adim nesne olmali (%)', p_key USING ERRCODE = '22023';
    END IF;
    v_bad := CASE WHEN v_s ->> 'primitive' = 'hold'
                       AND (coalesce(v_s ->> 'dimension', '') NOT IN ('slot', 'day_range', 'quantity', 'usage') OR v_s ? 'confirm') THEN 'hold'
                  WHEN v_s ->> 'primitive' = 'advance'
                       AND (coalesce(v_s ->> 'confirm', '') NOT IN ('self', 'counterpart', 'both', 'none') OR v_s ? 'dimension') THEN 'advance'
                  WHEN v_s ->> 'primitive' = 'ledger' AND (v_s ? 'dimension' OR v_s ? 'confirm') THEN 'ledger'
                  WHEN coalesce(v_s ->> 'primitive', '') NOT IN ('hold', 'advance', 'ledger') THEN 'primitive'
                  ELSE NULL END;
    IF v_bad IS NOT NULL
       OR EXISTS (SELECT 1 FROM jsonb_object_keys(v_s) k WHERE k NOT IN ('id', 'primitive', 'dimension', 'confirm', 'label', 'measure',
                                                                              'price', 'short', 'later', 'options', 'opens', 'bid'))
       -- 140: sureli teklif toplama; baslangic fiyati ayni islemin tutar sorusudur
       OR (v_s ? 'bid' AND (coalesce(v_flow, '') NOT IN ('listing', 'quote') OR v_s ->> 'primitive' IS DISTINCT FROM 'advance'
                            OR v_s ->> 'confirm' IS DISTINCT FROM 'counterpart' OR v_after IS NULL OR NOT core.step_bid_ok(v_s -> 'bid')
                            OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_steps) q
                                            WHERE q ->> 'id' = v_s #>> '{bid,start}' AND q ->> 'measure' = 'money')))
       -- 081: karşı tarafa sorulan zamanın seçenekleri, en yakından uzağa
       OR (v_s ? 'options' AND (v_s ->> 'confirm' IS DISTINCT FROM 'counterpart' OR NOT core.step_options_ok(v_s -> 'options')))
       -- 072: adimin ucreti fiyat sozlugundeki kalemdir (or. ilan ucreti); yalniz deftere yazan adimda
       OR (v_s ? 'price' AND (v_s ->> 'primitive' IS DISTINCT FROM 'ledger' OR jsonb_typeof(v_s -> 'price') IS DISTINCT FROM 'string'
                              OR (v_s ->> 'price') !~ '^[a-z][a-z0-9_]{1,39}$'))
       -- 082: ucret isin yayinini degil, sayfadaki bu modullerin formunu acar
       OR (v_s ? 'opens' AND (NOT v_s ? 'price' OR NOT core.step_opens_ok(v_s -> 'opens')))
       -- 072: sorunun ozetteki kisa adi ve "sonra konusalim" kacisi
       OR (v_s ? 'short' AND (length(btrim(coalesce(v_s ->> 'short', ''))) NOT BETWEEN 1 AND 40 OR core.has_hidden_chars(v_s ->> 'short')))
       OR (v_s ? 'later' AND (length(btrim(coalesce(v_s ->> 'later', ''))) NOT BETWEEN 1 AND 40 OR core.has_hidden_chars(v_s ->> 'later')))
       -- 062: sorunun cevabi belgede nasil kullanilir (tutar, adet, oran ...); hesabi cekirdek yapar
       OR (v_s ? 'measure' AND coalesce(v_s ->> 'measure', '') NOT IN
           ('text', 'money', 'qty', 'rate_add', 'rate_sub', 'included', 'date', 'recipient', 'item'))
       OR coalesce(v_s ->> 'id', '') !~ '^[a-z][a-z0-9_]{1,29}$' OR (v_s ->> 'id') = ANY (v_ids)
       OR (v_s ? 'label' AND length(btrim(coalesce(v_s ->> 'label', ''))) NOT BETWEEN 1 AND 60) THEN
      RAISE EXCEPTION 'islem: adim gecersiz (%): %', p_key, v_s USING ERRCODE = '22023';
    END IF;
    v_ids := v_ids || (v_s ->> 'id');
    -- fiyat kalemine bagli adim serbest defter yazimi degildir: tutari ve onayi 055 denetler
    v_led := v_led OR ((v_s ->> 'primitive') = 'ledger' AND NOT v_s ? 'price');
  END LOOP;
  IF v_led AND p_attrs ->> 'risk' = 'normal' THEN
    RAISE EXCEPTION 'islem: deftere yazan islem normal riskli olamaz (%)', p_key USING ERRCODE = '22023';
  END IF;
END $$;

-- Başvurular gerçekten var mı: sonuçlar etkin 030 sözlüğünde, gereksinim setleri 029'da.
CREATE OR REPLACE FUNCTION core.action_refs_check(p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_bad text;
BEGIN
  SELECT string_agg(o #>> '{}', ', ') INTO v_bad
    FROM jsonb_array_elements(coalesce(p_attrs -> 'outcomes', '[]')) o
   WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'outcome'
                        AND n.name = o #>> '{}' AND n.status = 'active');
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'islem: bilinmeyen sonuc (%): %', p_key, v_bad USING ERRCODE = '22023';
  END IF;
  SELECT string_agg(o #>> '{}', ', ') INTO v_bad
    FROM jsonb_array_elements(coalesce(p_attrs -> 'requirements', '[]')) o
   WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'requirement'
                        AND n.name = o #>> '{}' AND n.status <> 'archived');
  IF v_bad IS NOT NULL THEN
    RAISE EXCEPTION 'islem: bilinmeyen gereksinim seti (%): %', p_key, v_bad USING ERRCODE = '22023';
  END IF;
END $$;

-- Kanıt: bir işleme hangi kullanıcıların ihtiyaç duyduğu (öneri sayacı). Yalnız fonksiyonlar dokunur.
CREATE TABLE IF NOT EXISTS core.action_support (
  action_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  created    boolean NOT NULL DEFAULT false,      -- öneriyi ilk bu kullanıcı açtı
  at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (action_id, owner_id)
);
CREATE INDEX IF NOT EXISTS action_support_owner_idx ON core.action_support (owner_id, at);
ALTER TABLE core.action_support ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.action_support FORCE ROW LEVEL SECURITY;

-- Uygulama: model yeni bir işlem önerir; çekirdek karar verir. Dönüş: işlemin durumu
-- ('active' | 'proposed' | 'archived'). Öneri 5 farklı kullanıcıya ulaşınca kendiliğinden açılır; sağlık ve kapalı
-- alan (area) önerisi hep yöneticiyi bekler. Deftere yazan (ücret, para) adım öneride olamaz: parayla ilgili yol
-- yalnız çekirdekte ve tohumdadır. Kullanıcı başına günde en çok 20 öneri.
CREATE OR REPLACE FUNCTION core.action_propose(p_key text, p_attrs jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_row core.nodes;
  v_n   integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'islem onermek icin oturum gerekir' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name = p_key FOR UPDATE;
  IF FOUND AND v_row.status <> 'proposed' THEN
    RETURN v_row.status;               -- zaten açık ya da yönetici kapatmış: öneri bir şey değiştirmez
  END IF;
  IF NOT FOUND THEN
    PERFORM core.action_check(p_key, p_attrs);
    PERFORM core.action_refs_check(p_key, p_attrs);
    IF p_attrs -> 'entry' <> '["chat"]'::jsonb OR p_attrs ->> 'flow' NOT IN ('quote', 'listing', 'plan', 'record') THEN
      RAISE EXCEPTION 'islem: oneri yalniz sohbetten acilan quote/listing/plan/record akisi olabilir' USING ERRCODE = '22023';
    END IF;
    IF jsonb_path_exists(p_attrs, '$.steps[*] ? (@.primitive == "ledger")') THEN
      RAISE EXCEPTION 'islem: oneri deftere yazan adim iceremez' USING ERRCODE = '22023';
    END IF;
    SELECT count(*) INTO v_n FROM core.action_support WHERE owner_id = v_me AND created AND at > now() - interval '1 day';
    IF v_n >= 20 THEN
      RAISE EXCEPTION 'islem: gunluk oneri siniri' USING ERRCODE = '54000';
    END IF;
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (NULL, 'action', p_key, 'private', 'proposed', 'model', p_attrs)
    RETURNING * INTO v_row;
    INSERT INTO core.action_support (action_id, owner_id, created) VALUES (v_row.id, v_me, true);
  ELSE
    INSERT INTO core.action_support (action_id, owner_id) VALUES (v_row.id, v_me) ON CONFLICT DO NOTHING;
  END IF;
  SELECT count(*) INTO v_n FROM core.action_support WHERE action_id = v_row.id;
  IF v_n >= 5 AND v_row.attributes ->> 'risk' <> 'health' AND NOT v_row.attributes ? 'area'
     AND NOT jsonb_path_exists(v_row.attributes, '$.steps[*] ? (@.primitive == "ledger")') THEN   -- eski önerilerde ücret adımı kalmış olabilir
    PERFORM core.action_check(v_row.name, v_row.attributes);
    PERFORM core.action_refs_check(v_row.name, v_row.attributes);
    UPDATE core.nodes SET status = 'active', visibility = 'public' WHERE id = v_row.id;
    RETURN 'active';
  END IF;
  RETURN 'proposed';
END $$;

-- 061: öneren kullanıcının işi öneriyle hemen yürür. Öneri kaydedilir (ya da desteklenir) ve işin kullanacağı
-- kayıtlı tanım döner: aynı anahtarı daha önce başka biri önerdiyse onun tanımı (iki farklı tanım oluşmaz).
CREATE OR REPLACE FUNCTION core.action_need(p_key text, p_attrs jsonb)
RETURNS TABLE (status text, attributes jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_st text;
BEGIN
  -- 062/064: olcusuz ya da parcasiz eski belge tanimi, yalniz onerenin kendisi kullaniyorsa ve henuz
  -- herkese acilmadiysa yeni (olculu) oneriyle yenilenir; baskasinin destekledigi tanim degismez.
  IF p_attrs ->> 'flow' = 'record' AND jsonb_path_exists(p_attrs, '$.steps[*].measure') THEN
    PERFORM core.action_check(p_key, p_attrs);
    UPDATE core.nodes n SET attributes = p_attrs
     WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = p_key AND n.status = 'proposed'
       AND n.attributes ->> 'flow' = 'record'
       AND (NOT jsonb_path_exists(n.attributes, '$.steps[*].measure')
            OR (p_attrs ? 'doc_parts' AND NOT n.attributes ? 'doc_parts'))   -- 064: parcasiz eski tanim
       AND NOT EXISTS (SELECT 1 FROM core.action_support s WHERE s.action_id = n.id AND s.owner_id <> core.current_owner())
       AND EXISTS (SELECT 1 FROM core.action_support s WHERE s.action_id = n.id AND s.owner_id = core.current_owner());
  END IF;
  v_st := core.action_propose(p_key, p_attrs);
  RETURN QUERY SELECT v_st, n.attributes FROM core.nodes n
                WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = p_key;
END $$;

-- 061: uygulama belleği için önerilen (henüz açılmamış) işlemlerin tanımı. Destekleyenler dönmez. Bu tanımlar
-- modelin istemine ve "Ne yapalım?" listesine girmez; yalnız işi zaten o işlemde olanlar kullanır.
CREATE OR REPLACE FUNCTION core.action_proposals()
RETURNS TABLE (name text, attributes jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, n.attributes FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.status = 'proposed'
   ORDER BY n.created_at DESC LIMIT 500
$$;

-- Katalog yöneticisi: işlemler (önerilenler önce), destekleyen kullanıcı sayısıyla.
DROP FUNCTION IF EXISTS core.admin_actions();     -- 081: dönen sütunlar arttı
CREATE FUNCTION core.admin_actions()
RETURNS TABLE (key text, label text, side text, entry jsonb, flow text, risk text, status text, source text,
               supporters bigint, updated_at timestamptz, attrs jsonb, edited jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT n.name, n.attributes ->> 'label', n.attributes ->> 'side', n.attributes -> 'entry', n.attributes ->> 'flow',
         n.attributes ->> 'risk', n.status, n.source,
         (SELECT count(*) FROM core.action_support s WHERE s.action_id = n.id), n.updated_at, n.attributes,
         (SELECT to_jsonb(array(SELECT jsonb_object_keys(e.patch))) FROM core.action_edits e WHERE e.action_id = n.id)
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'action'
   ORDER BY n.status = 'proposed' DESC, n.status = 'active' DESC, (n.attributes ->> 'order')::numeric NULLS LAST, n.name;
END $$;

-- Katalog yöneticisi: aç (etkin, herkese açık) ya da kapat. Kapatılan yeniden açılabilir.
CREATE OR REPLACE FUNCTION core.admin_action_decide(p_key text, p_action text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.admin_need('catalog');
  v_row core.nodes;
BEGIN
  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name = p_key FOR UPDATE;
  IF NOT FOUND OR p_action NOT IN ('activate', 'archive') THEN
    RAISE EXCEPTION 'islem bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_action = 'activate' THEN
    PERFORM core.action_check(v_row.name, v_row.attributes);
    PERFORM core.action_refs_check(v_row.name, v_row.attributes);
    UPDATE core.nodes SET status = 'active', visibility = 'public' WHERE id = v_row.id;
  ELSE
    UPDATE core.nodes SET status = 'archived', visibility = 'private' WHERE id = v_row.id;
  END IF;
  PERFORM core.admin_write_log(v_me, 'action.' || p_action, 'action', v_row.id, p_reason,
                               jsonb_build_object('key', p_key, 'risk', v_row.attributes ->> 'risk'));
END $$;

-- 081: katalog yöneticisi işlemin sözcüklerini, örnek cümlelerini, karttaki adını ve sayfa kurulumunun verisini düzenler.
-- Akış, risk, adım ve sonuçlar buradan değişmez. p_seen: ekranda görülen sürüm; bu arada değiştiyse N3A01.
CREATE OR REPLACE FUNCTION core.admin_action_edit(p_key text, p_patch jsonb, p_seen timestamptz, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.admin_need('catalog');
  v_row core.nodes;
  v_new jsonb;
BEGIN
  SELECT * INTO v_row FROM core.nodes WHERE owner_id IS NULL AND kind = 'action' AND name = p_key FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'islem bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_row.updated_at IS DISTINCT FROM p_seen THEN
    RAISE EXCEPTION 'islem degisti' USING ERRCODE = 'N3A01';
  END IF;
  IF jsonb_typeof(p_patch) IS DISTINCT FROM 'object' OR p_patch = '{}'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_patch) k WHERE k NOT IN ('choice', 'words', 'weak_words', 'examples', 'setup')) THEN
    RAISE EXCEPTION 'islem: bu alan duzenlenemez' USING ERRCODE = '22023';
  END IF;
  v_new := v_row.attributes || p_patch;
  PERFORM core.action_check(p_key, v_new);
  UPDATE core.nodes SET attributes = v_new WHERE id = v_row.id;
  INSERT INTO core.action_edits (action_id, patch) VALUES (v_row.id, p_patch)
  ON CONFLICT (action_id) DO UPDATE SET patch = core.action_edits.patch || EXCLUDED.patch, updated_at = now();
  PERFORM core.admin_write_log(v_me, 'action.edit', 'action', v_row.id, nullif(btrim(p_reason), ''),
                               jsonb_build_object('key', p_key, 'fields', to_jsonb(array(SELECT jsonb_object_keys(p_patch)))));
END $$;

-- Sonuç bekçisi: iş, işleminin izin verdiği bir sonuçla kapanır. İptal türündeki sonuç (Vazgeçtim) ve
-- kişinin seçemediği, yalnız sistemin yazdığı sonuç (by, 147) her işte geçerlidir. İşlemi sözlükte olmayan (eski) işlerde sınır yoktur.
CREATE OR REPLACE FUNCTION core.intent_outcome_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_state   text;
  v_allowed jsonb;
BEGIN
  SELECT CASE WHEN n.attributes ->> 'by' = 'system' THEN 'cancelled' ELSE n.attributes ->> 'state' END INTO v_state FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'outcome' AND n.name = NEW.result ->> 'outcome';
  IF v_state = 'cancelled' THEN
    RETURN NEW;
  END IF;
  SELECT n.attributes -> 'outcomes' INTO v_allowed FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'action' AND n.name = NEW.kind AND n.status = 'active';
  IF v_allowed IS NOT NULL AND NOT (v_allowed ? (NEW.result ->> 'outcome')) THEN
    RAISE EXCEPTION 'sonuc: bu islemde secilemez' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS intents_outcome_guard ON core.intents;
CREATE TRIGGER intents_outcome_guard BEFORE UPDATE OF result ON core.intents
  FOR EACH ROW WHEN (NEW.result IS DISTINCT FROM OLD.result AND NEW.result ? 'outcome')
  EXECUTE FUNCTION core.intent_outcome_guard();

REVOKE ALL ON FUNCTION core.action_words_ok(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_examples_ok(jsonb), core.action_setup_ok(jsonb), core.step_options_ok(jsonb), core.step_opens_ok(jsonb),
  core.step_bid_ok(jsonb), core.action_share_ok(jsonb), core.unit_ok(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_refs_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_propose(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_need(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.action_proposals() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_actions() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_action_decide(text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_action_edit(text, jsonb, timestamptz, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_action_edit(text, jsonb, timestamptz, text) TO n3_app;
REVOKE ALL ON FUNCTION core.intent_outcome_guard() FROM PUBLIC;
REVOKE ALL ON core.action_support FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.action_propose(text, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.action_need(text, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.action_proposals() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_actions() TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_action_decide(text, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.intent_outcome_guard() TO n3_app, n3_worker;

-- Tohum: bugün kodda olan işlemler, etkin. Değişen tanım güncellenir; yöneticinin kapattığı yeniden açılmaz.
WITH seed AS (
  SELECT a ->> 'key' AS key, (a - 'key') || coalesce(e.patch, '{}') AS attrs     -- 081: yöneticinin düzenledikleri kalır
    FROM jsonb_array_elements((:'actions'::jsonb) -> 'actions') a
    LEFT JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'action' AND n.name = a ->> 'key'
    LEFT JOIN core.action_edits e ON e.action_id = n.id
), checked AS (
  SELECT key, attrs, core.action_check(key, attrs), core.action_refs_check(key, attrs) FROM seed
), ins AS (
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  SELECT NULL, 'action', key, 'public', 'active', 'seed', attrs FROM checked
  ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE
     SET attributes = EXCLUDED.attributes, source = 'seed'
   WHERE core.nodes.status <> 'archived' AND core.nodes.attributes IS DISTINCT FROM EXCLUDED.attributes
  RETURNING 1)
SELECT count(*) AS islem_yazildi FROM ins;

COMMIT;
