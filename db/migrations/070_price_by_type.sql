-- =============================================================================
-- 070 — Türe göre fiyat (055, 066 ve 069'un devamı).
--
--   * Üst türün fiyatı alt türlere geçer: "Ev hizmetleri 50 TL" yazılınca boyacı da 50 TL olur; boyacıya ayrıca
--     fiyat yazılırsa en yakın tür kazanır (kendisi, sonra üstü, sonra üstünün üstü). Hiçbiri yoksa "listede
--     olmayanlar" tutarı, o da yoksa kalem o tür için kapalıdır (N3K03).
--   * Sponsorlu yer (066) gün fiyatını kaydın türüyle hesaplar. Önceden türe bakmıyordu, türe göre fiyat işlemezdi.
--   * Her kalem neye göre fiyatlanabileceğini sözlükten söyler (`basis`: db/seed/credit.json). Çağıran işlemin
--     vermediği bir temele göre fiyat önerilemez: böyle bir fiyat açılsa da çalışmazdı.
--
-- 069'u yeniden çalıştırır. 055, 066 ya da 069 tekrar çalıştırılırsa ardından bu dosya da çalıştırılmalıdır.
-- Çalıştırma (depo klasöründen; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/070_price_by_type.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 069_admin_settings.sql
\set credit `cat db/seed/credit.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

UPDATE core.nodes n SET attributes = n.attributes || jsonb_build_object('basis', p.value -> 'basis')
  FROM jsonb_each(:'credit'::jsonb -> 'prices') p
 WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p.key AND jsonb_typeof(p.value -> 'basis') = 'array'
   AND n.attributes -> 'basis' IS DISTINCT FROM p.value -> 'basis';

-- İç: türün kendisine, yoksa en yakın üst türüne yazılmış tutar (yoksa NULL).
CREATE OR REPLACE FUNCTION core.credit_type_amount(p_type text, p_amounts jsonb) RETURNS integer
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH RECURSIVE up(key, depth) AS (
    SELECT p_type, 0
    UNION
    SELECT p.key, up.depth + 1
      FROM up JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'type' AND n.name = up.key
      CROSS JOIN LATERAL jsonb_array_elements_text(CASE WHEN jsonb_typeof(n.attributes -> 'parents') = 'array'
                                                        THEN n.attributes -> 'parents' ELSE '[]' END) p(key)
     WHERE up.depth < 8)
  SELECT (p_amounts ->> up.key)::int FROM up WHERE p_amounts ? up.key ORDER BY up.depth, up.key LIMIT 1
$$;
REVOKE ALL ON FUNCTION core.credit_type_amount(text, jsonb) FROM PUBLIC;

-- 055'teki hesap; tek fark: türe göre fiyatta üst türler.
CREATE OR REPLACE FUNCTION core.credit_price_calc(p_key text, p_basis jsonb DEFAULT NULL,
  OUT amount_kurus integer, OUT version integer, OUT label text, OUT hold_ttl_hours integer)
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r jsonb;
  v numeric;
BEGIN
  SELECT n.attributes -> 'rule', (n.attributes ->> 'version')::int, n.attributes ->> 'label',
         (n.attributes ->> 'hold_ttl_hours')::int
    INTO r, version, label, hold_ttl_hours
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p_key AND n.status = 'active';
  IF r IS NULL OR NOT coalesce(core.credit_rule_valid(r), false) THEN
    RAISE EXCEPTION 'fiyat aktif degil: %', p_key USING ERRCODE = 'N3K03';
  END IF;
  IF p_basis IS NOT NULL AND jsonb_typeof(p_basis) <> 'object' THEN
    RAISE EXCEPTION 'gecersiz fiyat temeli' USING ERRCODE = '22023';
  END IF;
  CASE r ->> 'kind'
    WHEN 'fixed' THEN
      amount_kurus := (r ->> 'amount_kurus')::int;
    WHEN 'percent' THEN
      IF jsonb_typeof(p_basis -> 'value_kurus') = 'number' AND (p_basis ->> 'value_kurus')::numeric >= 0 THEN
        v := round((p_basis ->> 'value_kurus')::numeric * (r ->> 'bps')::numeric / 10000);
        amount_kurus := least(greatest(v, (r ->> 'min_kurus')::numeric), (r ->> 'max_kurus')::numeric)::int;
      ELSE
        amount_kurus := (r ->> 'min_kurus')::int;               -- değer yoksa alt sınır
      END IF;
    WHEN 'by_key' THEN
      amount_kurus := coalesce(
        CASE WHEN r ->> 'field' = 'type_key' THEN core.credit_type_amount(p_basis ->> 'type_key', r -> 'amounts')
             ELSE (r -> 'amounts' ->> (p_basis ->> (r ->> 'field')))::int END,
        (r ->> 'default_kurus')::int);
  END CASE;
  IF amount_kurus IS NULL OR amount_kurus <= 0 THEN
    RAISE EXCEPTION 'bu icerik icin fiyat yok: %', p_key USING ERRCODE = 'N3K03';
  END IF;
END $$;

-- 055'teki öneri; ek denetim: kalem bu temele göre fiyatlanabiliyor mu (basis yazılmamış kalemde sınır yok).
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
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rule', p_rule, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status IN ('proposed', 'active');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiyat kalemi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'price.propose', 'price', NULL, btrim(p_reason),
                               jsonb_build_object('key', p_key, 'rule', p_rule));
END $$;

-- İç: kaydın fiyat temeli (türü kayıttan okunur, istemciden gelmez).
CREATE OR REPLACE FUNCTION core.sponsor_basis(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_build_object('type_key', coalesce(attributes ->> 'type', attributes ->> 'trade'))
    FROM core.nodes WHERE id = p_listing AND kind = 'listing'
$$;
REVOKE ALL ON FUNCTION core.sponsor_basis(uuid) FROM PUBLIC;

-- Kendi kaydımın gün fiyatı; fiyat kapalıysa ya da bu tür için yoksa satır dönmez.
CREATE OR REPLACE FUNCTION core.sponsor_quote(p_listing uuid)
RETURNS TABLE (amount_kurus integer, version integer, label text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = p_listing AND n.kind = 'listing' AND n.owner_id = core.current_owner()) THEN
    RETURN;
  END IF;
  RETURN QUERY SELECT c.amount_kurus, c.version, c.label
    FROM core.credit_price_calc('sponsored_slot_day', core.sponsor_basis(p_listing)) c;
EXCEPTION WHEN SQLSTATE 'N3K03' THEN
  RETURN;
END $$;
REVOKE ALL ON FUNCTION core.sponsor_quote(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.sponsor_quote(uuid) TO n3_app;

-- 066'daki satın alma; tek fark: harcama kaydın türüyle fiyatlanır.
CREATE OR REPLACE FUNCTION core.sponsor_buy(p_listing uuid, p_days integer, p_expected_day_kurus integer, p_key text)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_id    uuid;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_start date;
  d       integer;
BEGIN
  IF v_me IS NULL THEN RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000'; END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 1 AND 30 OR p_key IS NULL OR length(p_key) NOT BETWEEN 8 AND 100 THEN
    RAISE EXCEPTION 'gecersiz satin alma' USING ERRCODE = '22023';
  END IF;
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
  INSERT INTO core.sponsorships (owner_id, listing_id, starts_on, ends_on, days, day_kurus, idem_key)
  VALUES (v_me, p_listing, v_start, v_start + p_days - 1, p_days, p_expected_day_kurus, p_key)
  RETURNING id INTO v_id;
  FOR d IN 1 .. p_days LOOP
    PERFORM core.credit_charge('sponsored_slot_day', p_expected_day_kurus, 'sponsorship', v_id,
                               'sponsor:' || p_key || ':' || d, 'spend', NULL, core.sponsor_basis(p_listing));
  END LOOP;
  RETURN v_id;
END $$;

RESET ROLE;
COMMIT;
