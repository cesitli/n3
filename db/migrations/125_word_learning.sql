-- =============================================================================
-- 125 — Sistem insanların sözünden öğrensin (Anayasa 6, 16.1, 16.2) ve büyük rehberde arama yavaşlamasın.
--
-- 1) Sözden öğrenme: bir iş gerçekleşen bir sonuçla kapanınca anlatımındaki sözcüklerin hangi işlem ve türe çıktığı
--    sayılır. Aynı bağ 5 farklı kişide görülünce yeni gelen herkese ipucu olur (app/agent/wordlearn.py).
--      core.word_use      süren ya da biten işin sözcükleri; kişinindir, sohbeti silinince silinir
--      core.word_learned  yalnız sayı: sözcük, işlem, tür, kaç kişi. Kimlik, iş, zaman ve cümle yoktur
--    Karar sayılmaz, sonuç sayılır: yarım kalan ya da vazgeçilen iş öğretmez. Ad, yer, sayı ve bağlantı yazılmaz; özel
--    nitelikli iş ile "verilerim öğrenmede kullanılmasın" diyen hesap hiç girmez.
-- 2) Sohbetten öğrenme: selam ve hâl hatır yanıtı, kişi sohbeti sürdürdüyse iyi gitmiş sayılır ve modele örnek olur
--    (app/agent/replylearn.py). Kimseye hazır verilmez. 041'in tablosu kullanılır; eski satırların iyi gittiği bilinmediği için
--    sayılmazlar. core.reply_votes aynı kişiyi iki kez saymamak içindir, sohbeti silinince ya da 30 günde silinir.
-- 3) İl ve kategori aynı indekste: rehber araması büyük ilde bütün kategoriyi değil yalnız o ilin kayıtlarını okur. Arama ayrıca
--    her adı değil, yalnız sıraya girebilecek olanların adını inceler; sonuç 123 ile aynıdır.
--
-- İşletme kayıtlarına yazma, indeks kurulurken birkaç saniye bekler; okuma beklemez.
-- Çalıştırma (124'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/125_word_learning.sql
-- =============================================================================
\set ON_ERROR_STOP on
CREATE EXTENSION IF NOT EXISTS btree_gin WITH SCHEMA extensions;
DO $$ BEGIN PERFORM extensions.similarity('a', 'a'); END $$;   -- pg_trgm yüklensin: eşiği aşağıdaki işlevde ayarlanır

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

ALTER TABLE core.reply_pool ADD COLUMN IF NOT EXISTS good integer NOT NULL DEFAULT 0;   -- kaç kişide iyi gitti
CREATE TABLE IF NOT EXISTS core.reply_votes (
  owner_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  k        text NOT NULL,                                     -- mesajın izi (md5), metni değil
  at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, k)
);
ALTER TABLE core.reply_votes ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.reply_votes FORCE ROW LEVEL SECURITY;        -- ilke yok

