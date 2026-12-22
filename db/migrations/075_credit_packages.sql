-- =============================================================================
-- 075 — Kredi paketleri ekrandan düzenlenir (055, 067 ve 069'un devamı).
--
-- Paketler kredi politikasının içindedir; ayrı bir ayar türü yoktur. Kurala isteğe bağlı "packages" eklenir:
--   "packages": [{"amount_kurus": 25000, "open": true, "notes": ["Ödeme onayıyla anında tanımlanır", …]}, …]
--   * Sıra, dizideki sıradır. Kapalı paket saklanır ama satılmaz ve gösterilmez.
--   * notes: Fiyatlar sayfasındaki açıklama maddeleri. İade ve geçerlilik süresi buraya yazılmaz; sayfa onları
--     politikanın kendisinden okur, böylece ilan edilen koşul uygulanandan farklı olamaz.
--   * Paketin tek tutarı vardır: 1 kredi = 1 TL, KDV dahil (Anayasa 7.4).
-- "packages_kurus" (055) aynı biçimde kalır ve satışta olan paketlerin tutarlarıdır; yalnız burada, "packages"tan
-- üretilir. Ödeme, bakiye ve ilan ücreti onu okumaya devam eder. "packages" yoksa eski davranış sürer.
--
-- Kural aynı: bir finans yöneticisi önerir, başka biri onaylar (055, 069). Ekran politikanın yalnız bir parçasını
-- (paketler ya da koşullar) gönderir, gerisi yürürlükteki kuraldan gelir. Başkasının öteki parçadaki bekleyen önerisi
-- sessizce silinmez: önce o karara bağlanır (N3A03).
--
-- Çalıştırma (069'dan sonra; tekrar çalıştırılabilir). 055 ya da 067 yeniden çalıştırılırsa bu dosya da çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/075_credit_packages.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Biçim
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_packages_valid(p jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE e jsonb;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'array' OR jsonb_array_length(p) NOT BETWEEN 1 AND 8 THEN
    RETURN false;
  END IF;
  FOR e IN SELECT value FROM jsonb_array_elements(p) LOOP
    IF jsonb_typeof(e) <> 'object' OR NOT e ?& ARRAY['amount_kurus', 'open', 'notes']
       OR e - ARRAY['amount_kurus', 'open', 'notes'] <> '{}'::jsonb
       OR jsonb_typeof(e -> 'amount_kurus') <> 'number' OR jsonb_typeof(e -> 'open') <> 'boolean'
       OR jsonb_typeof(e -> 'notes') <> 'array' THEN
      RETURN false;
    END IF;
    IF (e ->> 'amount_kurus')::numeric NOT BETWEEN 100 AND 10000000
       OR (e ->> 'amount_kurus')::numeric <> floor((e ->> 'amount_kurus')::numeric)
       OR jsonb_array_length(e -> 'notes') > 6
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(e -> 'notes') n
                   WHERE jsonb_typeof(n) <> 'string' OR length(btrim(n #>> '{}')) NOT BETWEEN 2 AND 80
                      OR core.has_hidden_chars(n #>> '{}')) THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN (SELECT count(*) = count(DISTINCT (x ->> 'amount_kurus')::numeric) FROM jsonb_array_elements(p) x);
END $$;

-- Satışta olan paketlerin tutarları, yöneticinin sırasıyla (hepsi kapalıysa []).
CREATE OR REPLACE FUNCTION core.credit_packages_open(p jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(jsonb_agg(e -> 'amount_kurus' ORDER BY i), '[]')
    FROM jsonb_array_elements(p) WITH ORDINALITY x(e, i) WHERE (e ->> 'open')::boolean
$$;

-- 055'teki denetim; farkı: isteğe bağlı "packages" ve onunla aynı olması gereken "packages_kurus".
CREATE OR REPLACE FUNCTION core.credit_rules_valid(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p) = 'object'
     AND NOT EXISTS (SELECT 1 FROM jsonb_object_keys(p) k WHERE k NOT IN (
           'packages', 'packages_kurus', 'max_topup_kurus', 'daily_topup_kurus', 'monthly_topup_kurus', 'max_balance_kurus',
           'refund_window_days', 'refunds_per_month', 'lot_valid_days', 'vat_rate', 'terms_version',
           'payment_ttl_minutes', 'hold_default_hours'))
     AND CASE WHEN NOT p ? 'packages' THEN true
              WHEN NOT core.credit_packages_valid(p -> 'packages') THEN false
              ELSE p -> 'packages_kurus' IS NOT DISTINCT FROM core.credit_packages_open(p -> 'packages') END
     AND jsonb_typeof(p -> 'packages_kurus') = 'array'
     AND jsonb_array_length(p -> 'packages_kurus') BETWEEN 1 AND 8
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p -> 'packages_kurus') e
                      WHERE jsonb_typeof(e) <> 'number' OR (e #>> '{}')::numeric NOT BETWEEN 100 AND 10000000
                         OR (e #>> '{}')::numeric <> floor((e #>> '{}')::numeric))
     AND (p ->> 'max_topup_kurus')::bigint BETWEEN 100 AND 100000000
     AND (p ->> 'daily_topup_kurus')::bigint >= (p ->> 'max_topup_kurus')::bigint
     AND (p ->> 'monthly_topup_kurus')::bigint >= (p ->> 'daily_topup_kurus')::bigint
     AND (p ->> 'max_balance_kurus')::bigint >= (p ->> 'max_topup_kurus')::bigint
     AND (p ->> 'refund_window_days')::int BETWEEN 0 AND 3650
     AND (p ->> 'refunds_per_month')::int BETWEEN 0 AND 100
     AND (jsonb_typeof(p -> 'lot_valid_days') = 'null' OR (p ->> 'lot_valid_days')::int BETWEEN 30 AND 3650)
     AND (p ->> 'vat_rate')::numeric >= 0 AND (p ->> 'vat_rate')::numeric < 1
     AND length(coalesce(p ->> 'terms_version', '')) BETWEEN 1 AND 40
     AND (p ->> 'payment_ttl_minutes')::int BETWEEN 5 AND 1440
     AND (p ->> 'hold_default_hours')::int BETWEEN 1 AND 2160
$$;

-- ---------------------------------------------------------------------------
-- 2. Öneri: politikanın bir parçası (paketler ya da koşullar)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_credit_policy_part(p_part jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.admin_need('finance');
  v_pack  boolean := p_part ? 'packages';
  n       core.nodes%ROWTYPE;
  v_rules jsonb;
  v_log   jsonb := p_part;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  -- Tek parça: ya yalnız "packages" ya da paket dışındaki koşullar. "packages_kurus" elle verilmez.
  IF jsonb_typeof(p_part) IS DISTINCT FROM 'object' OR p_part = '{}'::jsonb OR p_part ? 'packages_kurus'
     OR (v_pack AND p_part - 'packages' <> '{}'::jsonb) THEN
    RAISE EXCEPTION 'gecersiz kredi politikasi' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'politika yok' USING ERRCODE = 'P0002';
  END IF;
  v_rules := n.attributes -> 'rules';
  IF n.attributes ? 'pending' THEN
    IF (n.attributes #>> '{pending,by}')::uuid = v_me THEN
      v_rules := n.attributes #> '{pending,rules}';        -- kendi önerimin öteki parçası da kalır
    ELSIF EXISTS (SELECT 1 FROM jsonb_object_keys((n.attributes #> '{pending,rules}') || v_rules) k
                   WHERE (k IN ('packages', 'packages_kurus')) <> v_pack
                     AND n.attributes #> ARRAY['pending', 'rules', k] IS DISTINCT FROM v_rules -> k) THEN
      RAISE EXCEPTION 'once bekleyen oneri karara baglanmali' USING ERRCODE = 'N3A03';
    END IF;
  END IF;
  v_rules := v_rules || p_part;
  IF v_pack THEN
    IF NOT coalesce(core.credit_packages_valid(p_part -> 'packages'), false) THEN
      RAISE EXCEPTION 'gecersiz kredi paketi' USING ERRCODE = '22023';
    END IF;
    v_rules := jsonb_set(v_rules, '{packages_kurus}', core.credit_packages_open(p_part -> 'packages'));
  END IF;
  IF NOT coalesce(core.credit_rules_valid(v_rules), false) THEN
    RAISE EXCEPTION 'gecersiz kredi politikasi' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements_text(v_rules -> 'packages_kurus') k
              WHERE k::bigint > (v_rules ->> 'max_topup_kurus')::bigint) THEN
    RAISE EXCEPTION 'paket tek yukleme sinirini asiyor' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rules', v_rules, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE id = n.id;
  -- İz satırı 4 KB ile sınırlı: uzun açıklamalar sığmazsa özeti yazılır; tutar, sıra ve durum her zaman yazılır.
  IF v_pack AND pg_column_size(p_part) > 3500 THEN
    SELECT jsonb_build_object('packages', jsonb_agg(e || jsonb_build_object('notes', 'md5:' || md5(e ->> 'notes')) ORDER BY i))
      INTO v_log FROM jsonb_array_elements(p_part -> 'packages') WITH ORDINALITY x(e, i);
  END IF;
  PERFORM core.admin_write_log(v_me, CASE WHEN v_pack THEN 'credit_packages.propose' ELSE 'credit_policy.propose' END,
                               'credit_policy', n.id, btrim(p_reason), v_log);
END $$;

-- ---------------------------------------------------------------------------
-- 3. Okuma: herkese açık teklif (067) + satıştaki paketlerin açıklamaları ("packages" yazılmamışsa NULL)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_offer() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH r AS (SELECT core.credit_rules() AS v)
  SELECT jsonb_build_object(
    'topup_open',         r.v IS NOT NULL,
    'packages_kurus',     CASE WHEN r.v IS NULL THEN '[]'::jsonb ELSE coalesce(r.v -> 'packages_kurus', '[]') END,
    'packages',           (SELECT jsonb_agg(e - 'open' ORDER BY i) FROM jsonb_array_elements(r.v -> 'packages') WITH ORDINALITY x(e, i)
                            WHERE (e ->> 'open')::boolean),
    'max_topup_kurus',    (r.v ->> 'max_topup_kurus')::bigint,
    'max_balance_kurus',  (r.v ->> 'max_balance_kurus')::bigint,
    'refund_window_days', (r.v ->> 'refund_window_days')::int,
    'refunds_per_month',  (r.v ->> 'refunds_per_month')::int,
    'lot_valid_days',     (r.v ->> 'lot_valid_days')::int,
    'vat_rate',           (r.v ->> 'vat_rate')::numeric,
    'payment_ttl_minutes', (r.v ->> 'payment_ttl_minutes')::int,
    'terms_version',      r.v ->> 'terms_version')
  FROM r
$$;

REVOKE ALL ON FUNCTION core.credit_packages_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_packages_open(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_rules_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_credit_policy_part(jsonb, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_credit_policy_part(jsonb, text) TO n3_app;
REVOKE ALL ON FUNCTION core.credit_offer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.credit_offer() TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
