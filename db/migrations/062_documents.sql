-- =============================================================================
-- 062 — Belge: belge akışındaki (061, flow = 'record') işin gerçek sonucu.
--
-- 061'de onaylanan özet yalnız bir metindi; kaydedilmiyor, numarası ve hesabı yoktu. Şimdi onaydan sonra
-- kalıcı bir belge kesilir:
--   - Numara: kişi + işlem + yıl başına sıra (2026/0001). Aynı iş ikinci kez belge kesmez.
--   - Alanlar: soruların cevapları (Kime, Ne için ...). Belge kesildikten sonra DEĞİŞMEZ; yalnız iptal edilir
--     (iptal edilen belge silinmez, "iptal" olarak görünür).
--   - Hesap: tutar, adet ve oranları (KDV, stopaj, indirim ...) çekirdek hesaplar (core.doc_calc); model hesap
--     yapmaz, tutar tahmin etmez. Hangi cevabın tutar, adet ya da oran olduğunu işlemin sorusu söyler
--     (031 steps[].measure). Hiçbir işlem türü (fatura, makbuz, dilekçe ...) burada adıyla geçmez.
--   - Paylaşım: sahibi isterse bir okuma bağlantısı açar (tek bağlantı, SHA-256 özeti saklanır; yenisi eskisini
--     geçersiz kılar). Bağlantıyı platform göndermez; sahibi kendisi paylaşır.
--
-- Yasal belge değildir: e-Arşiv / e-Fatura gibi resmî belgeler entegratör üzerinden kesilir (059 platformun
-- kendi faturası içindir). Para ya da hukuk riskli işlemde belgeye bu not yazılır.
--
-- 031 bu dosyayla yeniden çalışır: işlem kaydında `doc` (belgenin adı) ve adımda `measure` tanınır.
--
-- Çalıştırma (depo klasöründen, 061'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/062_documents.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.documents (
  id            uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id     uuid UNIQUE REFERENCES core.intents(id) ON DELETE SET NULL,   -- bir iş, bir belge
  action        text NOT NULL CHECK (action ~ '^[a-z][a-z0-9_]{1,39}$'),
  title         text NOT NULL CHECK (length(title) BETWEEN 2 AND 80),
  year          smallint NOT NULL CHECK (year BETWEEN 2000 AND 2999),
  seq           integer NOT NULL CHECK (seq > 0),
  fields        jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(fields) = 'array' AND jsonb_array_length(fields) <= 12
                                                  AND pg_column_size(fields) < 8192),
  calc          jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(calc) = 'array' AND jsonb_array_length(calc) <= 16),
  total_kurus   bigint CHECK (total_kurus IS NULL OR total_kurus BETWEEN -100000000000 AND 100000000000),
  note          text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  token_hash    bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),
  voided_at     timestamptz,
  void_reason   text CHECK (void_reason IS NULL OR length(void_reason) BETWEEN 1 AND 120),
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (owner_id, action, year, seq)
);
CREATE INDEX IF NOT EXISTS documents_owner_idx ON core.documents (owner_id, created_at DESC);

-- Kesilen belge değişmez: yalnız iptal (bir kez) ve paylaşım bağlantısı değişebilir.
CREATE OR REPLACE FUNCTION core.document_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.id, NEW.owner_id, NEW.action, NEW.title, NEW.year, NEW.seq, NEW.fields, NEW.calc, NEW.total_kurus,
      NEW.note, NEW.created_at)
     IS DISTINCT FROM
     (OLD.id, OLD.owner_id, OLD.action, OLD.title, OLD.year, OLD.seq, OLD.fields, OLD.calc, OLD.total_kurus,
      OLD.note, OLD.created_at) THEN
    RAISE EXCEPTION 'kesilen belge degistirilemez; iptal edip yenisini kes' USING ERRCODE = '22023';
  END IF;
  IF OLD.voided_at IS NOT NULL AND (NEW.voided_at IS DISTINCT FROM OLD.voided_at
                                    OR NEW.void_reason IS DISTINCT FROM OLD.void_reason) THEN
    RAISE EXCEPTION 'iptal geri alinamaz' USING ERRCODE = '22023';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS documents_guard ON core.documents;
CREATE TRIGGER documents_guard BEFORE UPDATE ON core.documents FOR EACH ROW EXECUTE FUNCTION core.document_guard();

ALTER TABLE core.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.documents FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS documents_select ON core.documents;
CREATE POLICY documents_select ON core.documents FOR SELECT TO n3_app
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.documents TO n3_app;   -- yazma yalnız fonksiyonlarla

