-- =============================================================================
-- 065 — Belgenin ayrıntıları (064'ün devamı).
--
-- Ayrıntılı bir belge için 064'te eksik kalanlar, yine hiçbir belge türünün adı geçmeden:
--   kalem iskontosu   kalem başına yüzde; brüt toplam, iskonto ve ara toplam ayrı satır
--   oran kesintisi    hesaplanan oranın (KDV gibi) bir kısmı alıcı tarafından kesilir (tevkifat: 2/10 → %20);
--                     toplamdan düşülür
--   para birimi       TRY, USD, EUR ... ve isteğe bağlı kur (kullanıcının yazdığı; model kur tahmin etmez)
--   belge tarihi      kullanıcının yazdığı (boşsa bugün); vade tarihi; açıklama
--   taraf e-postası
-- Yazıyla tutar hesaptan türetilir (uygulamada), saklanmaz.
--
-- Çalıştırma (depo klasöründen, 064'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/065_document_details.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.documents ADD COLUMN IF NOT EXISTS currency text NOT NULL DEFAULT 'TRY';
ALTER TABLE core.documents ADD COLUMN IF NOT EXISTS fx_rate numeric(16,6);
ALTER TABLE core.documents ADD COLUMN IF NOT EXISTS issued_on date;
ALTER TABLE core.documents ADD COLUMN IF NOT EXISTS due_on date;
ALTER TABLE core.documents ADD COLUMN IF NOT EXISTS remarks text;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'documents_details_chk') THEN
    ALTER TABLE core.documents ADD CONSTRAINT documents_details_chk CHECK (
      currency ~ '^[A-Z]{3}$'
      AND (fx_rate IS NULL OR (fx_rate > 0 AND currency <> 'TRY'))
      AND (due_on IS NULL OR issued_on IS NULL OR due_on >= issued_on)
      AND (remarks IS NULL OR length(remarks) BETWEEN 1 AND 500));
  END IF;
END $$;

-- Kesilen belge değişmez (064 bekçisi, yeni sütunlarla)
CREATE OR REPLACE FUNCTION core.document_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.id, NEW.owner_id, NEW.action, NEW.title, NEW.year, NEW.seq, NEW.fields, NEW.calc, NEW.total_kurus,
      NEW.note, NEW.created_at, NEW.issuer, NEW.recipient, NEW.items, NEW.currency, NEW.fx_rate, NEW.issued_on,
      NEW.due_on, NEW.remarks)
     IS DISTINCT FROM
     (OLD.id, OLD.owner_id, OLD.action, OLD.title, OLD.year, OLD.seq, OLD.fields, OLD.calc, OLD.total_kurus,
      OLD.note, OLD.created_at, OLD.issuer, OLD.recipient, OLD.items, OLD.currency, OLD.fx_rate, OLD.issued_on,
      OLD.due_on, OLD.remarks) THEN
    RAISE EXCEPTION 'kesilen belge degistirilemez; iptal edip yenisini kes' USING ERRCODE = '22023';
  END IF;
  IF OLD.voided_at IS NOT NULL AND (NEW.voided_at IS DISTINCT FROM OLD.voided_at
                                    OR NEW.void_reason IS DISTINCT FROM OLD.void_reason) THEN
    RAISE EXCEPTION 'iptal geri alinamaz' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;

