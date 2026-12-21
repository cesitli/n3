-- =============================================================================
-- 073 — Ödeme kuruluşu ayarı (055, 058 ve 069'un devamı).
--
-- Yeni ödemelerin kuruluşu bugüne dek yalnız .env'den (N3_PSP, N3_PSP_TEST_MODE) seçiliyordu. Artık veridir:
-- sahipsiz `payment_policy` düğümü (`default`), /yonetim/ayarlar ekranından yönetilir.
--   * Bir finans yöneticisi önerir, başka bir finans yöneticisi onaylar (055'teki kural; öneren onaylayamaz,
--     onaylayan bakarken öneri değiştiyse N3A01). Her adım kuralın kendisiyle denetim izine yazılır.
--   * Açık bir kuruluşu kapatmak acildir, tek finans yöneticisi yeter. Yeniden açmak iki kişi ister.
--   * Gizli anahtar veritabanına hiç yazılmaz: .env'de kalır, ekran yalnız "tanımlı / eksik" gösterir.
--   * Test modunda para çekilmez ama kredi yüklenir. Bu yüzden okuyan kod test modundaki kuruluşu yalnız
--     yöneticiye açar (`tester`).
--
-- Kural biçimi (attributes.rules):
--   {"primary": "paytr", "backup": "iyzico" | null,
--    "providers": {"paytr": {"enabled": true, "test_mode": false, "methods": ["card", "eft"]}, ...}}
-- Kuruluş ve ödeme şekli adları sözlükten gelir (db/seed/payments.json -> attributes.catalog).
--
-- Okuma: core.payment_settings() -> kural + "tester" (istekteki kişi yönetici mi). Onaylı ayar yoksa NULL döner;
-- o zaman .env geçerlidir. Gizli bilgi içermez.
--
-- Çalıştırma (depo klasöründen, 069'dan sonra; tekrar çalıştırılabilir, onaylı ayar korunur):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/073_payment_settings.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set payments `cat db/seed/payments.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Ayar düğümü: yalnız çekirdek fonksiyonlarla yazılır
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.guard_payment_policy() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF current_user <> 'n3_admin' THEN
    RAISE EXCEPTION 'odeme ayari yalniz cekirdek fonksiyonlarla yazilir' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS nodes_guard_payment_ins ON core.nodes;
CREATE TRIGGER nodes_guard_payment_ins BEFORE INSERT ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'payment_policy') EXECUTE FUNCTION core.guard_payment_policy();
DROP TRIGGER IF EXISTS nodes_guard_payment_upd ON core.nodes;
CREATE TRIGGER nodes_guard_payment_upd BEFORE UPDATE ON core.nodes
  FOR EACH ROW WHEN (OLD.kind = 'payment_policy' OR NEW.kind = 'payment_policy') EXECUTE FUNCTION core.guard_payment_policy();
DROP TRIGGER IF EXISTS nodes_guard_payment_del ON core.nodes;
CREATE TRIGGER nodes_guard_payment_del BEFORE DELETE ON core.nodes
  FOR EACH ROW WHEN (OLD.kind = 'payment_policy') EXECUTE FUNCTION core.guard_payment_policy();

INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'payment_policy', 'default', 'private', 'proposed', 'seed',
        jsonb_build_object('label', :'payments'::jsonb ->> 'label', 'version', 0,
                           'source_version', :'payments'::jsonb #>> '{source,version}',
                           'catalog', :'payments'::jsonb - 'source' - 'label'))
ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE
  SET attributes = core.nodes.attributes || jsonb_build_object('label', EXCLUDED.attributes -> 'label',
                     'source_version', EXCLUDED.attributes -> 'source_version', 'catalog', EXCLUDED.attributes -> 'catalog');

-- Kuruluş başına son ödeme (ekrandaki bağlantı durumu)
CREATE INDEX IF NOT EXISTS payments_psp_idx ON core.payments (psp, created_at DESC);

