-- =============================================================================
-- 066 — Sponsorlu yer (Anayasa 7.4 ücretli görünürlük; fiyat kalemi 055 `sponsored_slot_day`).
--
-- İşletme yayındaki kendi kaydı (ilan / işletme sayfası) için gün satın alır; hizmet kredisinden her gün için
-- fiyat kuralındaki tutar harcanır (tutarı finans yöneticileri açar, kod tutar bilmez). Satın alınan günlerde
-- kayıt, konusu kullanıcının süren işine uyduğunda öneri alanında "Sponsorlu" etiketiyle gösterilir:
--   - organik öneriyi yerinden çıkarmaz, yanına eklenir; en çok bir sponsorlu öneri gösterilir,
--   - konu uymuyorsa gösterilmez (para ile alakasız yer alınmaz),
--   - vekil sponsorluyu kendi tavsiyesi olarak sunmaz, kullanıcı etiketi ve nedenini görür,
--   - kendi kaydı sahibine gösterilmez ve sayılmaz.
-- Gösterim ve tıklama sayılır (kişiye bağlanmaz); ücret gün başınadır, sayıya bağlı değildir.
-- Satın alınan günler iade edilmez; kayıt yayından kalkarsa gösterim durur.
--
-- Çalıştırma (depo klasöründen, 055'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/066_sponsored.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.sponsorships (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  starts_on   date NOT NULL,
  ends_on     date NOT NULL,
  days        integer NOT NULL CHECK (days BETWEEN 1 AND 30),
  day_kurus   integer NOT NULL CHECK (day_kurus > 0),
  idem_key    text NOT NULL CHECK (length(idem_key) BETWEEN 8 AND 120),
  impressions integer NOT NULL DEFAULT 0 CHECK (impressions >= 0),
  clicks      integer NOT NULL DEFAULT 0 CHECK (clicks >= 0),
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_on = starts_on + days - 1),
  UNIQUE (owner_id, idem_key)
);
CREATE INDEX IF NOT EXISTS sponsorships_live_idx ON core.sponsorships (ends_on, starts_on);
CREATE INDEX IF NOT EXISTS sponsorships_listing_idx ON core.sponsorships (listing_id, ends_on);
ALTER TABLE core.sponsorships ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.sponsorships FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS sponsorships_select ON core.sponsorships;
CREATE POLICY sponsorships_select ON core.sponsorships FOR SELECT TO n3_app
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.sponsorships TO n3_app;   -- yazma yalnız aşağıdaki işlevlerle

-- Satın al: kendi yayındaki kaydı için p_days gün. Her gün için fiyat kuralındaki tutar krediden harcanır
-- (core.credit_charge; kullanıcının gördüğü gün fiyatı güncel değilse N3K04, kredi yetmezse N3K01 ve hiçbir şey
-- yazılmaz). Aynı kayıtta süren sponsorluk varsa yeni günler onun bitişinden sonra başlar. Aynı p_key ikinci
-- kez gelirse ilk satın alma döner.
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
                               'sponsor:' || p_key || ':' || d, 'spend', NULL, NULL);
  END LOOP;
  RETURN v_id;
END $$;

-- Gösterilecek sponsorlu kayıtlar: bugün süren sponsorluğu olan, yayındaki, konusu terimlerden birine uyan
-- (organik öneriyle aynı ölçü: pg_trgm kelime benzerliği), bakanın kendisine ait olmayan ve bakanın işinin karşı
-- tarafındaki (p_side: bakanın tarafı; arayana sunan, sunana arayan) kayıtlar.
-- Sıra: konu benzerliği; eşitlikte az gösterilmiş olan (aynı işletme hep öne çıkmasın).
DROP FUNCTION IF EXISTS core.sponsored_for(text, text[], real, integer);
CREATE OR REPLACE FUNCTION core.sponsored_for(p_q text, p_terms text[], p_side text, p_min real, p_limit integer)
RETURNS TABLE (sponsorship_id uuid, listing_id uuid, name text, attributes jsonb, score real)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH live AS (
    SELECT DISTINCT ON (s.listing_id) s.id, s.listing_id, s.impressions
      FROM core.sponsorships s
     WHERE (now() AT TIME ZONE 'Europe/Istanbul')::date BETWEEN s.starts_on AND s.ends_on
       AND s.owner_id IS DISTINCT FROM core.current_owner()
     ORDER BY s.listing_id, s.ends_on
  )
  SELECT l.id, n.id, n.name, n.attributes,
         greatest(extensions.word_similarity(p_q, coalesce(n.attributes ->> 'topic', n.name)),
                  extensions.word_similarity(coalesce(n.attributes ->> 'topic', n.name), p_q)) AS score
    FROM live l JOIN core.nodes n ON n.id = l.listing_id
   WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND NOT n.attributes ? 'unlisted'
     AND (n.attributes ->> 'expires_at')::timestamptz > now()
     AND n.attributes ->> 'side' IS DISTINCT FROM p_side
     AND EXISTS (SELECT 1 FROM unnest(p_terms) t
                  WHERE extensions.word_similarity(t, coalesce(n.attributes ->> 'topic', n.name)) >= p_min)
     AND greatest(extensions.word_similarity(p_q, coalesce(n.attributes ->> 'topic', n.name)),
                  extensions.word_similarity(coalesce(n.attributes ->> 'topic', n.name), p_q)) >= p_min
   ORDER BY score DESC, l.impressions
   LIMIT least(greatest(coalesce(p_limit, 1), 1), 5)
$$;

-- Sayım (kişiye bağlanmaz). Sahibi kendi kaydını görünce sayılmaz.
CREATE OR REPLACE FUNCTION core.sponsor_seen(p_ids uuid[]) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.sponsorships SET impressions = impressions + 1
   WHERE id = ANY(p_ids[1:5]) AND owner_id IS DISTINCT FROM core.current_owner()
$$;

CREATE OR REPLACE FUNCTION core.sponsor_click(p_id uuid) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.sponsorships SET clicks = clicks + CASE WHEN owner_id IS DISTINCT FROM core.current_owner() THEN 1 ELSE 0 END
   WHERE id = p_id AND (now() AT TIME ZONE 'Europe/Istanbul')::date BETWEEN starts_on AND ends_on + 1
  RETURNING listing_id
$$;

REVOKE ALL ON FUNCTION core.sponsor_buy(uuid, integer, integer, text), core.sponsored_for(text, text[], text, real, integer),
  core.sponsor_seen(uuid[]), core.sponsor_click(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.sponsor_buy(uuid, integer, integer, text), core.sponsored_for(text, text[], text, real, integer),
  core.sponsor_seen(uuid[]), core.sponsor_click(uuid) TO n3_app;

COMMIT;
