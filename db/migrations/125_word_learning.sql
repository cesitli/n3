-- =============================================================================
-- 125 — Sistem insanların sözünden öğrensin (Anayasa 6, 16.1, 16.2) ve büyük rehberde arama yavaşlamasın.
--
-- 1) Sözden öğrenme: bir iş gerçekleşen bir sonuçla kapanınca anlatımındaki sözcüklerin hangi işlem ve türe çıktığı
--    sayılır. Aynı bağ 5 farklı kişide görülünce yeni gelen herkese ipucu olur (app/agent/wordlearn.py).
--      core.word_use      süren ya da biten işin sözcükleri; kişinindir, sohbeti silinince silinir
--      core.word_learned  yalnız sayı: sözcük, işlem, tür, kaç kişi. Kimlik, iş, zaman ve cümle yoktur
--    Karar sayılmaz, sonuç sayılır: yarım kalan ya da vazgeçilen iş öğretmez. Ad, yer, sayı ve bağlantı yazılmaz; özel
--    nitelikli iş ile "verilerim öğrenmede kullanılmasın" diyen hesap hiç girmez.
-- 2) İl ve kategori aynı indekste: rehber araması büyük ilde bütün kategoriyi değil yalnız o ilin kayıtlarını okur.
--
-- İşletme kayıtlarına yazma, indeks kurulurken birkaç saniye bekler; okuma beklemez.
-- Çalıştırma (124'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/125_word_learning.sql
-- =============================================================================
\set ON_ERROR_STOP on
CREATE EXTENSION IF NOT EXISTS btree_gin WITH SCHEMA extensions;

BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.word_use (
  intent_id uuid NOT NULL REFERENCES core.intents(id) ON DELETE CASCADE,
  word      text NOT NULL CHECK (word ~ '^([a-z]{3,5})?$'),   -- sözcüğün başı; '' = işin kendisi (toplam sayı için)
  action    text,                                             -- sayıldıysa hangi işlem ve tür için
  type      text,
  PRIMARY KEY (intent_id, word)
);
CREATE TABLE IF NOT EXISTS core.word_learned (
  word   text NOT NULL,
  action text NOT NULL,
  type   text NOT NULL,                                       -- '*' = işlemin bütün türleri
  n      integer NOT NULL CHECK (n > 0),                      -- farklı kişi
  PRIMARY KEY (word, action, type)
);
ALTER TABLE core.word_use ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.word_use FORCE ROW LEVEL SECURITY;
ALTER TABLE core.word_learned ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.word_learned FORCE ROW LEVEL SECURITY;       -- ilke yok: uygulama yalnız aşağıdaki işlevlerle

-- Uygulama: yeni açılan işin sözcükleri (yalnız işin sahibi).
CREATE OR REPLACE FUNCTION core.word_observe(p_intent uuid, p_words text[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_n  integer;
BEGIN
  IF v_me IS NULL OR cardinality(p_words) IS NULL OR cardinality(p_words) NOT BETWEEN 1 AND 16
     OR NOT EXISTS (SELECT 1 FROM core.intents i WHERE i.id = p_intent AND i.owner_id = v_me
                       AND NOT coalesce((i.constraints ->> 'sensitive_flag')::boolean, false))
     OR EXISTS (SELECT 1 FROM core.nodes p WHERE p.id = v_me AND coalesce((p.attributes ->> 'dataset_opt_out')::boolean, false)) THEN
    RETURN 0;
  END IF;
  INSERT INTO core.word_use (intent_id, word) SELECT p_intent, w FROM unnest(array_append(p_words, '')) w ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- İş gerçekleşen bir sonuçla kapandı: sözcükleri işin son hâlindeki işlem ve türe sayılır, kişi başına bir kez.
CREATE OR REPLACE FUNCTION core.word_finish() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_type text := NEW.constraints ->> 'type';
BEGIN
  IF coalesce((NEW.constraints ->> 'sensitive_flag')::boolean, false) OR coalesce((NEW.constraints ->> 'consent_model')::boolean, false)
     OR EXISTS (SELECT 1 FROM core.nodes p WHERE p.id = NEW.owner_id AND coalesce((p.attributes ->> 'dataset_opt_out')::boolean, false))
     OR NOT EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = NEW.kind)
     OR NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'outcome'
                AND n.name = NEW.result ->> 'outcome' AND n.attributes ->> 'state' = 'closed'
                AND ((n.attributes ->> 'matched')::boolean OR (n.attributes ->> 'on_platform')::boolean)) THEN
    RETURN NEW;
  END IF;
  INSERT INTO core.word_learned AS l (word, action, type, n)
  SELECT u.word, NEW.kind, t, 1
    FROM core.word_use u, unnest(array_remove(ARRAY['*', v_type], NULL)) t
   WHERE u.intent_id = NEW.id AND u.action IS NULL
     AND NOT EXISTS (SELECT 1 FROM core.intents o JOIN core.word_use x ON x.intent_id = o.id
                      WHERE o.owner_id = NEW.owner_id AND x.word = u.word AND x.action = NEW.kind AND (t = '*' OR x.type = t))
   ORDER BY 1, 2, 3                                           -- aynı anda kapanan işler birbirini kilitlemesin
  ON CONFLICT (word, action, type) DO UPDATE SET n = l.n + 1;
  UPDATE core.word_use SET action = NEW.kind, type = v_type WHERE intent_id = NEW.id AND action IS NULL;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS intents_word_finish ON core.intents;
CREATE TRIGGER intents_word_finish AFTER UPDATE OF result ON core.intents
  FOR EACH ROW WHEN (NEW.result ? 'outcome' AND NOT coalesce(OLD.result ? 'outcome', false))
  EXECUTE FUNCTION core.word_finish();

-- Sohbet silinince kişinin sözcükleri de gider; ortak sayı kimseye bağlı olmadığı için kalır.
CREATE OR REPLACE FUNCTION core.word_forget() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.word_use WHERE intent_id = NEW.id;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS intents_word_forget ON core.intents;
CREATE TRIGGER intents_word_forget AFTER UPDATE OF constraints ON core.intents
  FOR EACH ROW WHEN ((NEW.constraints ? 'erased' OR NEW.constraints ? 'talk_erased_at')
                     AND NEW.constraints IS DISTINCT FROM OLD.constraints)
  EXECUTE FUNCTION core.word_forget();

-- Uygulama: bu sözcüklerle anlatılan işler neye çıktı. En az 5 farklı kişi; sözcük o işe özgü olmalı ("istiyorum" her
-- işte geçer, bir şey söylemez): kullanımının en az yarısı o işte ve bu, işin genel payından belirgin yüksek.
CREATE OR REPLACE FUNCTION core.word_hints(p_words text[])
RETURNS TABLE (action text, type text, n integer, share real, weight real)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH base AS (
    SELECT l.action, l.type, l.n::numeric / sum(l.n) OVER (PARTITION BY l.type = '*') AS p FROM core.word_learned l WHERE l.word = ''
  ), w AS (
    SELECT l.*, l.n::numeric / sum(l.n) OVER (PARTITION BY l.word, l.type = '*') AS p
      FROM core.word_learned l WHERE l.word = ANY (p_words[1:16]) AND l.word <> ''
  )
  SELECT w.action, nullif(w.type, '*'), max(w.n), max(w.p)::real, sum(w.p * ln(1 + w.n))::real AS weight
    FROM w JOIN base b ON b.action = w.action AND b.type = w.type
   WHERE w.n >= 5 AND w.p >= 0.5 AND w.p >= least(1.5 * b.p, 0.9)
     AND EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = w.action AND a.status = 'active')
   GROUP BY w.action, w.type ORDER BY weight DESC, w.action, w.type LIMIT 6
$$;

REVOKE ALL ON core.word_use, core.word_learned FROM PUBLIC;
REVOKE ALL ON FUNCTION core.word_observe(uuid, text[]), core.word_finish(), core.word_forget(), core.word_hints(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.word_observe(uuid, text[]), core.word_hints(text[]) TO n3_app;
GRANT EXECUTE ON FUNCTION core.word_finish(), core.word_forget() TO n3_app, n3_worker;
COMMIT;

BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;
CREATE INDEX IF NOT EXISTS nodes_place_trade_idx ON core.nodes USING gin (city, (attributes -> 'categories'))
  WHERE kind = 'provider' AND source = 'overture' AND status = 'active' AND visibility = 'public';
COMMIT;