-- Hesap. Girdi: [{"label": "Birim fiyat", "m": "money" | "qty" | "rate_add" | "rate_sub", "v": 1500.5}]
-- money TL, qty adet, rate yüzde. Ara toplam = Σ tutar × Π adet. Eklenen oran ara toplama eklenir, düşülen
-- oran çıkarılır. p_included: tutar eklenen oranları zaten içeriyor (KDV dahil gibi); o zaman ara toplam
-- içinden ayrılır, toplam değişmez. Çıktı: gösterilecek satırlar [{label, kurus}] ve toplam (kuruş).
CREATE OR REPLACE FUNCTION core.doc_calc(p_amounts jsonb, p_included boolean,
                                         OUT calc jsonb, OUT total bigint)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  it      jsonb;
  m       text;
  v       numeric;
  lbl     text;
  money   numeric := 0;
  qty     numeric := 1;
  n_money integer := 0;
  n_qty   integer := 0;
  adds    jsonb := '[]';
  subs    jsonb := '[]';
  r_add   numeric := 0;
  gross   numeric;
  net     numeric;
  a       numeric;
  left_   numeric;
  i       integer := 0;
BEGIN
  calc := '[]'; total := NULL;
  IF p_amounts IS NULL OR jsonb_typeof(p_amounts) <> 'array' OR jsonb_array_length(p_amounts) > 8 THEN
    RAISE EXCEPTION 'hesap gecersiz' USING ERRCODE = '22023';
  END IF;
  FOR it IN SELECT * FROM jsonb_array_elements(p_amounts) LOOP
    m := it ->> 'm'; lbl := btrim(coalesce(it ->> 'label', ''));
    IF jsonb_typeof(it -> 'v') <> 'number' OR m NOT IN ('money', 'qty', 'rate_add', 'rate_sub')
       OR length(lbl) NOT BETWEEN 1 AND 60 OR core.has_hidden_chars(lbl) THEN
      RAISE EXCEPTION 'hesap kalemi gecersiz' USING ERRCODE = '22023';
    END IF;
    v := (it ->> 'v')::numeric;
    IF m = 'money' THEN
      IF v < 0 OR v > 100000000 THEN RAISE EXCEPTION 'tutar 0 ile 100 milyon TL arasinda olmali' USING ERRCODE = '22023'; END IF;
      money := money + round(v * 100); n_money := n_money + 1;
      calc := calc || jsonb_build_object('label', lbl, 'kurus', round(v * 100)::bigint);
    ELSIF m = 'qty' THEN
      IF v <= 0 OR v > 1000000 THEN RAISE EXCEPTION 'adet 0 ile 1 milyon arasinda olmali' USING ERRCODE = '22023'; END IF;
      qty := qty * v; n_qty := n_qty + 1;
      calc := calc || jsonb_build_object('label', lbl, 'qty', v);
    ELSE
      IF v < 0 OR v > 100 THEN RAISE EXCEPTION 'oran yuzde 0 ile 100 arasinda olmali' USING ERRCODE = '22023'; END IF;
      IF m = 'rate_add' THEN adds := adds || jsonb_build_object('label', lbl, 'v', v); r_add := r_add + v;
      ELSE subs := subs || jsonb_build_object('label', lbl, 'v', v); END IF;
    END IF;
  END LOOP;
  IF n_money = 0 THEN
    calc := '[]';   -- tutarsiz belge: hesap yok (adet ya da oran tek basina bir sey ifade etmez)
    RETURN;
  END IF;
  gross := round(money * qty);
  IF gross > 10000000000 THEN RAISE EXCEPTION 'toplam cok buyuk' USING ERRCODE = '22023'; END IF;
  IF n_money > 1 OR n_qty > 0 OR jsonb_array_length(adds) + jsonb_array_length(subs) > 0 THEN
    net := CASE WHEN p_included AND r_add > 0 THEN round(gross * 100 / (100 + r_add)) ELSE gross END;
    calc := calc || jsonb_build_object('label', CASE WHEN p_included AND r_add > 0 THEN 'Ara toplam (oranlar hariç)'
                                                     ELSE 'Ara toplam' END, 'kurus', net::bigint, 'sum', true);
  ELSE
    net := gross;
  END IF;
  total := net;
  left_ := gross - net;   -- dahil ise oranlarin toplami; yuvarlama farki son orana yazilir
  FOR it IN SELECT * FROM jsonb_array_elements(adds) LOOP
    i := i + 1;
    a := CASE WHEN p_included AND i = jsonb_array_length(adds) THEN left_ ELSE round(net * (it ->> 'v')::numeric / 100) END;
    left_ := left_ - a; total := total + a;
    calc := calc || jsonb_build_object('label', (it ->> 'label') || ' %' || trim_scale((it ->> 'v')::numeric), 'kurus', a::bigint);
  END LOOP;
  FOR it IN SELECT * FROM jsonb_array_elements(subs) LOOP
    a := round(net * (it ->> 'v')::numeric / 100);
    total := total - a;
    calc := calc || jsonb_build_object('label', (it ->> 'label') || ' %' || trim_scale((it ->> 'v')::numeric), 'kurus', (-a)::bigint);
  END LOOP;
  calc := calc || jsonb_build_object('label', 'Toplam', 'kurus', total::bigint, 'sum', true);