-- ---------------------------------------------------------------------------
-- 2. Kural denetimi
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payment_rules_valid(p jsonb, p_catalog jsonb) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE r record;
BEGIN
  IF jsonb_typeof(p) IS DISTINCT FROM 'object' OR NOT p ?& ARRAY['primary', 'backup', 'providers']
     OR p - ARRAY['primary', 'backup', 'providers'] <> '{}'::jsonb
     OR jsonb_typeof(p -> 'primary') <> 'string' OR jsonb_typeof(p -> 'backup') NOT IN ('string', 'null')
     OR jsonb_typeof(p -> 'providers') <> 'object' THEN
    RETURN false;
  END IF;
  IF p ->> 'primary' IS NOT DISTINCT FROM p ->> 'backup' OR NOT p -> 'providers' ? (p ->> 'primary')
     OR (p ->> 'backup' IS NOT NULL AND NOT p -> 'providers' ? (p ->> 'backup')) THEN
    RETURN false;
  END IF;
  FOR r IN SELECT key, value FROM jsonb_each(p -> 'providers') LOOP
    IF NOT p_catalog -> 'providers' ? r.key OR jsonb_typeof(r.value) <> 'object'
       OR r.value - ARRAY['enabled', 'test_mode', 'methods'] <> '{}'::jsonb
       OR jsonb_typeof(r.value -> 'enabled') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(r.value -> 'test_mode') IS DISTINCT FROM 'boolean'
       OR jsonb_typeof(r.value -> 'methods') IS DISTINCT FROM 'array' THEN
      RETURN false;
    END IF;
    -- Şekiller sözlükte bu kuruluşa yazılmış olmalı, yinelenmemeli; açık kuruluşta en az bir şekil.
    IF NOT (p_catalog #> ARRAY['providers', r.key, 'methods']) @> (r.value -> 'methods')
       OR (SELECT count(*) <> count(DISTINCT m) FROM jsonb_array_elements(r.value -> 'methods') m)
       OR ((r.value ->> 'enabled')::boolean AND jsonb_array_length(r.value -> 'methods') = 0) THEN
      RETURN false;
    END IF;
    -- Açık kuruluş asıl ya da yedek olmalı; yoksa hiçbir ödeme ona gitmez.
    IF (r.value ->> 'enabled')::boolean AND r.key <> (p ->> 'primary') AND r.key IS DISTINCT FROM (p ->> 'backup') THEN
      RETURN false;
    END IF;
  END LOOP;
  RETURN true;
END $$;

-- ---------------------------------------------------------------------------
-- 3. Okuma: ödeme adımı ve ödeme bildirimi
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.payment_settings() RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes -> 'rules' || jsonb_build_object('tester', cardinality(core.admin_me()) > 0)
    FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' AND status = 'active'
$$;

-- ---------------------------------------------------------------------------
-- 4. Yönetim (finance)
-- ---------------------------------------------------------------------------
-- Ekran: sözlük, yürürlükteki kural, bekleyen öneri ve kuruluş başına ödeme özeti (kişi bilgisi yok).
CREATE OR REPLACE FUNCTION core.admin_payment_settings() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN (SELECT jsonb_build_object(
      'label', n.attributes ->> 'label', 'active', n.status = 'active', 'version', (n.attributes ->> 'version')::int,
      'catalog', n.attributes -> 'catalog', 'rules', n.attributes -> 'rules',
      'pending', core.admin_pending(n.attributes, v_me),
      'activity', (SELECT coalesce(jsonb_object_agg(k.key, jsonb_build_object(
          'last_paid_at', (SELECT max(p.settled_at) FROM core.payments p WHERE p.psp = k.key AND p.status = 'succeeded'
                              AND p.created_at >= now() - interval '90 days'),
          'paid', s.paid, 'failed', s.failed)), '{}')
        FROM jsonb_object_keys(n.attributes #> '{catalog,providers}') k(key)
        CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE p.status = 'succeeded') AS paid,
                                   count(*) FILTER (WHERE p.status IN ('failed', 'expired')) AS failed
                              FROM core.payments p WHERE p.psp = k.key AND p.created_at >= now() - interval '7 days') s))
    FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'payment_policy' AND n.name = 'default');
END $$;

CREATE OR REPLACE FUNCTION core.admin_payment_propose(p_rules jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  n    core.nodes%ROWTYPE;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' FOR UPDATE;
  IF NOT coalesce(core.payment_rules_valid(p_rules, n.attributes -> 'catalog'), false) THEN
    RAISE EXCEPTION 'gecersiz odeme ayari' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rules', p_rules, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.propose', 'payment_policy', n.id, btrim(p_reason),
                               jsonb_build_object('key', 'default', 'rules', p_rules));
END $$;

