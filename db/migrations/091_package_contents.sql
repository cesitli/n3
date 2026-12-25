-- =============================================================================
-- 091 — Paketin kendisi: ad, tanıtım, etiket, satış tarihi, kime, alım sınırı ve yayın hakları
--       (075, 077 ve 090'ın devamı; Anayasa 7.15 ve 7.17).
--
-- "packages" öğesine isteğe bağlı alanlar eklenir; hiçbiri yazılmazsa paket eskisi gibi çalışır:
--   name, intro, badge       görünen ad (2-40), kısa tanıtım (2-120), etiket (2-24)
--   highlight                öne çıkarılır (yalnız true yazılır)
--   hidden                   listelerde görünmez, yalnız bağlantısıyla (/kredim?paket=<kuruş>) alınır
--   from, until              satışın ilk ve son günü (YYYY-AA-GG, Türkiye saati, ikisi de dahil)
--   for                      ["person"] ya da ["org"]: hangi aktör alabilir; yoksa herkes
--   limit                    hesap başına en çok kaç kez (1-100); "from" varsa o günden sonraki alımlar sayılır
--   stock                    toplam satış adedi (1-100000); "from" varsa o günden sonraki satışlar sayılır
--   first                    yalnız daha önce kredi yüklememiş hesaba
--   rights, rights_days      [{"price_key", "count"}]: pakette gelen haklar (ilan, sayfa, form, sponsorlu gün) ve geçerlilik günü
-- Hangi ücretin hakkı olabileceği koddan değil işlem kayıtlarından gelir: `price` taşıyan bir adım varsa, ya da fiyat
-- sözlüğünde `unit` yazılıysa olur.
--
--   * Satış koşulları sipariş açılırken çekirdekte denetlenir (N3K08); ekran yalnız gösterir.
--   * Sipariş, pakette söz verileni taşır (core.payments.package). Paket sonra değişse de söz verilen hak gelir.
--   * Hak core.fee_grants'a yazılır (yalnız eklenir), core.fee_waive ile kullanılır: önce herkese verilen ücretsiz hak
--     (090), sonra paketin hakkı, sonra kredi. Sponsorlu günde core.sponsor_buy önce hakkı kullanır, kalan günü krediden alır.
--   * İade: kullanılmış hakların bedeli (kullanıldığı günkü fiyat) iadeden düşülür, kalan haklar iptal olur. İade
--     yapılamazsa ikisi de geri yazılır. Böylece hakları kullanıp paranın tamamını geri almak mümkün değildir.
--
-- Çalıştırma (depo klasöründen, 090'dan sonra; tekrar çalıştırılabilir). 055, 070, 075, 077 ya da 090 yeniden çalıştırılırsa
-- bu da çalıştırılmalı:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/091_package_contents.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set credit `cat db/seed/credit.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Kayıtlar
-- ---------------------------------------------------------------------------
ALTER TABLE core.payments ADD COLUMN IF NOT EXISTS package jsonb;

CREATE TABLE IF NOT EXISTS core.fee_grants (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id),              -- hesap (kişi ya da kurum)
  payment_id uuid NOT NULL REFERENCES core.payments(id),
  price_key  text NOT NULL CHECK (price_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  qty        integer NOT NULL CHECK (qty <> 0),                    -- verilen hak; iptal eksi, iptalin geri alınması artı
  ref_id     uuid REFERENCES core.fee_grants(id),                  -- iptal ve geri alma satırında: hangi hak
  op_id      uuid,                                                 -- iptal satırında: iade işlemi
  expires_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ref_id IS NOT NULL OR qty > 0)
);
CREATE INDEX IF NOT EXISTS fee_grants_owner_idx ON core.fee_grants (owner_id, price_key);
CREATE INDEX IF NOT EXISTS fee_grants_ref_idx ON core.fee_grants (ref_id) WHERE ref_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS fee_grants_once ON core.fee_grants (payment_id, price_key) WHERE ref_id IS NULL;
DROP TRIGGER IF EXISTS fee_grants_append_only ON core.fee_grants;
CREATE TRIGGER fee_grants_append_only BEFORE UPDATE OR DELETE ON core.fee_grants
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
ALTER TABLE core.fee_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.fee_grants FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS fee_grants_select ON core.fee_grants;
CREATE POLICY fee_grants_select ON core.fee_grants FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.fee_grants FROM n3_app, n3_worker;
GRANT SELECT ON core.fee_grants TO n3_app, n3_worker;

ALTER TABLE core.fee_waivers ADD COLUMN IF NOT EXISTS grant_id uuid REFERENCES core.fee_grants(id);   -- boş: 090'ın ücretsiz hakkı
CREATE INDEX IF NOT EXISTS fee_waivers_grant_idx ON core.fee_waivers (grant_id) WHERE grant_id IS NOT NULL;

ALTER TABLE core.sponsorships ADD COLUMN IF NOT EXISTS free_days integer NOT NULL DEFAULT 0;   -- paket hakkından gelen gün

-- Hakkın adı (ör. "ilan yayını") fiyat sözlüğündedir
UPDATE core.nodes n SET attributes = n.attributes || jsonb_build_object('unit', p.value -> 'unit')
  FROM jsonb_each(:'credit'::jsonb -> 'prices') p
 WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p.key AND jsonb_typeof(p.value -> 'unit') = 'string'
   AND n.attributes -> 'unit' IS DISTINCT FROM p.value -> 'unit';

-- Pakete hakkı konabilen kalemler ve adları: {"listing_fee": "ilan yayını", ...}
CREATE OR REPLACE FUNCTION core.fee_right_units() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(jsonb_object_agg(n.name, coalesce(n.attributes ->> 'unit', n.attributes ->> 'label', n.name)), '{}')
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.status IN ('proposed', 'active')
     AND (n.attributes ? 'unit'
          OR EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.status = 'active'
                        AND a.attributes -> 'steps' @> jsonb_build_array(jsonb_build_object('price', n.name))))
$$;

-- ---------------------------------------------------------------------------
-- 2. Paket biçimi (077'deki denetim; farkı yeni alanlar)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_package_extra_valid(e jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  k   text;
  mx  integer;
  r   jsonb;
BEGIN
  FOR k, mx IN VALUES ('name', 40), ('intro', 120), ('badge', 24) LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'string' OR length(btrim(e ->> k)) NOT BETWEEN 2 AND mx OR core.has_hidden_chars(e ->> k)) THEN
      RETURN false;
    END IF;
  END LOOP;
  FOREACH k IN ARRAY ARRAY['highlight', 'hidden', 'first'] LOOP
    IF e ? k AND e -> k <> 'true'::jsonb THEN
      RETURN false;
    END IF;
  END LOOP;
  FOREACH k IN ARRAY ARRAY['from', 'until'] LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'string' OR e ->> k !~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}$') THEN
      RETURN false;
    END IF;
    PERFORM (e ->> k)::date;
  END LOOP;
  IF (e ->> 'until')::date < (e ->> 'from')::date THEN
    RETURN false;
  END IF;
  IF e ? 'for' AND e -> 'for' NOT IN ('["person"]', '["org"]') THEN
    RETURN false;
  END IF;
  FOR k, mx IN VALUES ('limit', 100), ('stock', 100000), ('rights_days', 3650) LOOP
    IF e ? k AND (jsonb_typeof(e -> k) <> 'number' OR (e ->> k)::numeric NOT BETWEEN 1 AND mx OR (e ->> k)::numeric % 1 <> 0) THEN
      RETURN false;
    END IF;
  END LOOP;
  IF NOT e ? 'rights' THEN
    RETURN NOT e ? 'rights_days';
  END IF;
  IF jsonb_typeof(e -> 'rights') <> 'array' OR jsonb_array_length(e -> 'rights') NOT BETWEEN 1 AND 8 THEN
    RETURN false;
  END IF;
  FOR r IN SELECT value FROM jsonb_array_elements(e -> 'rights') LOOP
    IF jsonb_typeof(r) <> 'object' OR r - ARRAY['price_key', 'count'] <> '{}'::jsonb
       OR coalesce(r ->> 'price_key', '') !~ '^[a-z][a-z0-9_]{1,39}$' OR jsonb_typeof(r -> 'count') IS DISTINCT FROM 'number' THEN
      RETURN false;
    END IF;
    IF (r ->> 'count')::numeric NOT BETWEEN 1 AND 1000 OR (r ->> 'count')::numeric % 1 <> 0 THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN (SELECT count(*) = count(DISTINCT x ->> 'price_key') FROM jsonb_array_elements(e -> 'rights') x);
EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
  RETURN false;
END $$;

CREATE OR REPLACE FUNCTION core.credit_packages_valid(p jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE e jsonb;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'array' OR jsonb_array_length(p) NOT BETWEEN 1 AND 8 THEN
    RETURN false;
  END IF;
  FOR e IN SELECT value FROM jsonb_array_elements(p) LOOP
    IF jsonb_typeof(e) <> 'object' OR NOT e ?& ARRAY['amount_kurus', 'open', 'notes']
       OR e - ARRAY['amount_kurus', 'open', 'notes', 'bonus_kurus', 'name', 'intro', 'badge', 'from', 'until', 'for', 'limit', 'rights', 'rights_days',
                 'highlight', 'hidden', 'stock', 'first'] <> '{}'::jsonb
       OR NOT coalesce(core.credit_package_extra_valid(e), false)
       OR jsonb_typeof(e -> 'amount_kurus') <> 'number' OR jsonb_typeof(e -> 'open') <> 'boolean'
       OR jsonb_typeof(e -> 'notes') <> 'array' THEN
      RETURN false;
    END IF;
    IF (e ->> 'amount_kurus')::numeric NOT BETWEEN 100 AND 10000000
       OR (e ->> 'amount_kurus')::numeric <> floor((e ->> 'amount_kurus')::numeric)
       OR jsonb_array_length(e -> 'notes') > 6
       OR (e ? 'bonus_kurus' AND NOT coalesce(core.credit_bonus_valid(e -> 'bonus_kurus', (e ->> 'amount_kurus')::int), false))
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(e -> 'notes') n
                   WHERE jsonb_typeof(n) <> 'string' OR length(btrim(n #>> '{}')) NOT BETWEEN 2 AND 80
                      OR core.has_hidden_chars(n #>> '{}')) THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN (SELECT count(*) = count(DISTINCT (x ->> 'amount_kurus')::numeric) FROM jsonb_array_elements(p) x);
END $$;

-- Öneri: 075'teki işlev; ek denetim: hak yalnız bir işlemin ücretli adımındaki kalem için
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
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(p_part -> 'packages') e, jsonb_array_elements(coalesce(e -> 'rights', '[]')) r
                WHERE NOT core.fee_right_units() ? (r ->> 'price_key')) THEN
      RAISE EXCEPTION 'bu kalemin hakki pakete konamaz' USING ERRCODE = '22023';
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
    SELECT jsonb_build_object('packages', jsonb_agg((e - 'intro') || jsonb_build_object('notes', 'md5:' || md5((e ->> 'notes') || coalesce(e ->> 'intro', ''))) ORDER BY i))
      INTO v_log FROM jsonb_array_elements(p_part -> 'packages') WITH ORDINALITY x(e, i);
    IF pg_column_size(v_log) > 3500 THEN
      SELECT jsonb_build_object('packages', jsonb_agg(jsonb_build_object('amount_kurus', e -> 'amount_kurus', 'open', e -> 'open',
                                                                         'bonus_kurus', e -> 'bonus_kurus', 'hepsi', 'md5:' || md5(e::text)) ORDER BY i))
        INTO v_log FROM jsonb_array_elements(p_part -> 'packages') WITH ORDINALITY x(e, i);
    END IF;
  END IF;
  PERFORM core.admin_write_log(v_me, CASE WHEN v_pack THEN 'credit_packages.propose' ELSE 'credit_policy.propose' END,
                               'credit_policy', n.id, btrim(p_reason), v_log);
END $$;

-- ---------------------------------------------------------------------------
-- 3. Satış koşulları
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_package_in_dates(e jsonb) RETURNS boolean
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT (now() AT TIME ZONE 'Europe/Istanbul')::date BETWEEN coalesce((e ->> 'from')::date, '-infinity') AND coalesce((e ->> 'until')::date, 'infinity')
$$;

-- Paketin satıldığı adet: bekleyen (süresi geçmemiş) siparişler de sayılır, iade edilen satış adedi geri açmaz.
CREATE OR REPLACE FUNCTION core.credit_package_left(e jsonb) RETURNS integer
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT greatest(0, (e ->> 'stock')::int - count(*)::int) FROM core.payments
   WHERE purpose = 'topup' AND amount_kurus = (e ->> 'amount_kurus')::int
     AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now()))
     AND created_at >= coalesce((e ->> 'from')::date::timestamp AT TIME ZONE 'Europe/Istanbul', '-infinity')
$$;

-- Bu hesap paketi neden alamaz? Alabiliyorsa NULL.
CREATE OR REPLACE FUNCTION core.credit_package_block(p_owner uuid, e jsonb) RETURNS text
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n    integer;
  v_open integer;
BEGIN
  IF e IS NULL THEN
    RETURN NULL;                       -- "packages" yazılmamış politika (075 öncesi)
  END IF;
  IF NOT core.credit_package_in_dates(e) THEN
    RETURN 'paket su an satista degil';
  END IF;
  IF e ? 'for' AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_owner AND e -> 'for' ? kind) THEN
    RETURN 'paket bu hesap turune kapali';
  END IF;
  IF e ? 'first' AND EXISTS (SELECT 1 FROM core.payments WHERE owner_id = p_owner AND purpose = 'topup'
                                AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now()))) THEN
    RETURN 'paket yalniz ilk yuklemede alinir';
  END IF;
  IF e ? 'stock' AND core.credit_package_left(e) = 0 THEN
    RETURN 'paket tukendi';
  END IF;
  IF e ? 'limit' THEN
    -- İade edilen alım da sayılır: hakları kullanıp iade alarak sınır aşılmaz
    SELECT count(*) FILTER (WHERE status IN ('succeeded', 'review')), count(*) FILTER (WHERE status = 'created' AND expires_at > now())
      INTO v_n, v_open FROM core.payments
     WHERE owner_id = p_owner AND purpose = 'topup' AND amount_kurus = (e ->> 'amount_kurus')::int
       AND created_at >= coalesce((e ->> 'from')::date::timestamp AT TIME ZONE 'Europe/Istanbul', '-infinity');
    IF v_n >= (e ->> 'limit')::int THEN
      RETURN 'paket alim siniri doldu';
    ELSIF v_n + v_open >= (e ->> 'limit')::int THEN
      RETURN 'paket icin bekleyen odeme var';
    END IF;
  END IF;
  RETURN NULL;
END $$;

-- Satıştaki paketler, bu hesap için alınabilir mi bilgisiyle (Kredim): [{amount_kurus, block}]
CREATE OR REPLACE FUNCTION core.credit_package_blocks() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(jsonb_object_agg(e ->> 'amount_kurus', b), '{}')
    FROM jsonb_array_elements(core.credit_rules() -> 'packages') e, LATERAL (SELECT core.credit_package_block(core.current_owner(), e) AS b) x
   WHERE b IS NOT NULL
$$;

-- 077'deki tetikleyici; farkı: satış koşulları denetlenir ve paketin içeriği siparişe yazılır
CREATE OR REPLACE FUNCTION core.payments_bonus_set() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_rules jsonb := core.credit_rules();
  v_pack  jsonb;
  v_block text;
BEGIN
  NEW.bonus_kurus := 0;
  NEW.package := NULL;
  IF NEW.purpose = 'topup' THEN
    SELECT e INTO v_pack FROM jsonb_array_elements(v_rules -> 'packages') e
     WHERE (e ->> 'open')::boolean AND (e ->> 'amount_kurus')::int = NEW.amount_kurus;
    IF v_pack ? 'stock' THEN           -- son adedi iki hesap aynı anda almasın
      PERFORM pg_advisory_xact_lock(hashtext('credit_package'), NEW.amount_kurus);
    END IF;
    v_block := core.credit_package_block(NEW.owner_id, v_pack);
    IF v_block IS NOT NULL THEN
      RAISE EXCEPTION '%', v_block USING ERRCODE = 'N3K08';
    END IF;
    NEW.bonus_kurus := coalesce((v_pack ->> 'bonus_kurus')::int, 0);
    NEW.package := nullif(jsonb_strip_nulls(jsonb_build_object('name', v_pack -> 'name', 'rights', v_pack -> 'rights',
                                                               'rights_days', v_pack -> 'rights_days')), '{}');
  END IF;
  -- Hesaptaki en çok kredi sınırı hediyeyi de sayar (payment_start yalnız ödenen tutarı sayar).
  IF NEW.bonus_kurus > 0 AND core.credit_available(NEW.owner_id) + NEW.amount_kurus + NEW.bonus_kurus
       + (SELECT coalesce(sum(amount_kurus + bonus_kurus), 0) FROM core.payments
           WHERE owner_id = NEW.owner_id AND status = 'created' AND expires_at > now())
     > (v_rules ->> 'max_balance_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  RETURN NEW;
END $$;

-- 075'teki teklif; farkları: günü gelmemiş ya da geçmiş paket gösterilmez, kalan adet (left) ve hak adları (right_units) gelir
CREATE OR REPLACE FUNCTION core.credit_offer() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH r AS (SELECT core.credit_rules() AS v)
  SELECT jsonb_build_object(
    'topup_open',         r.v IS NOT NULL,
    'packages_kurus',     CASE WHEN r.v IS NULL THEN '[]'::jsonb ELSE coalesce((
                              SELECT jsonb_agg(k ORDER BY i) FROM jsonb_array_elements(r.v -> 'packages_kurus') WITH ORDINALITY y(k, i)
                               WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(r.v -> 'packages') e
                                                  WHERE e -> 'amount_kurus' = k AND NOT core.credit_package_in_dates(e))), '[]') END,
    'packages',           (SELECT jsonb_agg((e - 'open') || CASE WHEN e ? 'stock' THEN jsonb_build_object('left', core.credit_package_left(e)) ELSE '{}' END
                                              ORDER BY i) FROM jsonb_array_elements(r.v -> 'packages') WITH ORDINALITY x(e, i)
                            WHERE (e ->> 'open')::boolean AND core.credit_package_in_dates(e)),
    'max_topup_kurus',    (r.v ->> 'max_topup_kurus')::bigint,
    'max_balance_kurus',  (r.v ->> 'max_balance_kurus')::bigint,
    'refund_window_days', (r.v ->> 'refund_window_days')::int,
    'refunds_per_month',  (r.v ->> 'refunds_per_month')::int,
    'lot_valid_days',     (r.v ->> 'lot_valid_days')::int,
    'vat_rate',           (r.v ->> 'vat_rate')::numeric,
    'payment_ttl_minutes', (r.v ->> 'payment_ttl_minutes')::int,
    'terms_version',      r.v ->> 'terms_version',
    'right_units',        core.fee_right_units())
  FROM r
$$;

-- ---------------------------------------------------------------------------
-- 4. Hak: ödeme geçerli olunca yazılır, yayında kullanılır
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payments_rights_give() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  INSERT INTO core.fee_grants (owner_id, payment_id, price_key, qty, expires_at)
  SELECT NEW.owner_id, NEW.id, r ->> 'price_key', (r ->> 'count')::int, now() + make_interval(days => (NEW.package ->> 'rights_days')::int)
    FROM jsonb_array_elements(NEW.package -> 'rights') r;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS payments_rights_give ON core.payments;
CREATE TRIGGER payments_rights_give AFTER UPDATE OF status ON core.payments
  FOR EACH ROW WHEN (NEW.status = 'succeeded' AND OLD.status IS DISTINCT FROM 'succeeded' AND NEW.package ? 'rights')
  EXECUTE FUNCTION core.payments_rights_give();

-- İç: hesabın paket hakları. kalan = verilen - iptal - kullanılan (süresi geçmiş olan da döner)
CREATE OR REPLACE FUNCTION core.fee_grants_left(p_owner uuid)
RETURNS TABLE (grant_id uuid, payment_id uuid, price_key text, total integer, kalan integer, expires_at timestamptz, created_at timestamptz)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT g.id, g.payment_id, g.price_key, g.qty,
         (g.qty + coalesce((SELECT sum(c.qty) FROM core.fee_grants c WHERE c.ref_id = g.id), 0)
                - (SELECT count(*) FROM core.fee_waivers w WHERE w.grant_id = g.id))::int, g.expires_at, g.created_at
    FROM core.fee_grants g WHERE g.owner_id = p_owner AND g.ref_id IS NULL
$$;

-- Kendi kullanılabilir paket haklarım
CREATE OR REPLACE FUNCTION core.fee_rights()
RETURNS TABLE (payment_id uuid, price_key text, unit text, package text, total integer, kalan integer, expires_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT g.payment_id, g.price_key, coalesce(core.fee_right_units() ->> g.price_key, g.price_key), p.package ->> 'name', g.total, g.kalan, g.expires_at
    FROM core.fee_grants_left(core.current_owner()) g JOIN core.payments p ON p.id = g.payment_id
   WHERE g.kalan > 0 AND (g.expires_at IS NULL OR g.expires_at > now())
   ORDER BY g.expires_at NULLS LAST, g.created_at, g.grant_id
$$;

-- Bu ödemenin kullanılmış haklarının bedeli (kuruş, kullanıldığı günkü fiyat). Yalnız hesabın kendi ödemesi.
CREATE OR REPLACE FUNCTION core.fee_rights_used(p_payment uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(sum(w.amount_kurus), 0)::bigint FROM core.fee_waivers w JOIN core.fee_grants g ON g.id = w.grant_id
   WHERE g.payment_id = p_payment AND g.owner_id = core.current_owner()
$$;

-- 090'daki işlev; farkı: ücretsiz hak bitince paketin hakkı
CREATE OR REPLACE FUNCTION core.fee_waive(p_key text, p_intent uuid, p_days integer, p_basis jsonb DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_free integer;
  v_used integer;
  v_grant uuid;
  p      record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 0 AND 3650 THEN
    RAISE EXCEPTION 'gecersiz sure' USING ERRCODE = '22023';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'ucretsiz hak icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT * INTO p FROM core.credit_price_calc(p_key, p_basis);
  SELECT (attributes #>> '{rule,free_first}')::int INTO v_free
    FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status = 'active';
  SELECT count(*) INTO v_used FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key AND grant_id IS NULL;
  IF EXISTS (SELECT 1 FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key AND intent_id = p_intent
                AND created_at + make_interval(days => p_days) > now()) THEN
    RETURN v_used;
  END IF;
  IF v_used >= coalesce(v_free, 0) THEN
    -- Herkese verilen ücretsiz hak bitti: satın alınan paketlerdeki hak (önce süresi en yakın olan)
    SELECT g.grant_id, g.total - g.kalan INTO v_grant, v_used FROM core.fee_grants_left(v_me) g
     WHERE g.price_key = p_key AND g.kalan > 0 AND (g.expires_at IS NULL OR g.expires_at > now())
     ORDER BY g.expires_at NULLS LAST, g.created_at, g.grant_id LIMIT 1;
    IF NOT FOUND THEN
      RETURN NULL;
    END IF;
  END IF;
  INSERT INTO core.fee_waivers (owner_id, actor_id, price_key, price_version, amount_kurus, intent_id, grant_id)
  VALUES (v_me, coalesce(core.current_actor(), v_me), p_key, p.version, p.amount_kurus, p_intent, v_grant);
  RETURN v_used + 1;
END $$;

-- 070'teki satın alma; farkı: önce paketin sponsorlu gün hakkı kullanılır. p_expected_free: ekranda gösterilen hak günü;
-- o arada değiştiyse alınmaz (kullanıcı görmediği tutarı ödemez).
DROP FUNCTION IF EXISTS core.sponsor_buy(uuid, integer, integer, text);
CREATE OR REPLACE FUNCTION core.sponsor_buy(p_listing uuid, p_days integer, p_expected_day_kurus integer, p_key text,
                                            p_expected_free integer DEFAULT 0)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_id    uuid;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_start date;
  v_free  integer;
  v_grant uuid;
  d       integer;
  p       record;
BEGIN
  IF v_me IS NULL THEN RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000'; END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 1 AND 30 OR p_key IS NULL OR length(p_key) NOT BETWEEN 8 AND 100 THEN
    RAISE EXCEPTION 'gecersiz satin alma' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT s.id INTO v_id FROM core.sponsorships s WHERE s.owner_id = v_me AND s.idem_key = p_key;
  IF FOUND THEN RETURN v_id; END IF;
  PERFORM 1 FROM core.nodes n
   WHERE n.id = p_listing AND n.owner_id = v_me AND n.kind = 'listing' AND n.visibility = 'public'
     AND n.status = 'active' AND NOT n.attributes ? 'unlisted'
     AND (n.attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'yalniz yayindaki kendi kaydin icin alinir' USING ERRCODE = '22023';
  END IF;
  SELECT greatest(v_today, coalesce(max(s.ends_on) + 1, v_today)) INTO v_start
    FROM core.sponsorships s WHERE s.listing_id = p_listing AND s.ends_on >= v_today;
  IF v_start > v_today + 60 THEN
    RAISE EXCEPTION 'en fazla iki ay ilerisi alinir' USING ERRCODE = '22023';
  END IF;
  SELECT least(p_days, coalesce(sum(r.kalan), 0))::int INTO v_free FROM core.fee_rights() r WHERE r.price_key = 'sponsored_slot_day';
  IF v_free > 0 THEN
    IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
      RAISE EXCEPTION 'hak icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
    END IF;
    SELECT * INTO p FROM core.credit_price_calc('sponsored_slot_day', core.sponsor_basis(p_listing));
    IF p.amount_kurus IS DISTINCT FROM p_expected_day_kurus THEN
      RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
    END IF;
  END IF;
  IF v_free <> coalesce(p_expected_free, 0) THEN
    RAISE EXCEPTION 'kalan hak degisti' USING ERRCODE = 'N3K04';
  END IF;
  INSERT INTO core.sponsorships (owner_id, listing_id, starts_on, ends_on, days, day_kurus, idem_key, free_days)
  VALUES (v_me, p_listing, v_start, v_start + p_days - 1, p_days, p_expected_day_kurus, p_key, v_free)
  RETURNING id INTO v_id;
  FOR d IN 1 .. p_days LOOP
    IF d <= v_free THEN
      SELECT g.grant_id INTO v_grant FROM core.fee_grants_left(v_me) g
       WHERE g.price_key = 'sponsored_slot_day' AND g.kalan > 0 AND (g.expires_at IS NULL OR g.expires_at > now())
       ORDER BY g.expires_at NULLS LAST, g.created_at, g.grant_id LIMIT 1;
      INSERT INTO core.fee_waivers (owner_id, actor_id, price_key, price_version, amount_kurus, intent_id, grant_id)
      VALUES (v_me, coalesce(core.current_actor(), v_me), 'sponsored_slot_day', p.version, p.amount_kurus, v_id, v_grant);
    ELSE
      PERFORM core.credit_charge('sponsored_slot_day', p_expected_day_kurus, 'sponsorship', v_id,
                                 'sponsor:' || p_key || ':' || d, 'spend', NULL, core.sponsor_basis(p_listing));
    END IF;
  END LOOP;
  RETURN v_id;
END $$;

-- Yönetim ekranı: paketin (tutarıyla) satışı ve hak kullanımı. {"25000": {sold, paid_kurus, refunded_kurus, waiting, rights, rights_used}}
CREATE OR REPLACE FUNCTION core.admin_package_stats() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('finance');
  RETURN (
    SELECT coalesce(jsonb_object_agg(x.amount_kurus, to_jsonb(x) - 'amount_kurus'), '{}') FROM (
      SELECT p.amount_kurus, count(*) FILTER (WHERE p.status = 'succeeded') AS sold,
             coalesce(sum(p.amount_kurus) FILTER (WHERE p.status = 'succeeded'), 0) AS paid_kurus,
             coalesce(sum(p.refunded_kurus), 0) AS refunded_kurus,
             count(*) FILTER (WHERE p.status = 'created' AND p.expires_at > now()) AS waiting,
             coalesce(sum(g.given), 0) AS rights, coalesce(sum(g.used), 0) AS rights_used
        FROM core.payments p
        LEFT JOIN LATERAL (SELECT sum(f.qty) AS given, sum((SELECT count(*) FROM core.fee_waivers w WHERE w.grant_id = f.id)) AS used
                             FROM core.fee_grants f WHERE f.payment_id = p.id AND f.ref_id IS NULL) g ON true
       WHERE p.purpose = 'topup' GROUP BY p.amount_kurus) x);
END $$;

-- ---------------------------------------------------------------------------
-- 5. İade (077'deki işlevler; farkları yalnız paket hakları)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.card_refund_request(p_lot uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_actor  uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules  jsonb := core.credit_rules();
  v_month  timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_left   bigint;
  v_used   bigint;
  v_op     uuid := uuidv7();
  t        core.credit_ledger%ROWTYPE;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT * INTO t FROM core.credit_ledger WHERE id = p_lot AND owner_id = v_me AND entry_kind = 'topup';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'parti bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF t.created_at + make_interval(days => coalesce((v_rules ->> 'refund_window_days')::int, 0)) < now() THEN
    RAISE EXCEPTION 'iade suresi gecti' USING ERRCODE = 'N3K06';
  END IF;
  IF (SELECT count(DISTINCT op_id) FROM core.credit_ledger
       WHERE owner_id = v_me AND entry_kind = 'card_refund' AND created_at >= v_month)
     >= coalesce((v_rules ->> 'refunds_per_month')::int, 0) THEN
    RAISE EXCEPTION 'aylik iade siniri doldu' USING ERRCODE = 'N3K06';
  END IF;
  PERFORM core.credit_release_expired_for(v_me);
  SELECT sum(amount_kurus) INTO v_left FROM core.credit_ledger WHERE lot_id = p_lot;
  IF v_left <= 0 THEN
    RAISE EXCEPTION 'iade edilecek kredi yok' USING ERRCODE = 'N3K01';
  END IF;
  -- Kullanılmış paket haklarının bedeli iadeden düşülür (kullanıldığı günkü fiyat); kalan haklar iptal olur.
  v_used := core.fee_rights_used(t.payment_id);
  IF v_used >= v_left THEN
    RAISE EXCEPTION 'kullanilan haklarin bedeli kalan krediden az degil' USING ERRCODE = 'N3K08';
  END IF;
  IF v_used > 0 THEN
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, ref_op_id, reason)
    VALUES (v_me, uuidv7(), p_lot, 'adjust', -v_used::int, v_actor, v_op, 'iade edilen paketin kullanılmış yayın hakları');
    v_left := v_left - v_used;
  END IF;
  INSERT INTO core.fee_grants (owner_id, payment_id, price_key, qty, ref_id, op_id)
  SELECT v_me, t.payment_id, r.price_key, -r.kalan, r.grant_id, v_op FROM core.fee_grants_left(v_me) r
   WHERE r.payment_id = t.payment_id AND r.kalan > 0;
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id, idem_key)
  VALUES (v_me, v_op, p_lot, 'card_refund', -v_left::int, v_actor, t.payment_id, 'card_refund:' || v_op::text);
  -- Paranın iadesiyle aynı yüklemenin kalan hediyesi iptal olur (payment_id yazılmaz: para hareketi değildir).
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, ref_op_id, reason)
  SELECT v_me, uuidv7(), b.lot_id, 'adjust', -s.kalan::int, v_actor, v_op, 'iade edilen yüklemenin hediye kredisi'
    FROM core.credit_ledger b JOIN LATERAL (SELECT sum(l.amount_kurus) AS kalan FROM core.credit_ledger l WHERE l.lot_id = b.lot_id) s ON true
   WHERE b.payment_id = t.payment_id AND b.entry_kind = 'bonus' AND s.kalan > 0;
  UPDATE core.payments SET refunded_kurus = refunded_kurus + v_left::int WHERE id = t.payment_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (v_me, 'psp_refund', jsonb_build_object('payment_id', t.payment_id, 'op_id', v_op, 'amount_kurus', v_left));
  RETURN v_op;
END $$;

CREATE OR REPLACE FUNCTION core.card_refund_settle(p_op uuid, p_ok boolean, p_psp_ref text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r core.credit_ledger%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.credit_ledger WHERE op_id = p_op AND entry_kind = 'card_refund';
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  PERFORM core.credit_lock(r.owner_id);
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = r.owner_id AND channel = 'credit'
                AND external_ref_id = 'card_refund:' || p_op::text) THEN
    RETURN 'duplicate';
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, ref_op_id, reason)
    VALUES (r.owner_id, uuidv7(), r.lot_id, 'adjust', -r.amount_kurus, r.payment_id, p_op, 'iade yapılamadı');
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, ref_op_id, reason)
    SELECT l.owner_id, uuidv7(), l.lot_id, 'adjust', -l.amount_kurus, p_op, 'iade yapılamadı, kesinti geri yazıldı'
      FROM core.credit_ledger l JOIN core.credit_ledger b ON b.id = l.lot_id AND b.entry_kind IN ('bonus', 'topup')
     WHERE l.ref_op_id = p_op AND l.entry_kind = 'adjust' AND l.amount_kurus < 0;
    INSERT INTO core.fee_grants (owner_id, payment_id, price_key, qty, ref_id)
    SELECT g.owner_id, g.payment_id, g.price_key, -g.qty, g.ref_id FROM core.fee_grants g WHERE g.op_id = p_op;
    UPDATE core.payments SET refunded_kurus = refunded_kurus + r.amount_kurus WHERE id = r.payment_id;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id)
  VALUES (r.owner_id, 'system', 'credit', 'internal', CASE WHEN p_ok THEN 'card_refund_done' ELSE 'card_refund_failed' END,
          jsonb_build_object('op_id', p_op, 'amount_kurus', -r.amount_kurus, 'psp_ref', left(p_psp_ref, 200)), true,
          'card_refund:' || p_op::text);
  RETURN CASE WHEN p_ok THEN 'done' ELSE 'restored' END;
END $$;

-- ---------------------------------------------------------------------------
-- 6. Yetkiler
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.credit_package_extra_valid(jsonb), core.credit_package_in_dates(jsonb), core.credit_package_block(uuid, jsonb), core.credit_package_left(jsonb),
  core.payments_rights_give(), core.fee_grants_left(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.sponsor_buy(uuid, integer, integer, text, integer), core.admin_package_stats(), core.fee_right_units(), core.credit_package_blocks(), core.fee_rights(), core.fee_rights_used(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.sponsor_buy(uuid, integer, integer, text, integer), core.admin_package_stats(), core.fee_right_units(), core.credit_package_blocks(), core.fee_rights(), core.fee_rights_used(uuid) TO n3_app;

RESET ROLE;
COMMIT;