-- Taraf: 064'teki alanlar + e-posta
CREATE OR REPLACE FUNCTION core.doc_party(p jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  out_ jsonb := '{}';
  k    text;
  v    text;
  lim  constant jsonb := '{"name": 120, "tax_office": 60, "tax_id": 11, "address": 300, "phone": 20, "email": 120}';
BEGIN
  IF p IS NULL OR p = '{}'::jsonb THEN RETURN NULL; END IF;
  IF jsonb_typeof(p) <> 'object' OR EXISTS (SELECT 1 FROM jsonb_object_keys(p) x WHERE NOT lim ? x) THEN
    RAISE EXCEPTION 'taraf bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  FOR k, v IN SELECT key, btrim(value #>> '{}') FROM jsonb_each(p) LOOP
    CONTINUE WHEN v IS NULL OR v = '';
    IF length(v) > (lim ->> k)::int OR core.has_hidden_chars(v) THEN
      RAISE EXCEPTION 'taraf bilgisi gecersiz: %', k USING ERRCODE = '22023';
    END IF;
    IF k = 'tax_id' AND v !~ '^([0-9]{10}|[0-9]{11})$' THEN
      RAISE EXCEPTION 'vergi no 10, kimlik no 11 hane olmali' USING ERRCODE = '22023';
    END IF;
    IF k = 'phone' AND v !~ '^[+0-9 ()-]{7,20}$' THEN
      RAISE EXCEPTION 'telefon gecersiz' USING ERRCODE = '22023';
    END IF;
    IF k = 'email' AND v !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN
      RAISE EXCEPTION 'e-posta gecersiz' USING ERRCODE = '22023';
    END IF;
    out_ := out_ || jsonb_build_object(k, v);
  END LOOP;
  IF out_ = '{}'::jsonb THEN RETURN NULL; END IF;
  IF NOT out_ ? 'name' THEN
    RAISE EXCEPTION 'taraf icin ad / unvan gerekli' USING ERRCODE = '22023';
  END IF;
  RETURN out_;
END $$;

-- Kalemli hesap (064 + iskonto ve oran kesintisi).
-- p_items: [{"name", "qty", "unit"?, "price", "rate"? (yuzde), "discount"? (yuzde)}]
-- p_withhold: hesaplanan oranin kesilen kismi, yuzde (0: yok). Toplamdan dusulur.
CREATE OR REPLACE FUNCTION core.doc_calc_items(p_items jsonb, p_amounts jsonb, p_included boolean, p_rate_label text,
                                               p_withhold numeric,
                                               OUT items jsonb, OUT calc jsonb, OUT total bigint)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  it        jsonb;
  a         jsonb;
  nm        text;
  unit_     text;
  q         numeric;
  pr        numeric;
  r         numeric;
  dc        numeric;
  def_r     numeric;
  gross     numeric;
  disc      numeric;
  net       numeric;
  tax       numeric;
  sum_gross numeric := 0;
  sum_disc  numeric := 0;
  sum_net   numeric := 0;
  sum_tax   numeric := 0;
  groups    jsonb := '{}';
  rl        text := coalesce(nullif(btrim(p_rate_label), ''), 'Vergi');
  w         numeric := coalesce(p_withhold, 0);
  g         record;
BEGIN
  items := '[]'; calc := '[]'; total := NULL;
  IF p_items IS NULL OR jsonb_typeof(p_items) <> 'array' OR jsonb_array_length(p_items) NOT BETWEEN 1 AND 50 THEN
    RAISE EXCEPTION 'kalemler gecersiz (1-50 kalem)' USING ERRCODE = '22023';
  END IF;
  IF length(rl) > 30 OR core.has_hidden_chars(rl) THEN
    RAISE EXCEPTION 'oran adi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF w < 0 OR w > 100 THEN
    RAISE EXCEPTION 'kesinti yuzde 0 ile 100 arasinda olmali' USING ERRCODE = '22023';
  END IF;
  SELECT (x ->> 'v')::numeric INTO def_r FROM jsonb_array_elements(coalesce(p_amounts, '[]')) x
   WHERE x ->> 'm' = 'rate_add' AND jsonb_typeof(x -> 'v') = 'number' LIMIT 1;
  IF def_r IS NOT NULL AND (def_r < 0 OR def_r > 100) THEN
    RAISE EXCEPTION 'oran yuzde 0 ile 100 arasinda olmali' USING ERRCODE = '22023';
  END IF;
  FOR it IN SELECT * FROM jsonb_array_elements(p_items) LOOP
    nm := btrim(coalesce(it ->> 'name', '')); unit_ := nullif(btrim(coalesce(it ->> 'unit', '')), '');
    IF jsonb_typeof(it) <> 'object' OR length(nm) NOT BETWEEN 1 AND 120 OR core.has_hidden_chars(nm)
       OR (unit_ IS NOT NULL AND (length(unit_) > 12 OR core.has_hidden_chars(unit_)))
       OR jsonb_typeof(it -> 'qty') <> 'number' OR jsonb_typeof(it -> 'price') <> 'number'
       OR (it ? 'rate' AND it -> 'rate' <> 'null'::jsonb AND jsonb_typeof(it -> 'rate') <> 'number')
       OR (it ? 'discount' AND it -> 'discount' <> 'null'::jsonb AND jsonb_typeof(it -> 'discount') <> 'number') THEN
      RAISE EXCEPTION 'kalem gecersiz: %', left(nm, 40) USING ERRCODE = '22023';
    END IF;
    q := (it ->> 'qty')::numeric; pr := (it ->> 'price')::numeric;
    r := coalesce((it ->> 'rate')::numeric, def_r, 0);
    dc := coalesce((it ->> 'discount')::numeric, 0);
    IF q <= 0 OR q > 1000000 OR pr < 0 OR pr > 100000000 OR r < 0 OR r > 100 OR dc < 0 OR dc > 100 THEN
      RAISE EXCEPTION 'kalem degeri gecersiz: %', left(nm, 40) USING ERRCODE = '22023';
    END IF;
    gross := round(q * pr * 100);
    disc := round(gross * dc / 100);
    IF p_included AND r > 0 THEN
      -- fiyatlar oran dahil: brut ve iskonto oransiz tutara cevrilir, oran indirimli tutarin icinden ayrilir
      net := round((gross - disc) * 100 / (100 + r));
      tax := (gross - disc) - net;
      disc := round(disc * 100 / (100 + r));
      gross := net + disc;
    ELSE
      net := gross - disc; tax := round(net * r / 100);
    END IF;
    sum_gross := sum_gross + gross; sum_disc := sum_disc + disc; sum_net := sum_net + net; sum_tax := sum_tax + tax;
    groups := jsonb_set(groups, ARRAY[trim_scale(r)::text],
                        to_jsonb(coalesce((groups ->> trim_scale(r)::text)::numeric, 0) + tax));
    items := items || jsonb_build_object('name', nm, 'qty', q, 'unit', unit_, 'price_kurus', round(pr * 100)::bigint,
                                         'rate', r, 'discount', trim_scale(dc), 'discount_kurus', disc::bigint,
                                         'net_kurus', net::bigint, 'tax_kurus', tax::bigint);
  END LOOP;
  IF sum_gross > 10000000000 THEN RAISE EXCEPTION 'toplam cok buyuk' USING ERRCODE = '22023'; END IF;
  IF sum_disc > 0 THEN
    calc := jsonb_build_array(jsonb_build_object('label', 'Brüt toplam', 'kurus', sum_gross::bigint),
                              jsonb_build_object('label', 'İskonto', 'kurus', (-sum_disc)::bigint));
  END IF;
  calc := calc || jsonb_build_object('label', 'Ara toplam', 'kurus', sum_net::bigint, 'sum', true);
  total := sum_net;
  FOR g IN SELECT key::numeric AS rate, value::numeric AS amt FROM jsonb_each_text(groups) ORDER BY key::numeric LOOP
    CONTINUE WHEN g.rate = 0;
    calc := calc || jsonb_build_object('label', rl || ' %' || trim_scale(g.rate), 'kurus', g.amt::bigint);
    total := total + g.amt;
  END LOOP;
  FOR a IN SELECT * FROM jsonb_array_elements(coalesce(p_amounts, '[]')) LOOP
    CONTINUE WHEN a ->> 'm' <> 'rate_sub' OR jsonb_typeof(a -> 'v') <> 'number';
    r := (a ->> 'v')::numeric;
    IF r < 0 OR r > 100 OR length(btrim(coalesce(a ->> 'label', ''))) NOT BETWEEN 1 AND 60 THEN
      RAISE EXCEPTION 'oran gecersiz' USING ERRCODE = '22023';
    END IF;
    tax := round(sum_net * r / 100);
    calc := calc || jsonb_build_object('label', btrim(a ->> 'label') || ' %' || trim_scale(r), 'kurus', (-tax)::bigint);
    total := total - tax;
  END LOOP;
  IF w > 0 AND sum_tax > 0 THEN
    calc := calc || jsonb_build_object('label', 'Vergiler dahil toplam', 'kurus', total::bigint, 'sum', true);
    tax := round(sum_tax * w / 100);
    calc := calc || jsonb_build_object('label', rl || ' kesintisi (' || trim_scale(round(w / 10, 1)) || '/10)',
                                       'kurus', (-tax)::bigint);
    total := total - tax;
  END IF;
  calc := calc || jsonb_build_object('label', CASE WHEN w > 0 AND sum_tax > 0 THEN 'Ödenecek tutar' ELSE 'Toplam' END,
                                     'kurus', total::bigint, 'sum', true);
END $$;

-- 064'teki imza: kesintisiz
CREATE OR REPLACE FUNCTION core.doc_calc_items(p_items jsonb, p_amounts jsonb, p_included boolean, p_rate_label text,
                                               OUT items jsonb, OUT calc jsonb, OUT total bigint)
LANGUAGE sql IMMUTABLE AS $$
  SELECT * FROM core.doc_calc_items(p_items, p_amounts, p_included, p_rate_label, 0)
$$;

-- Belge kes (064 + ayrıntılar). p_opts: {"currency", "fx_rate", "issued_on", "due_on", "remarks", "withhold"}
-- Hepsi isteğe bağlı; aynı iş için ikinci çağrı ilk belgeyi döndürür.
CREATE OR REPLACE FUNCTION core.doc_issue(p_intent uuid, p_action text, p_title text, p_fields jsonb,
                                          p_amounts jsonb, p_included boolean, p_note text,
                                          p_issuer jsonb, p_recipient jsonb, p_items jsonb, p_rate_label text,
                                          p_save_issuer boolean, p_opts jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_id    uuid;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_year  smallint := extract(year FROM now() AT TIME ZONE 'Europe/Istanbul')::smallint;
  v_seq   integer;
  v_iss   jsonb;
  v_rec   jsonb;
  v_c     record;
  v_its   jsonb := '[]';
  v_o     jsonb := coalesce(p_opts, '{}');
  v_cur   text;
  v_fx    numeric;
  v_on    date;
  v_due   date;
  v_rem   text;
  v_w     numeric;
  f       jsonb;
BEGIN
  IF v_me IS NULL THEN RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501'; END IF;
  IF p_intent IS NOT NULL THEN
    SELECT d.id INTO v_id FROM core.documents d WHERE d.intent_id = p_intent AND d.owner_id = v_me;
    IF FOUND THEN RETURN v_id; END IF;
    IF NOT EXISTS (SELECT 1 FROM core.intents i WHERE i.id = p_intent AND i.owner_id = v_me) THEN
      RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
    END IF;
  END IF;
  IF coalesce(p_action, '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'islem gecersiz' USING ERRCODE = '22023';
  END IF;
  IF length(btrim(coalesce(p_title, ''))) NOT BETWEEN 2 AND 80 OR core.has_hidden_chars(p_title)
     OR (p_note IS NOT NULL AND (length(p_note) NOT BETWEEN 1 AND 200 OR core.has_hidden_chars(p_note))) THEN
    RAISE EXCEPTION 'baslik ya da not gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_fields IS NULL OR jsonb_typeof(p_fields) <> 'array' OR jsonb_array_length(p_fields) > 16 THEN
    RAISE EXCEPTION 'alanlar gecersiz' USING ERRCODE = '22023';
  END IF;
  FOR f IN SELECT * FROM jsonb_array_elements(p_fields) LOOP
    IF jsonb_typeof(f) <> 'object' OR EXISTS (SELECT 1 FROM jsonb_object_keys(f) k WHERE k NOT IN ('label', 'value'))
       OR length(btrim(coalesce(f ->> 'label', ''))) NOT BETWEEN 1 AND 80
       OR length(btrim(coalesce(f ->> 'value', ''))) NOT BETWEEN 1 AND 300
       OR core.has_hidden_chars(f::text) THEN
      RAISE EXCEPTION 'alan gecersiz' USING ERRCODE = '22023';
    END IF;
  END LOOP;
  -- Ayrıntılar
  IF jsonb_typeof(v_o) <> 'object' OR EXISTS (SELECT 1 FROM jsonb_object_keys(v_o) k
       WHERE k NOT IN ('currency', 'fx_rate', 'issued_on', 'due_on', 'remarks', 'withhold')) THEN
    RAISE EXCEPTION 'belge ayrintilari gecersiz' USING ERRCODE = '22023';
  END IF;
  v_cur := coalesce(nullif(v_o ->> 'currency', ''), 'TRY');
  IF v_cur !~ '^[A-Z]{3}$' THEN RAISE EXCEPTION 'para birimi gecersiz' USING ERRCODE = '22023'; END IF;
  BEGIN
    v_fx  := nullif(v_o ->> 'fx_rate', '')::numeric;
    v_on  := coalesce(nullif(v_o ->> 'issued_on', '')::date, v_today);
    v_due := nullif(v_o ->> 'due_on', '')::date;
    v_w   := coalesce(nullif(v_o ->> 'withhold', '')::numeric, 0);
  EXCEPTION WHEN others THEN
    RAISE EXCEPTION 'belge ayrintilari gecersiz' USING ERRCODE = '22023';
  END;
  IF v_cur = 'TRY' THEN v_fx := NULL; END IF;
  IF v_fx IS NOT NULL AND (v_fx <= 0 OR v_fx > 1000000) THEN
    RAISE EXCEPTION 'kur gecersiz' USING ERRCODE = '22023';
  END IF;
  IF v_on NOT BETWEEN v_today - 366 AND v_today + 31 THEN
    RAISE EXCEPTION 'belge tarihi bugunden en fazla bir yil once, bir ay sonra olabilir' USING ERRCODE = '22023';
  END IF;
  IF v_due IS NOT NULL AND (v_due < v_on OR v_due > v_on + 1100) THEN
    RAISE EXCEPTION 'vade belge tarihinden once olamaz' USING ERRCODE = '22023';
  END IF;
  v_rem := nullif(btrim(coalesce(v_o ->> 'remarks', '')), '');
  IF v_rem IS NOT NULL AND (length(v_rem) > 500 OR core.has_hidden_chars(v_rem)) THEN
    RAISE EXCEPTION 'aciklama gecersiz (en fazla 500 karakter)' USING ERRCODE = '22023';
  END IF;
  v_iss := core.doc_party(p_issuer);
  v_rec := core.doc_party(p_recipient);
  IF p_items IS NOT NULL AND jsonb_typeof(p_items) = 'array' AND jsonb_array_length(p_items) > 0 THEN
    v_c := core.doc_calc_items(p_items, p_amounts, coalesce(p_included, false), p_rate_label, v_w);
    v_its := v_c.items;
  ELSE
    v_c := core.doc_calc(coalesce(p_amounts, '[]'), coalesce(p_included, false));
  END IF;
  -- Sira: kisi + islem + yil; ayni anda kesilen iki belge ayni numarayi alamaz
  PERFORM pg_advisory_xact_lock(hashtextextended(v_me::text || '/' || p_action || '/' || v_year, 62));
  SELECT coalesce(max(d.seq), 0) + 1 INTO v_seq FROM core.documents d
   WHERE d.owner_id = v_me AND d.action = p_action AND d.year = v_year;
  INSERT INTO core.documents (owner_id, intent_id, action, title, year, seq, fields, calc, total_kurus, note,
                              issuer, recipient, items, currency, fx_rate, issued_on, due_on, remarks)
  VALUES (v_me, p_intent, p_action, btrim(p_title), v_year, v_seq, p_fields, v_c.calc, v_c.total, p_note,
          v_iss, v_rec, v_its, v_cur, v_fx, v_on, v_due, v_rem)
  RETURNING id INTO v_id;
  IF p_save_issuer AND v_iss IS NOT NULL THEN
    INSERT INTO core.doc_issuers (owner_id, issuer) VALUES (v_me, v_iss)
    ON CONFLICT (owner_id) DO UPDATE SET issuer = EXCLUDED.issuer, updated_at = now();
  END IF;
  RETURN v_id;
END $$;

-- 064'teki imza: ayrıntısız
CREATE OR REPLACE FUNCTION core.doc_issue(p_intent uuid, p_action text, p_title text, p_fields jsonb,
                                          p_amounts jsonb, p_included boolean, p_note text,
                                          p_issuer jsonb, p_recipient jsonb, p_items jsonb, p_rate_label text,
                                          p_save_issuer boolean) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.doc_issue(p_intent, p_action, p_title, p_fields, p_amounts, p_included, p_note,
                        p_issuer, p_recipient, p_items, p_rate_label, p_save_issuer, '{}'::jsonb)
$$;

DROP FUNCTION IF EXISTS core.doc_peek(bytea);
CREATE FUNCTION core.doc_peek(p_hash bytea)
RETURNS TABLE (title text, year smallint, seq integer, fields jsonb, calc jsonb, total_kurus bigint, note text,
               created_at timestamptz, voided_at timestamptz, issuer jsonb, recipient jsonb, items jsonb,
               currency text, fx_rate numeric, issued_on date, due_on date, remarks text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT d.title, d.year, d.seq, d.fields, d.calc, d.total_kurus, d.note, d.created_at, d.voided_at,
         d.issuer, d.recipient, d.items, d.currency, d.fx_rate, d.issued_on, d.due_on, d.remarks
    FROM core.documents d WHERE d.token_hash = p_hash AND p_hash IS NOT NULL
$$;

REVOKE ALL ON FUNCTION core.doc_calc_items(jsonb, jsonb, boolean, text, numeric),
  core.doc_issue(uuid, text, text, jsonb, jsonb, boolean, text, jsonb, jsonb, jsonb, text, boolean, jsonb),
  core.doc_peek(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.doc_party(jsonb), core.doc_calc_items(jsonb, jsonb, boolean, text),
  core.doc_calc_items(jsonb, jsonb, boolean, text, numeric),
  core.doc_issue(uuid, text, text, jsonb, jsonb, boolean, text, jsonb, jsonb, jsonb, text, boolean),
  core.doc_issue(uuid, text, text, jsonb, jsonb, boolean, text, jsonb, jsonb, jsonb, text, boolean, jsonb),
  core.doc_peek(bytea) TO n3_app;

COMMIT;
