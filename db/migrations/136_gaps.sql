-- =============================================================================
-- 136 — Sistemin yapamadığı işler (eksikler).
--
-- Anayasa'nın tek kuralı: sistem başkasına zarar veren ya da kanuna aykırı bir işi yapmaz ve geri kalan her şeyi yapabilmek için kendini
-- geliştirir. Neyi geliştireceği tahminle değil buradan bulunur: yapılamayan her iş bir satır olur, kaç farklı kişinin yaşadığı sayılır.
--   * İşaretler ve kararlar kodda değil db/seed/gaps.json'dadır.
--   * Ad (label) kişisel bilgiden arındırılmış kısa bir iş adıdır (app/gaps.py); özel nitelikli konuda metin hiç yazılmaz.
--   * Aynı işin farklı söylenişleri (yazımı yakın adlar) tek satırda toplanır.
--   * Kim yaşadı (gap_hits) yalnız sayım içindir ve bir yıl sonra silinir; yönetici kişiyi görmez, yalnız sayıyı görür.
--   * Sistem eksikleri kendisi gruplar, nedenini bulur ve çözüm önerir (gap_fixes; app/gaps.py: think). Yönetici liste ayıklamaz,
--     yalnız çözüme bakıp karar verir. "Artık yapılıyor" denen eksik yeniden yaşanırsa kendiliğinden açılır.
--
-- Çalıştırma (depo klasöründen, 135'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/136_gaps.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Sistemin bulduğu neden ve çözüm: aynı şeyi eksik kalan işler tek önerinin altında toplanır
CREATE TABLE IF NOT EXISTS core.gap_fixes (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  title      text NOT NULL CHECK (length(title) BETWEEN 2 AND 160),
  cause      text NOT NULL CHECK (length(cause) BETWEEN 2 AND 600),
  solution   text NOT NULL CHECK (length(solution) BETWEEN 2 AND 1200),
  way        text NOT NULL CHECK (way ~ '^[a-z][a-z0-9_]{1,39}$'),       -- nasıl çözülür: sözlük db/seed/gaps.json
  status     text NOT NULL DEFAULT 'open' CHECK (status ~ '^[a-z][a-z0-9_]{1,39}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid,
  decided_at timestamptz
);

CREATE TABLE IF NOT EXISTS core.gaps (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  signal     text NOT NULL CHECK (signal ~ '^[a-z][a-z0-9_]{1,39}$'),
  key        text NOT NULL CHECK (length(key) BETWEEN 2 AND 160),     -- sadeleştirilmiş ad: aynı iş tek satır
  label      text NOT NULL CHECK (length(label) BETWEEN 2 AND 160),
  fix_id     uuid REFERENCES core.gap_fixes(id) ON DELETE SET NULL,   -- boş: henüz incelenmedi
  first_at   timestamptz NOT NULL DEFAULT now(),
  last_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (signal, key)
);
CREATE INDEX IF NOT EXISTS gaps_key_idx ON core.gaps USING gin (key extensions.gin_trgm_ops);

CREATE TABLE IF NOT EXISTS core.gap_hits (
  gap_id    uuid NOT NULL REFERENCES core.gaps(id) ON DELETE CASCADE,
  owner_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id uuid REFERENCES core.intents(id) ON DELETE CASCADE,       -- boş: işe bağlanmamış sohbet
  at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (gap_id, owner_id, intent_id)
);
CREATE INDEX IF NOT EXISTS gap_hits_owner_idx ON core.gap_hits (owner_id, at);
CREATE INDEX IF NOT EXISTS gap_hits_intent_idx ON core.gap_hits (intent_id) WHERE intent_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS gaps_fix_idx ON core.gaps (fix_id);
ALTER TABLE core.gap_fixes ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.gap_fixes FORCE ROW LEVEL SECURITY;
ALTER TABLE core.gaps ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.gaps FORCE ROW LEVEL SECURITY;              -- ilke yok: tablolara yalnız aşağıdaki fonksiyonlarla ulaşılır
ALTER TABLE core.gap_hits ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.gap_hits FORCE ROW LEVEL SECURITY;

-- Eksiği yazar ya da sayar. p_again: bu kararlardan sonra yeniden yaşanan eksik yine açılır. Dönüş: yazıldı mı.
CREATE OR REPLACE FUNCTION core.gap_add(p_signal text, p_key text, p_label text, p_intent uuid, p_again text[]) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_id uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF p_intent IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF (SELECT count(*) FROM core.gap_hits WHERE owner_id = v_me AND at > now() - interval '1 day') >= 30 THEN
    RETURN false;                       -- tek kişi listeyi dolduramaz
  END IF;
  SELECT g.id INTO v_id FROM core.gaps g
   WHERE g.signal = p_signal AND (g.key = p_key OR similarity(g.key, p_key) >= 0.6)
   ORDER BY g.key = p_key DESC, similarity(g.key, p_key) DESC, g.first_at LIMIT 1;
  IF v_id IS NULL THEN
    INSERT INTO core.gaps (signal, key, label) VALUES (p_signal, p_key, p_label)
    ON CONFLICT (signal, key) DO UPDATE SET last_at = now() RETURNING id INTO v_id;
  END IF;
  INSERT INTO core.gap_hits (gap_id, owner_id, intent_id) VALUES (v_id, v_me, p_intent)
  ON CONFLICT (gap_id, owner_id, intent_id) DO UPDATE SET at = now();
  UPDATE core.gaps SET last_at = now() WHERE id = v_id;
  UPDATE core.gap_fixes f SET status = 'open' FROM core.gaps g WHERE g.id = v_id AND f.id = g.fix_id AND f.status = ANY (p_again);
  RETURN true;
END $$;

-- Misafir hesaba birleşince (008) saydığı eksikler de geçer; iki kez sayılmaz.
CREATE OR REPLACE FUNCTION core.gaps_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  INSERT INTO core.gap_hits (gap_id, owner_id, intent_id, at)
  SELECT gap_id, (NEW.attributes ->> 'merged_into')::uuid, intent_id, at FROM core.gap_hits WHERE owner_id = NEW.id
  ON CONFLICT DO NOTHING;
  DELETE FROM core.gap_hits WHERE owner_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS gaps_follow ON core.nodes;
CREATE TRIGGER gaps_follow AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.attributes ? 'merged_into' AND NOT OLD.attributes ? 'merged_into') EXECUTE FUNCTION core.gaps_follow();

-- Süresi son 30 günde sonuçsuz dolan, henüz sayılmamış işler (gece görevi). Yalnız işin türü döner, metni dönmez.
CREATE OR REPLACE FUNCTION core.gaps_expired(p_signal text, p_limit integer DEFAULT 1000)
RETURNS TABLE (owner_id uuid, intent_id uuid, kind text, type text, sensitive boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT i.owner_id, i.id, coalesce(i.constraints ->> 'route', i.kind), i.constraints ->> 'type',
         coalesce((i.constraints ->> 'sensitive_flag')::boolean, false)
    FROM core.intents i
   WHERE i.state NOT IN ('closed', 'failed', 'cancelled')
     AND i.ttl_expires_at <= now() AND i.ttl_expires_at > now() - interval '30 days'
     AND i.kind <> 'offer_booking' AND NOT i.constraints ? 'erased'
     AND NOT EXISTS (SELECT 1 FROM core.gap_hits h JOIN core.gaps g ON g.id = h.gap_id WHERE h.intent_id = i.id AND g.signal = p_signal)
   ORDER BY i.owner_id, i.id LIMIT least(p_limit, 5000)
$$;

-- Bir yıldan eski sayımlar silinir; kimsenin yaşamadığı, karara bağlanmamış eksik de gider.
CREATE OR REPLACE FUNCTION core.gaps_purge() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_n integer;
BEGIN
  DELETE FROM core.gap_hits WHERE at < now() - interval '1 year';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  DELETE FROM core.gaps g WHERE g.last_at < now() - interval '1 year' AND NOT EXISTS (SELECT 1 FROM core.gap_hits h WHERE h.gap_id = g.id);
  DELETE FROM core.gap_fixes f WHERE f.status = 'open' AND NOT EXISTS (SELECT 1 FROM core.gaps g WHERE g.fix_id = f.id);
  RETURN v_n;
END $$;

-- ---------------------------------------------------------------------------
-- Yönetim (katalog yöneticisi): kişi hiçbir yerde görünmez, yalnız sayısı
-- ---------------------------------------------------------------------------
-- Gece incelemesi hangi yöneticinin adına yapılır (model çağrısının kaydı ve bütçesi onundur).
CREATE OR REPLACE FUNCTION core.gaps_reader() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT node_id FROM core.admins WHERE revoked_at IS NULL AND 'catalog' = ANY (roles) ORDER BY node_id LIMIT 1
$$;

-- Yaşanan eksikler, en çok kişinin yaşadığı üstte. p_loose: yalnız henüz incelenmemiş olanlar.
CREATE OR REPLACE FUNCTION core.admin_gaps(p_loose boolean DEFAULT false, p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, signal text, label text, fix_id uuid, people bigint, last_at timestamptz, total bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT g.id, g.signal, g.label, g.fix_id, count(DISTINCT h.owner_id), g.last_at, count(*) OVER ()
    FROM core.gaps g LEFT JOIN core.gap_hits h ON h.gap_id = g.id
   WHERE NOT p_loose OR g.fix_id IS NULL
   GROUP BY g.id
   ORDER BY count(DISTINCT h.owner_id) DESC, g.last_at DESC LIMIT greatest(1, least(p_limit, 300));
END $$;

-- Çözüm önerileri: bu hafta kaç kişi, toplam kaç kişi yaşadı ve hangi istekler.
CREATE OR REPLACE FUNCTION core.admin_gap_fixes(p_closed text[], p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, title text, cause text, solution text, way text, status text, week bigint, people bigint, last_at timestamptz, labels text[], total bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT f.id, f.title, f.cause, f.solution, f.way, f.status, count(DISTINCT h.owner_id) FILTER (WHERE h.at > now() - interval '7 days'),
         count(DISTINCT h.owner_id), max(g.last_at), (array_agg(DISTINCT g.label))[1:6], count(*) OVER ()
    FROM core.gap_fixes f JOIN core.gaps g ON g.fix_id = f.id LEFT JOIN core.gap_hits h ON h.gap_id = g.id
   WHERE NOT f.status = ANY (p_closed)
   GROUP BY f.id
   ORDER BY 7 DESC, 8 DESC, f.id DESC LIMIT greatest(1, least(p_limit, 200));
END $$;

-- Öneriyi yazar ya da yeniler (p_id doluysa) ve eksikleri altına toplar. Karara bağlanmış önerinin metni değişmez, yalnız yeni eksik alır.
CREATE OR REPLACE FUNCTION core.admin_gap_fix_save(p_id uuid, p_title text, p_cause text, p_solution text, p_way text, p_gaps uuid[]) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_id uuid := p_id;
BEGIN
  PERFORM core.admin_need('catalog');
  IF v_id IS NULL THEN
    INSERT INTO core.gap_fixes (title, cause, solution, way) VALUES (p_title, p_cause, p_solution, p_way) RETURNING id INTO v_id;
  ELSE
    UPDATE core.gap_fixes SET title = p_title, cause = p_cause, solution = p_solution, way = p_way WHERE id = v_id AND status = 'open';
  END IF;
  UPDATE core.gaps SET fix_id = v_id WHERE id = ANY (p_gaps) AND EXISTS (SELECT 1 FROM core.gap_fixes WHERE id = v_id);
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION core.admin_gap_decide(p_id uuid, p_status text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('catalog');
BEGIN
  UPDATE core.gap_fixes SET status = p_status, decided_by = v_me, decided_at = now() WHERE id = p_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'oneri bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'gap.decide', 'gap', p_id, NULL, jsonb_build_object('status', p_status));
END $$;

REVOKE ALL ON FUNCTION core.gap_add(text, text, text, uuid, text[]), core.gaps_follow(), core.gaps_expired(text, integer), core.gaps_purge(),
  core.gaps_reader(), core.admin_gaps(boolean, integer), core.admin_gap_fixes(text[], integer),
  core.admin_gap_fix_save(uuid, text, text, text, text, uuid[]), core.admin_gap_decide(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.gap_add(text, text, text, uuid, text[]), core.gaps_expired(text, integer), core.gaps_purge(),
  core.gaps_reader(), core.admin_gaps(boolean, integer), core.admin_gap_fixes(text[], integer),
  core.admin_gap_fix_save(uuid, text, text, text, text, uuid[]), core.admin_gap_decide(uuid, text) TO n3_app;

RESET ROLE;
COMMIT;