-- Karar: gördüğüm öneri hâlâ duruyorsa. p_seen: önerinin zamanı (admin_payment_settings › pending.at).
CREATE OR REPLACE FUNCTION core.admin_payment_decide(p_seen text, p_accept boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('finance');
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
  n        core.nodes%ROWTYPE;
  v_v      integer;
BEGIN
  IF p_accept IS NULL THEN
    RAISE EXCEPTION 'gecersiz karar' USING ERRCODE = '22023';
  END IF;
  IF NOT p_accept AND length(coalesce(v_reason, '')) < 3 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' FOR UPDATE;
  IF NOT FOUND OR NOT n.attributes ? 'pending' THEN
    RAISE EXCEPTION 'bekleyen oneri yok' USING ERRCODE = 'P0002';
  END IF;
  IF n.attributes #>> '{pending,at}' IS DISTINCT FROM p_seen THEN
    RAISE EXCEPTION 'oneri degisti' USING ERRCODE = 'N3A01';
  END IF;
  IF (n.attributes #>> '{pending,by}')::uuid = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli' USING ERRCODE = '42501';
  END IF;
  IF NOT p_accept THEN
    UPDATE core.nodes SET attributes = attributes - 'pending' WHERE id = n.id;
    PERFORM core.admin_write_log(v_me, 'payment_policy.reject', 'payment_policy', n.id, v_reason,
                                 jsonb_build_object('key', 'default', 'rules', n.attributes #> '{pending,rules}'));
    RETURN 'rejected';
  END IF;
  -- Öneri beklerken sözlük değişmiş olabilir.
  IF NOT coalesce(core.payment_rules_valid(n.attributes #> '{pending,rules}', n.attributes -> 'catalog'), false) THEN
    RAISE EXCEPTION 'gecersiz odeme ayari' USING ERRCODE = '22023';
  END IF;
  v_v := coalesce((n.attributes ->> 'version')::int, 0) + 1;
  UPDATE core.nodes SET status = 'active',
         attributes = (attributes - 'pending') || jsonb_build_object('rules', n.attributes #> '{pending,rules}', 'version', v_v,
           'approved_by', jsonb_build_array(n.attributes #>> '{pending,by}', v_me), 'approved_at', now())
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.activate', 'payment_policy', n.id, v_reason,
            jsonb_build_object('key', 'default', 'version', v_v, 'before', n.attributes -> 'rules',
                               'rules', n.attributes #> '{pending,rules}'));
  RETURN 'active';
END $$;

-- Açık kuruluşu hemen kapat (tek finans yöneticisi). Başlamış ödemelerin bildirimi ve iadesi sürer.
CREATE OR REPLACE FUNCTION core.admin_payment_close(p_provider text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  n    core.nodes%ROWTYPE;
  v_v  integer;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'payment_policy' AND name = 'default' AND status = 'active' FOR UPDATE;
  IF NOT FOUND OR NOT coalesce((n.attributes #>> ARRAY['rules', 'providers', p_provider, 'enabled'])::boolean, false) THEN
    RAISE EXCEPTION 'acik kurulus yok' USING ERRCODE = 'P0002';
  END IF;
  v_v := (n.attributes ->> 'version')::int + 1;
  UPDATE core.nodes SET attributes = jsonb_set(attributes, ARRAY['rules', 'providers', p_provider, 'enabled'], 'false')
                                     || jsonb_build_object('version', v_v)
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'payment_policy.close', 'payment_policy', n.id, btrim(p_reason),
                               jsonb_build_object('key', 'default', 'provider', p_provider, 'version', v_v));
END $$;

-- 069'daki sayaç; tek fark: ödeme ayarı önerisi de sayılır (069 dosyasında da aynı).
CREATE OR REPLACE FUNCTION core.admin_settings_waiting() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'finance' = ANY (core.admin_me()) THEN
    (SELECT count(*)::int FROM core.nodes WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')
        AND attributes ? 'pending' AND (attributes #>> '{pending,by}')::uuid <> core.current_owner()) ELSE 0 END
$$;

-- ---------------------------------------------------------------------------
-- 5. Yetkiler
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.payment_rules_valid(jsonb, jsonb) FROM PUBLIC;
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['core.payment_settings()', 'core.admin_payment_settings()', 'core.admin_payment_propose(jsonb, text)',
                           'core.admin_payment_decide(text, boolean, text)', 'core.admin_payment_close(text, text)',
                           'core.admin_settings_waiting()'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION core.payment_settings() TO n3_payments;

RESET ROLE;
COMMIT;