-- Uygulama: bu mesaja verilen yanıttan sonra kişi sohbeti sürdürdü. Aynı mesaj için kişi başına 30 günde bir kez sayılır.
CREATE OR REPLACE FUNCTION core.reply_worked(p_message text, p_reply text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR length(p_message) NOT BETWEEN 1 AND 160 OR length(p_reply) NOT BETWEEN 1 AND 400 THEN
    RETURN false;
  END IF;
  DELETE FROM core.reply_votes WHERE owner_id = v_me AND at < now() - interval '30 days';
  INSERT INTO core.reply_votes (owner_id, k) VALUES (v_me, md5(p_message)) ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO core.reply_pool AS r (kind, message, reply, good) VALUES ('smalltalk', p_message, p_reply, 1)
  ON CONFLICT (md5(message || chr(1) || reply)) DO UPDATE SET good = r.good + 1;
  RETURN true;
END $$;

-- Uygulama: benzer mesajlarda iyi giden yanıtlar (en çok 3). Benzer mesajlarda en az 5 iyi giden birikmeden boş döner.
CREATE OR REPLACE FUNCTION core.reply_examples(p_message text) RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET pg_trgm.similarity_threshold = 0.3 AS $$
  WITH m AS MATERIALIZED (
    SELECT r.reply, r.good, r.month, similarity(r.message, p_message) AS s FROM core.reply_pool r
     WHERE r.message % p_message AND r.good > 0 AND similarity(r.message, p_message) >= 0.45
  )
  SELECT m.reply FROM m WHERE (SELECT sum(good) FROM m) >= 5
   GROUP BY m.reply ORDER BY sum(m.good) * max(m.s) DESC, max(m.month) DESC, m.reply LIMIT 3
$$;

-- Kişi sohbetini silince oy kayıtları da gider; yanıtlar kimseye bağlı değildir.
CREATE OR REPLACE FUNCTION core.reply_votes_forget() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.reply_votes WHERE owner_id = NEW.owner_id;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS events_reply_votes_forget ON core.events;
CREATE TRIGGER events_reply_votes_forget AFTER INSERT ON core.events
  FOR EACH ROW WHEN (NEW.kind = 'chat_erased') EXECUTE FUNCTION core.reply_votes_forget();

REVOKE ALL ON core.reply_votes FROM PUBLIC;
REVOKE ALL ON FUNCTION core.reply_worked(text, text), core.reply_examples(text), core.reply_votes_forget() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.reply_worked(text, text), core.reply_examples(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.reply_votes_forget() TO n3_app, n3_worker;
COMMIT;

BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;
CREATE INDEX IF NOT EXISTS nodes_place_trade_idx ON core.nodes USING gin (city, (attributes -> 'categories'))
  WHERE kind = 'provider' AND source = 'overture' AND status = 'active' AND visibility = 'public';

-- Rehber araması (123) aynı sonucu daha az işle verir. Büyük ilde yaygın meslekte on binlerce işletme uyar; sürenin çoğu her adın
-- harf harf incelenmesiydi. Önce ada bakmadan sıralanır, yalnız sıraya girebilecek olanların adı incelenir.
CREATE OR REPLACE FUNCTION core.places_find(p_cats text[], p_near text[], p_name text, p_own text, p_avoid text, p_main_first boolean,
                                            p_city text, p_district text, p_not_district text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan SET jit = off AS $$
DECLARE
  v_limit integer := least(p_limit, 500);
  v_named boolean := coalesce(p_name, p_own, p_avoid) IS NOT NULL;
  v_gain  float8 := (coalesce(p_name, p_own) IS NOT NULL)::int + 2 * (p_own IS NOT NULL)::int;    -- ad bir kayda en çok bu kadar puan ekler
BEGIN
  RETURN QUERY
  WITH c AS MATERIALIZED (             -- yere ve kategoriye uyanlar, ada bakmadan puanı (s)
    SELECT x.id, x.name, x.main, CASE WHEN x.main THEN CASE WHEN x.first THEN float8 '5' ELSE float8 '3' END ELSE float8 '1.5' END + x.reach + coalesce(x.conf, 0) AS s
      FROM (SELECT n.id, n.name, n.source_confidence AS conf, (n.attributes -> 'categories') ?| p_cats AS main,
                   p_main_first AND coalesce(n.attributes ->> 'category' = ANY (p_cats), false) AS first,
                   CASE WHEN coalesce((n.attributes ->> 'phone_mobile')::boolean, false) THEN float8 '1' WHEN n.attributes ->> 'phone' <> '' THEN float8 '0.5' ELSE float8 '-2' END AS reach
              FROM core.nodes n
             WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
               AND n.city = p_city AND (n.attributes -> 'categories') ?| (p_cats || p_near)
               AND (p_district IS NULL OR n.district = p_district)
               AND (p_not_district IS NULL OR n.district IS DISTINCT FROM p_not_district)
            OFFSET 0) x                -- alt sorgu açılmaz: kategori ve telefon satır başına bir kez okunur
  ), floor AS (                        -- sıraya girmek için gereken en az puan: önden gidenlerin kesinleşmiş puanlarından
    SELECT t.s FROM (SELECT h.s + CASE WHEN coalesce(h.f ~ p_name, false) OR coalesce(h.f ~ p_own, false) THEN float8 '1' ELSE float8 '0' END
                                + 2 * coalesce(h.f ~ p_own, false)::int AS s
                       FROM (SELECT k.s, core.folded(k.name) AS f
                               FROM (SELECT c.s, c.name FROM c WHERE c.main AND v_named ORDER BY c.s DESC LIMIT 4 * v_limit) k OFFSET 0) h
                      WHERE NOT coalesce(h.f ~ p_avoid, false)) t
     ORDER BY t.s DESC OFFSET greatest(v_limit, 1) - 1 LIMIT 1
  ), f AS MATERIALIZED (               -- adı incelenenler; f bir kez hesaplanır
    SELECT c.*, CASE WHEN v_named THEN core.folded(c.name) END AS f FROM c WHERE c.s + v_gain >= coalesce((SELECT floor.s FROM floor), float8 '-100') - float8 '0.001' OR NOT v_named
  )
  SELECT x.id FROM (SELECT f.id, f.name, f.main, f.s, coalesce(f.f ~ p_own, false) AS own, coalesce(f.f ~ p_name, false) AS named,
                           coalesce(f.f ~ p_avoid, false) AS avoid FROM f) x
   WHERE NOT x.avoid AND (x.main OR x.named OR x.own)
   ORDER BY x.s + CASE WHEN x.main THEN (x.named OR x.own)::int ELSE 0 END + 2.0 * x.own::int DESC, x.name COLLATE "C", x.id
   LIMIT v_limit;
END $$;
COMMIT;
