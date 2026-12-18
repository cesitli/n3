-- =============================================================================
-- 010 — Türlerin seçenekleri kullanımla büyür (Anayasa §13: "seçenekler sabit değildir").
--
-- Kart cevabında seçilen seçenek, işin türüne (constraints.type) gözlem olarak yazılır:
--   tür · alan (kart bileşeni id'si, ör. marka) · değer (katlanmış anahtar + görünen ad)
--   · bağlı olduğu üst cevap (ör. model → marka=apple) · kullanıcı.
-- Aynı değer farklı yazılsa da tek kayıttır ("iPhone 13" = "iphone13"); sayılan şey FARKLI kullanıcıdır.
-- Model bir sonraki kartı kurarken bu türün sık seçilen değerlerini görür ve onları önerir
-- (bağlı alanlarda yalnız kullanıcının üst cevabına uyanları).
--
-- Gizlilik: tablo uygulamaya kapalıdır (RLS, ilke yok); yalnız aşağıdaki iki işlevle yazılır/okunur.
-- Okuma tarafı kimin seçtiğini döndürmez ve yalnız en az 2 farklı kullanıcının seçtiği değerleri verir;
-- kullanıcının kendi yazdığı ("Diğer") değerler en az 3 farklı kullanıcıya ulaşmadan görünmez.
--
-- Çalıştırma (süper kullanıcıyla, 009'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/010_type_options.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.type_values (
  type_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  field        text NOT NULL,              -- bileşen id'si (marka, model, sorun...)
  k            text NOT NULL,              -- katlanmış değer anahtarı (iphone13)
  under_field  text NOT NULL DEFAULT '',   -- bağlı olduğu üst alan ('' = bağımsız)
  under_k      text NOT NULL DEFAULT '',
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  field_label  text NOT NULL,
  label        text NOT NULL,
  other        boolean NOT NULL DEFAULT false,  -- kullanıcı kendisi yazdı ("Diğer")
  at           timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (type_id, field, k, under_field, under_k, owner_id),
  CHECK (field ~ '^[a-z][a-z0-9_]{0,39}$' AND under_field ~ '^([a-z][a-z0-9_]{0,39})?$'),
  CHECK (k ~ '^[a-z0-9]{1,40}$' AND under_k ~ '^[a-z0-9]{0,40}$'),
  CHECK (length(label) BETWEEN 1 AND 60 AND length(field_label) BETWEEN 1 AND 80)
);
CREATE INDEX IF NOT EXISTS type_values_owner_idx ON core.type_values (owner_id, at);
ALTER TABLE core.type_values ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.type_values FORCE ROW LEVEL SECURITY;

-- Uygulama: kart cevaplarını gözlem olarak yazar.
--   p_obs = [{"field","field_label","k","label","other"?,"under_field"?,"under_k"?}, ...] (en çok 20)
-- Bilinmeyen/arşivli türde sessizce bir şey yapmaz. Kullanıcı başına günde en çok 300 gözlem.
CREATE OR REPLACE FUNCTION core.type_observe(p_key text, p_obs jsonb) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_type uuid;
  o      jsonb;
  v_n    integer := 0;
BEGIN
  IF v_me IS NULL OR jsonb_typeof(p_obs) IS DISTINCT FROM 'array' OR jsonb_array_length(p_obs) = 0 THEN
    RETURN 0;
  END IF;
  IF jsonb_array_length(p_obs) > 20 OR pg_column_size(p_obs) > 8192 OR core.has_hidden_chars(p_obs::text) THEN
    RAISE EXCEPTION 'gecersiz gozlem' USING ERRCODE = '22023';
  END IF;
  SELECT id INTO v_type FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_key AND status = 'active';
  IF NOT FOUND THEN
    RETURN 0;
  END IF;
  IF (SELECT count(*) FROM core.type_values WHERE owner_id = v_me AND at > now() - interval '1 day') >= 300 THEN
    RETURN 0;
  END IF;
  FOR o IN SELECT * FROM jsonb_array_elements(p_obs) LOOP
    IF jsonb_typeof(o) IS DISTINCT FROM 'object'
       OR NOT (SELECT coalesce(array_agg(x), '{}') FROM jsonb_object_keys(o) x)
              <@ ARRAY['field','field_label','k','label','other','under_field','under_k'] THEN
      RAISE EXCEPTION 'gecersiz gozlem' USING ERRCODE = '22023';
    END IF;
    IF (o ->> 'label') ~* '(https?://|www\.|javascript:|<\s*[a-z/!?])' THEN
      CONTINUE;  -- bağlantı/HTML değer olmaz
    END IF;
    INSERT INTO core.type_values (type_id, field, k, under_field, under_k, owner_id, field_label, label, other)
    VALUES (v_type, o ->> 'field', o ->> 'k', coalesce(o ->> 'under_field', ''), coalesce(o ->> 'under_k', ''),
            v_me, btrim(o ->> 'field_label'), btrim(o ->> 'label'), coalesce((o ->> 'other')::boolean, false))
    ON CONFLICT (type_id, field, k, under_field, under_k, owner_id)
    DO UPDATE SET label = EXCLUDED.label, field_label = EXCLUDED.field_label, at = now(),
                  other = core.type_values.other AND EXCLUDED.other;
    v_n := v_n + 1;
  END LOOP;
  RETURN v_n;
END $$;

-- Uygulama: türün bilinen seçenekleri (kimin seçtiği yok; yalnız sayı).
-- Alan başına en sık 15 değer, en çok 12 alan. Görünen ad, en çok kullanılan yazımdır.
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
  ), ok AS (
    SELECT * FROM g WHERE n >= CASE WHEN other THEN 3 ELSE 2 END
  ), fields AS (
    SELECT ok.field, sum(ok.n) AS total FROM ok GROUP BY ok.field ORDER BY total DESC, ok.field LIMIT 12
  ), ranked AS (
    SELECT ok.*, row_number() OVER (PARTITION BY ok.field, ok.under_field, ok.under_k ORDER BY ok.n DESC, ok.k) AS r
      FROM ok JOIN fields f ON f.field = ok.field
  )
  SELECT r.field, r.field_label, r.k, r.label, r.under_field, r.under_k, r.n
    FROM ranked r WHERE r.r <= 15
   ORDER BY r.field, r.under_field, r.under_k, r.n DESC, r.k
$$;

REVOKE ALL ON core.type_values FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_observe(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_options(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_observe(text, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.type_options(text) TO n3_app;

COMMIT;