END $$;

-- Belge kes (işin sahibi). Aynı iş için ikinci çağrı ilk belgeyi döndürür.
CREATE OR REPLACE FUNCTION core.doc_issue(p_intent uuid, p_action text, p_title text, p_fields jsonb,
                                          p_amounts jsonb, p_included boolean, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_id   uuid;
  v_year smallint := extract(year FROM now() AT TIME ZONE 'Europe/Istanbul')::smallint;
  v_seq  integer;
  v_calc record;
  f      jsonb;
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
  IF p_fields IS NULL OR jsonb_typeof(p_fields) <> 'array' OR jsonb_array_length(p_fields) > 12 THEN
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
  v_calc := core.doc_calc(coalesce(p_amounts, '[]'), coalesce(p_included, false));
  -- Sira: kisi + islem + yil; ayni anda kesilen iki belge ayni numarayi alamaz
  PERFORM pg_advisory_xact_lock(hashtextextended(v_me::text || '/' || p_action || '/' || v_year, 62));
  SELECT coalesce(max(d.seq), 0) + 1 INTO v_seq FROM core.documents d
   WHERE d.owner_id = v_me AND d.action = p_action AND d.year = v_year;
  INSERT INTO core.documents (owner_id, intent_id, action, title, year, seq, fields, calc, total_kurus, note)
  VALUES (v_me, p_intent, p_action, btrim(p_title), v_year, v_seq, p_fields, v_calc.calc, v_calc.total, p_note)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- İptal (sahibi; bir kez). Paylaşılmış bağlantı açık kalır ve belgeyi "iptal" olarak gösterir.
CREATE OR REPLACE FUNCTION core.doc_void(p_id uuid, p_reason text) RETURNS timestamptz
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_at timestamptz;
BEGIN
  IF p_reason IS NOT NULL AND (length(p_reason) NOT BETWEEN 1 AND 120 OR core.has_hidden_chars(p_reason)) THEN
    RAISE EXCEPTION 'neden gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT voided_at INTO v_at FROM core.documents WHERE id = p_id AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'belge bulunamadi' USING ERRCODE = 'P0002'; END IF;
  IF v_at IS NOT NULL THEN RETURN v_at; END IF;
  UPDATE core.documents SET voided_at = now(), void_reason = p_reason WHERE id = p_id;
  RETURN now();
END $$;

-- Paylaşım bağlantısı (sahibi). Yenisi eskisini geçersiz kılar; NULL bağlantıyı kapatır.
CREATE OR REPLACE FUNCTION core.doc_link(p_id uuid, p_hash bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_hash IS NOT NULL AND octet_length(p_hash) <> 32 THEN
    RAISE EXCEPTION 'baglanti gecersiz' USING ERRCODE = '22023';
  END IF;
  UPDATE core.documents SET token_hash = p_hash WHERE id = p_id AND owner_id = core.current_owner();
  IF NOT FOUND THEN RAISE EXCEPTION 'belge bulunamadi' USING ERRCODE = 'P0002'; END IF;
END $$;

-- Bağlantıyla okuma (oturumsuz). Sahibin kimliği dönmez; belgede ne yazıyorsa o görünür.
CREATE OR REPLACE FUNCTION core.doc_peek(p_hash bytea)
RETURNS TABLE (title text, year smallint, seq integer, fields jsonb, calc jsonb, total_kurus bigint, note text,
               created_at timestamptz, voided_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT d.title, d.year, d.seq, d.fields, d.calc, d.total_kurus, d.note, d.created_at, d.voided_at
    FROM core.documents d WHERE d.token_hash = p_hash AND p_hash IS NOT NULL
$$;

REVOKE ALL ON FUNCTION core.doc_calc(jsonb, boolean), core.doc_issue(uuid, text, text, jsonb, jsonb, boolean, text),
  core.doc_void(uuid, text), core.doc_link(uuid, bytea), core.doc_peek(bytea), core.document_guard() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.doc_calc(jsonb, boolean), core.doc_issue(uuid, text, text, jsonb, jsonb, boolean, text),
  core.doc_void(uuid, text), core.doc_link(uuid, bytea), core.doc_peek(bytea) TO n3_app;

COMMIT;
