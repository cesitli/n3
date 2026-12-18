-- =============================================================================
-- 013 — Doğrulanmış yorumlar: yalnız gerçekten tamamlanmış iş sonrası, tek dokunuşla puan ve kısa not.
--
-- Kim yorum bırakabilir: işletmenin ONAYLADIĞI ve saati GEÇMİŞ randevunun ya da TESLİM EDİLMİŞ siparişin
-- müşterisi; her randevu/sipariş için bir kez, iş bittikten sonra 30 gün içinde. Uydurma yorum olmaz.
-- Sayfada yorumu yazanın kimliği görünmez ("Doğrulanmış müşteri · randevu"). İşletme yorumu silemez;
-- her yoruma bir kez kısa yanıt yazabilir. Yorumu yazan kendi yorumunu kaldırabilir.
--
-- Çalıştırma (005 ve 012'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/013_reviews.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.reviews (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme (sayfanın sahibi)
  listing_id  uuid NOT NULL,
  reviewer_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  source      text NOT NULL CHECK (source IN ('booking', 'order')),
  source_id   uuid NOT NULL,
  rating      smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
  note        text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  reply       text CHECK (reply IS NULL OR length(reply) BETWEEN 1 AND 200),
  status      text NOT NULL DEFAULT 'visible' CHECK (status IN ('visible', 'removed')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  replied_at  timestamptz,
  UNIQUE (source, source_id),
  CHECK (reviewer_id <> owner_id),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS reviews_listing_idx ON core.reviews (listing_id, created_at DESC) WHERE status = 'visible';
CREATE INDEX IF NOT EXISTS reviews_reviewer_idx ON core.reviews (reviewer_id);
ALTER TABLE core.reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.reviews FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS reviews_select ON core.reviews;
CREATE POLICY reviews_select ON core.reviews FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR reviewer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.reviews TO n3_app, n3_worker;

-- Müşteri: yorum bırak. Dönüş: yorum id'si.
CREATE OR REPLACE FUNCTION core.leave_review(p_source text, p_id uuid, p_rating integer, p_note text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me      uuid := core.current_owner();
  v_owner   uuid;
  v_listing uuid;
  v_done    timestamptz;
  v_note    text := nullif(btrim(coalesce(p_note, '')), '');
  v_id      uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_rating IS NULL OR p_rating NOT BETWEEN 1 AND 5
     OR (v_note IS NOT NULL AND (length(v_note) > 200 OR core.has_hidden_chars(v_note)
         OR v_note ~* '(https?://|www\.|<\s*[a-z/!?])')) THEN
    RAISE EXCEPTION 'gecersiz yorum' USING ERRCODE = '22023';
  END IF;
  IF p_source = 'booking' THEN
    SELECT owner_id, listing_id, ends_at INTO v_owner, v_listing, v_done FROM core.bookings
     WHERE id = p_id AND customer_id = v_me AND status = 'confirmed' AND ends_at < now();
  ELSIF p_source = 'order' THEN
    SELECT owner_id, listing_id, decided_at INTO v_owner, v_listing, v_done FROM core.shop_orders
     WHERE id = p_id AND customer_id = v_me AND status = 'fulfilled';
  ELSE
    RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
  END IF;
  IF v_owner IS NULL THEN
    RAISE EXCEPTION 'yorum icin tamamlanmis is gerekir' USING ERRCODE = 'P0002';
  END IF;
  IF v_done < now() - interval '30 days' THEN
    RAISE EXCEPTION 'yorum suresi gecti' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.reviews (owner_id, listing_id, reviewer_id, source, source_id, rating, note)
  VALUES (v_owner, v_listing, v_me, p_source, p_id, p_rating, v_note)
  ON CONFLICT (source, source_id) DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    RAISE EXCEPTION 'bu is icin zaten yorum var' USING ERRCODE = '23505';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_owner, 'user', v_me, 'platform', 'inbound', 'review_left',
          jsonb_build_object('review_id', v_id, 'listing_id', v_listing, 'rating', p_rating));
  RETURN v_id;
END $$;

-- İşletme: yoruma bir kez kısa yanıt.
CREATE OR REPLACE FUNCTION core.reply_review(p_review uuid, p_reply text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_reply text := btrim(coalesce(p_reply, ''));
BEGIN
  IF length(v_reply) NOT BETWEEN 1 AND 200 OR core.has_hidden_chars(v_reply)
     OR v_reply ~* '(https?://|www\.|<\s*[a-z/!?])' THEN
    RAISE EXCEPTION 'gecersiz yanit' USING ERRCODE = '22023';
  END IF;
  UPDATE core.reviews SET reply = v_reply, replied_at = now()
   WHERE id = p_review AND owner_id = v_me AND v_me IS NOT NULL AND reply IS NULL AND status = 'visible';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'yorum bulunamadi ya da yanitlanmis' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Yazan: kendi yorumunu kaldırır (işletme kaldıramaz).
CREATE OR REPLACE FUNCTION core.remove_review(p_review uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
BEGIN
  UPDATE core.reviews SET status = 'removed'
   WHERE id = p_review AND reviewer_id = core.current_owner() AND status = 'visible';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'yorum bulunamadi' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- Herkese açık: sayfanın yorumları (yazanın kimliği yok) ve özet.
CREATE OR REPLACE FUNCTION core.listing_reviews(p_listing uuid, p_limit integer DEFAULT 10)
RETURNS TABLE (rating smallint, note text, reply text, source text, created_at timestamptz, n integer, avg numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH v AS (
    SELECT r.* FROM core.reviews r JOIN core.nodes l ON l.id = r.listing_id
     WHERE r.listing_id = p_listing AND r.status = 'visible' AND l.visibility = 'public' AND l.status = 'active'
  )
  SELECT v.rating, v.note, v.reply, v.source, date_trunc('day', v.created_at),
         (SELECT count(*) FROM v)::int, (SELECT round(avg(v2.rating), 1) FROM v v2)
    FROM v ORDER BY v.created_at DESC LIMIT least(greatest(p_limit, 1), 50)
$$;

REVOKE ALL ON FUNCTION core.leave_review(text, uuid, integer, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.reply_review(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.remove_review(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.listing_reviews(uuid, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.leave_review(text, uuid, integer, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.reply_review(uuid, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.remove_review(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.listing_reviews(uuid, integer) TO n3_app;

COMMIT;
