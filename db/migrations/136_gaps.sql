-- =============================================================================
-- 136 — Sistemin yapamadığı işler (eksikler).
--
-- Anayasa'nın tek kuralı: sistem başkasına zarar veren ya da kanuna aykırı bir işi yapmaz ve geri kalan her şeyi yapabilmek için kendini
-- geliştirir. Neyi geliştireceği tahminle değil buradan bulunur: yapılamayan her iş bir satır olur, kaç farklı kişinin yaşadığı sayılır.
--   * İşaretler ve kararlar kodda değil db/seed/gaps.json'dadır.
--   * Ad (label) kişisel bilgiden arındırılmış kısa bir iş adıdır (app/gaps.py); özel nitelikli konuda metin hiç yazılmaz.
--   * Aynı işin farklı söylenişleri (yazımı yakın adlar) tek satırda toplanır.
--   * Kim yaşadı (gap_hits) yalnız sayım içindir ve bir yıl sonra silinir; yönetici kişiyi görmez, yalnız sayıyı görür.
--   * "Artık yapılıyor" denen eksik yeniden yaşanırsa kendiliğinden açılır.
--
-- Çalıştırma (depo klasöründen, 135'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/136_gaps.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.gaps (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  signal     text NOT NULL CHECK (signal ~ '^[a-z][a-z0-9_]{1,39}$'),
  key        text NOT NULL CHECK (length(key) BETWEEN 2 AND 160),     -- sadeleştirilmiş ad: aynı iş tek satır
  label      text NOT NULL CHECK (length(label) BETWEEN 2 AND 160),
  status     text NOT NULL DEFAULT 'open' CHECK (status ~ '^[a-z][a-z0-9_]{1,39}$'),
  first_at   timestamptz NOT NULL DEFAULT now(),
  last_at    timestamptz NOT NULL DEFAULT now(),
  decided_by uuid,
  decided_at timestamptz,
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
  UPDATE core.gaps SET last_at = now(),
                       status = CASE WHEN status = ANY (p_again) THEN 'open' ELSE status END
   WHERE id = v_id;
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
  DELETE FROM core.gaps g WHERE g.status = 'open' AND g.last_at < now() - interval '1 year'
     AND NOT EXISTS (SELECT 1 FROM core.gap_hits h WHERE h.gap_id = g.id);
  RETURN v_n;
END $$;

-- ---------------------------------------------------------------------------
-- Yönetim (katalog yöneticisi): en çok kişinin yaşadığı üstte
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_gaps(p_closed text[], p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, signal text, label text, status text, people bigint, first_at timestamptz, last_at timestamptz, total bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT g.id, g.signal, g.label, g.status, count(DISTINCT h.owner_id), g.first_at, g.last_at, count(*) OVER ()
    FROM core.gaps g LEFT JOIN core.gap_hits h ON h.gap_id = g.id
   WHERE NOT g.status = ANY (p_closed)
   GROUP BY g.id
   ORDER BY count(DISTINCT h.owner_id) DESC, g.last_at DESC LIMIT greatest(1, least(p_limit, 200));
END $$;

CREATE OR REPLACE FUNCTION core.admin_gap_decide(p_id uuid, p_status text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('catalog');
BEGIN
  UPDATE core.gaps SET status = p_status, decided_by = v_me, decided_at = now() WHERE id = p_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'eksik bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'gap.decide', 'gap', p_id, NULL, jsonb_build_object('status', p_status));
END $$;

REVOKE ALL ON FUNCTION core.gap_add(text, text, text, uuid, text[]), core.gaps_follow(), core.gaps_expired(text, integer),
  core.gaps_purge(), core.admin_gaps(text[], integer), core.admin_gap_decide(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.gap_add(text, text, text, uuid, text[]), core.gaps_expired(text, integer),
  core.gaps_purge(), core.admin_gaps(text[], integer), core.admin_gap_decide(uuid, text) TO n3_app;

RESET ROLE;
COMMIT;
