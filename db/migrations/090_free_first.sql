-- =============================================================================
-- 090 — İlk X yayın ücretsiz (055, 070, 072 ve 082'nin devamı; Anayasa 7.16).
--
--   * Fiyat kuralına isteğe bağlı `free_first` eklenir (1-1000): her hesap bu kalemden ilk X ücreti ödemez. Kuralın
--     parçası olduğu için aynı yoldan değişir: bir finans yöneticisi önerir, başkası onaylar, izi kalır. Yalnız bir
--     işlemin ücretli adımında kullanılan kalemde yazılabilir (ör. ilan ücreti, sayfa yayını, randevu formu).
--   * Kullanılan hak core.fee_waivers'a yazılır (yalnız eklenir). Sayım hesap ve kalem başınadır; ilanı kaldırmak ya da
--     işin kaydını silmek hakkı geri getirmez. Ödenen ücret gibi hak da yayın süresini kapsar: süre içinde kaldırıp
--     yeniden yayınlamak ikinci hakkı harcamaz.
--   * Hak sayısı sonradan artırılırsa herkes farkı kullanır; azaltılırsa kullanılmış haklar geri istenmez.
--   * Sayım bu dosyadan sonra başlar: önceki ücretli ya da ücretsiz yayınlar haktan düşmez.
--
-- 055 ya da 070 yeniden çalıştırılırsa bu da çalıştırılmalı.
-- Çalıştırma (depo klasöründen, 082'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/090_free_first.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Kullanılan haklar
CREATE TABLE IF NOT EXISTS core.fee_waivers (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id      uuid NOT NULL REFERENCES core.nodes(id),           -- hesap (kişi ya da kurum)
  actor_id      uuid,                                              -- işi yapan kişi (kurum adına)
  price_key     text NOT NULL CHECK (price_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  price_version integer NOT NULL,
  amount_kurus  integer NOT NULL CHECK (amount_kurus > 0),         -- alınmayan ücret
  intent_id     uuid NOT NULL,                                     -- denetim izi: bilerek FK yok
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fee_waivers_owner_idx ON core.fee_waivers (owner_id, price_key, created_at);
DROP TRIGGER IF EXISTS fee_waivers_append_only ON core.fee_waivers;
CREATE TRIGGER fee_waivers_append_only BEFORE UPDATE OR DELETE ON core.fee_waivers
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
ALTER TABLE core.fee_waivers ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.fee_waivers FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS fee_waivers_select ON core.fee_waivers;
CREATE POLICY fee_waivers_select ON core.fee_waivers FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.fee_waivers FROM n3_app, n3_worker;
GRANT SELECT ON core.fee_waivers TO n3_app, n3_worker;

-- 2. Kural biçimi: 055'teki denetim, ayrıca isteğe bağlı free_first
CREATE OR REPLACE FUNCTION core.credit_rule_valid(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p) = 'object'
    AND CASE WHEN NOT p ? 'free_first' THEN true
             WHEN jsonb_typeof(p -> 'free_first') <> 'number' THEN false
             ELSE (p ->> 'free_first')::numeric BETWEEN 1 AND 1000 AND (p ->> 'free_first')::numeric % 1 = 0 END
    AND CASE p ->> 'kind'
    WHEN 'fixed' THEN jsonb_typeof(p -> 'amount_kurus') = 'number'
                      AND (p ->> 'amount_kurus')::numeric BETWEEN 1 AND 10000000
                      AND (SELECT count(*) FROM jsonb_object_keys(p - 'free_first')) = 2
    WHEN 'percent' THEN jsonb_typeof(p -> 'bps') = 'number' AND (p ->> 'bps')::numeric BETWEEN 1 AND 10000
                      AND jsonb_typeof(p -> 'min_kurus') = 'number' AND jsonb_typeof(p -> 'max_kurus') = 'number'
                      AND (p ->> 'min_kurus')::numeric >= 1
                      AND (p ->> 'max_kurus')::numeric BETWEEN (p ->> 'min_kurus')::numeric AND 10000000
                      AND (SELECT count(*) FROM jsonb_object_keys(p - 'free_first')) = 4
    WHEN 'by_key' THEN coalesce(p ->> 'field', '') IN ('type_key', 'source', 'resource')
                      AND jsonb_typeof(p -> 'amounts') = 'object'
                      AND (SELECT count(*) FROM jsonb_object_keys(p -> 'amounts')) BETWEEN 1 AND 500
                      AND NOT EXISTS (SELECT 1 FROM jsonb_each(p -> 'amounts') e
                                       WHERE e.key !~ '^[a-z0-9][a-z0-9_.:-]{0,79}$' OR jsonb_typeof(e.value) <> 'number'
                                          OR (e.value #>> '{}')::numeric NOT BETWEEN 1 AND 10000000)
                      AND (jsonb_typeof(p -> 'default_kurus') = 'null'
                           OR (jsonb_typeof(p -> 'default_kurus') = 'number'
                               AND (p ->> 'default_kurus')::numeric BETWEEN 1 AND 10000000))
                      AND (SELECT count(*) FROM jsonb_object_keys(p - 'free_first')) = 4
    ELSE false END
$$;

-- 3. Öneri: 070'teki işlev; ek denetim: ücretsiz hak yalnız bir işlemin ücretli adımında işler
CREATE OR REPLACE FUNCTION core.admin_price_propose(p_key text, p_rule jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.admin_need('finance');
  v_need text := CASE p_rule ->> 'kind' WHEN 'percent' THEN 'value' WHEN 'by_key' THEN p_rule ->> 'field' END;
BEGIN
  IF NOT coalesce(core.credit_rule_valid(p_rule), false)
     OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gecersiz fiyat onerisi' USING ERRCODE = '22023';
  END IF;
  IF v_need IS NOT NULL AND EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = p_key
       AND jsonb_typeof(attributes -> 'basis') = 'array' AND NOT attributes -> 'basis' ? v_need) THEN
    RAISE EXCEPTION 'kalem bu temele gore fiyatlanamaz: %', v_need USING ERRCODE = '22023';
  END IF;
  IF p_rule ? 'free_first' AND NOT EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action'
       AND a.status = 'active' AND a.attributes -> 'steps' @> jsonb_build_array(jsonb_build_object('price', p_key))) THEN
    RAISE EXCEPTION 'bu kalemde ucretsiz hak yok: %', p_key USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rule', p_rule, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status IN ('proposed', 'active');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiyat kalemi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'price.propose', 'price', NULL, btrim(p_reason),
                               jsonb_build_object('key', p_key, 'rule', p_rule));
END $$;

-- 4. Hakkı kullan. Yayınla aynı işlemde çağrılır: yayın olmazsa hak da harcanmaz. Dönüş: kaçıncı hak; hak kalmadıysa NULL.
--    p_days: ücretin kapsadığı gün. Bu iş için süren hak varsa yenisi yazılmaz (p_days 0: süre uzatma, her zaman yeni hak).
CREATE OR REPLACE FUNCTION core.fee_waive(p_key text, p_intent uuid, p_days integer, p_basis jsonb DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_free integer;
  v_used integer;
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
  SELECT count(*) INTO v_used FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key;
  IF EXISTS (SELECT 1 FROM core.fee_waivers WHERE owner_id = v_me AND price_key = p_key AND intent_id = p_intent
                AND created_at + make_interval(days => p_days) > now()) THEN
    RETURN v_used;
  END IF;
  IF v_used >= coalesce(v_free, 0) THEN
    RETURN NULL;
  END IF;
  INSERT INTO core.fee_waivers (owner_id, actor_id, price_key, price_version, amount_kurus, intent_id)
  VALUES (v_me, coalesce(core.current_actor(), v_me), p_key, p.version, p.amount_kurus, p_intent);
  RETURN v_used + 1;
END $$;
REVOKE ALL ON FUNCTION core.fee_waive(text, uuid, integer, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.fee_waive(text, uuid, integer, jsonb) TO n3_app;

RESET ROLE;
COMMIT;
