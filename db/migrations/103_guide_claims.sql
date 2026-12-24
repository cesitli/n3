-- =============================================================================
-- 103 — Rehberdeki işletme işlem yapılabilir: sahibi üstlenir, tamamlanan iş puan bırakır (Anayasa 13.18, v1.31).
--
-- Rehberdeki (açık veri, 004/101) işletme bugüne kadar yalnız okunan bir satırdı. Bu dosya üç şey ekler; yeni tablo yok:
--
--   1. Üstlenme: 'runs_place' kenarı (üstlenen kişi ya da kurum → rehberdeki işletme). Kanıt üçtür:
--        phone  : listedeki numara, kişinin zaten doğrulanmış numarasıdır; hemen etkin olur.
--        code   : listedeki cep numarasına giden kod girildi; hemen etkin olur.
--        review : ikisi de yoksa 'proposed' kalır; güven yöneticisi listedeki numarayı arayıp başvuru kodunu sorar.
--      Bir işletmeyi aynı anda tek hesap üstlenir. Kenarı uygulama rolü doğrudan yazamaz (tetik), yalnız bu fonksiyonlar.
--   2. Yorum kaynağı 'match': teklifle başlayan ve adımları iki tarafça onaylanıp kapanan iş (035), o işin
--      işletmesine puan bırakır. Puan rehberdeki düğüme yazılır; işletme üstlenilip sayfası yayınlanınca sayfada da
--      görünür ve sahibi yanıtlar.
--   3. Sahibi rehber satırını gizleyebilir.
--
-- Rehber yenilenince (101) düğümün kimliği değişmez: ad, telefon, adres kaynaktan güncellenir; üstlenme, gizleme ve
-- puanlar düğümün attributes alanında durmadığı için yerinde kalır.
--
-- Çalıştırma (102'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/103_guide_claims.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Üstlenme
-- ---------------------------------------------------------------------------
CREATE UNIQUE INDEX IF NOT EXISTS edges_runs_place_idx ON core.edges (target_id) WHERE role = 'runs_place' AND status = 'active';
CREATE INDEX IF NOT EXISTS edges_runs_place_job_idx ON core.edges ((attributes ->> 'intent_id')) WHERE role = 'runs_place';
CREATE INDEX IF NOT EXISTS edges_runs_place_wait_idx ON core.edges (created_at) WHERE role = 'runs_place' AND status = 'proposed';

CREATE OR REPLACE FUNCTION core.guard_runs_place() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT pg_has_role(current_user, 'n3_admin', 'MEMBER') THEN
    RAISE EXCEPTION 'isletme ustlenme yalniz tanimli fonksiyonla yazilir' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS edges_guard_runs_place ON core.edges;
CREATE TRIGGER edges_guard_runs_place BEFORE INSERT OR UPDATE ON core.edges
  FOR EACH ROW WHEN (NEW.role = 'runs_place') EXECUTE FUNCTION core.guard_runs_place();
DROP TRIGGER IF EXISTS edges_guard_runs_place_out ON core.edges;
CREATE TRIGGER edges_guard_runs_place_out BEFORE UPDATE ON core.edges
  FOR EACH ROW WHEN (OLD.role = 'runs_place' AND NEW.role <> 'runs_place') EXECUTE FUNCTION core.guard_runs_place();

-- Üstlenen: oturumdaki kişi ya da adına çalıştığı kurum (yönetme yetkisiyle). Dönen kişi, telefonu denetlenecek kişidir.
CREATE OR REPLACE FUNCTION core.guide_person() RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_act uuid := core.current_actor();
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_act IS NOT NULL AND v_act <> v_me
     AND NOT coalesce((SELECT (a.def ->> 'manage')::boolean FROM core.org_actor() a), false) THEN
    RAISE EXCEPTION 'ustlenme: kurumu yonetme yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN coalesce(v_act, v_me);
END $$;

-- İç: üstlenme benim mi? Sayfası kuruma taşındıysa (040) işletme de kurumundur.
CREATE OR REPLACE FUNCTION core.guide_is_mine(e core.edges) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT i.owner_id FROM core.intents i WHERE i.id::text = e.attributes ->> 'intent_id'), e.owner_id) = core.current_owner()
$$;

-- İşletmeyi üstlen. p_phone_hmac: listedeki numaranın özeti (uygulama hesaplar; numara yoksa NULL).
-- p_way NULL: yalnız kendi numarasıyla dener. Dönüş: active | proposed | choose (başka bir yol seçilmeli).
CREATE OR REPLACE FUNCTION core.guide_claim(p_place uuid, p_phone_hmac bytea, p_way text DEFAULT NULL) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_person uuid := core.guide_person();
  v_n      core.nodes;
  v_e      core.edges;
  v_proof  text;
BEGIN
  IF p_way IS NOT NULL AND p_way NOT IN ('code', 'review') OR octet_length(p_phone_hmac) <> 32 THEN
    RAISE EXCEPTION 'ustlenme: gecersiz istek' USING ERRCODE = '22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_person AND kind = 'phone' AND verified_at IS NOT NULL) THEN
    RAISE EXCEPTION 'ustlenme: once numarani dogrula' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_n FROM core.nodes WHERE id = p_place AND kind = 'provider' AND source = 'overture'
     AND visibility = 'public' AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'ustlenme: isletme bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT * INTO v_e FROM core.edges WHERE target_id = p_place AND role = 'runs_place' AND status = 'active';
  IF FOUND THEN
    IF core.guide_is_mine(v_e) THEN RETURN 'active'; END IF;
    RAISE EXCEPTION 'ustlenme: baska hesapta' USING ERRCODE = '23505';
  END IF;

  IF p_phone_hmac IS NOT NULL THEN
    IF EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_person AND kind = 'phone' AND value_hmac = p_phone_hmac
                  AND verified_at IS NOT NULL) THEN
      v_proof := 'phone';
    ELSIF p_way = 'code' THEN
      -- Kanıt: bu hesap, bu işletme için bu numaraya giden kodu son 10 dakikada doğru girdi; bir kez kullanılır.
      UPDATE core.auth_tokens SET revoked_at = now()
       WHERE owner_id = v_person AND token_type = 'otp' AND meta ->> 'phone' = encode(p_phone_hmac, 'hex')
         AND meta ->> 'place' = p_place::text AND used_at > now() - interval '10 minutes' AND revoked_at IS NULL;
      IF FOUND THEN v_proof := 'code'; END IF;
    END IF;
  END IF;
  IF p_way = 'code' AND v_proof IS NULL THEN
    RAISE EXCEPTION 'ustlenme: dogrulama yok' USING ERRCODE = '28000';
  END IF;
  SELECT * INTO v_e FROM core.edges WHERE source_id = v_me AND target_id = p_place AND role = 'runs_place' AND status = 'proposed';
  IF v_proof IS NULL AND p_way IS NULL THEN
    RETURN CASE WHEN v_e.id IS NULL THEN 'choose' ELSE 'proposed' END;
  END IF;
  IF v_proof IS NULL AND v_e.id IS NULL
     AND (SELECT count(*) FROM core.edges WHERE owner_id = v_me AND role = 'runs_place' AND created_at > now() - interval '1 day') >= 5 THEN
    RAISE EXCEPTION 'ustlenme: gunluk sinir' USING ERRCODE = '54000';
  END IF;
  IF v_e.id IS NULL THEN
    INSERT INTO core.edges (owner_id, source_id, target_id, role, status, attributes)
    VALUES (v_me, v_me, p_place, 'runs_place', CASE WHEN v_proof IS NULL THEN 'proposed' ELSE 'active' END,
            jsonb_build_object('proof', coalesce(v_proof, 'review'), 'by', v_person));
  ELSIF v_proof IS NOT NULL THEN
    UPDATE core.edges SET status = 'active', attributes = attributes || jsonb_build_object('proof', v_proof) WHERE id = v_e.id;
  ELSE
    RETURN 'proposed';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', CASE WHEN v_proof IS NULL THEN 'place_claim_asked' ELSE 'place_claimed' END,
          jsonb_build_object('place_id', p_place, 'proof', coalesce(v_proof, 'review')));
  RETURN CASE WHEN v_proof IS NULL THEN 'proposed' ELSE 'active' END;
END $$;

-- Üstlenen, sayfa kurulumunu işletmeye bağlar (iş kendisinin olmalı) ya da rehber satırını gizler / geri açar.
CREATE OR REPLACE FUNCTION core.guide_set(p_place uuid, p_intent uuid DEFAULT NULL, p_hidden boolean DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  PERFORM core.guide_person();
  IF p_intent IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  UPDATE core.edges SET attributes = attributes || jsonb_strip_nulls(jsonb_build_object('intent_id', p_intent, 'hidden', p_hidden))
   WHERE target_id = p_place AND role = 'runs_place' AND status = 'active' AND core.guide_is_mine(edges);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'ustlenme: isletme sende degil' USING ERRCODE = 'P0002';
  END IF;
  IF p_hidden IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (v_me, 'user', 'app', 'internal', CASE WHEN p_hidden THEN 'place_hidden' ELSE 'place_shown' END,
            jsonb_build_object('place_id', p_place));
  END IF;
END $$;

-- Benim üstlenme durumum ve (varsa) sayfa kurulumumun kimliği.
CREATE OR REPLACE FUNCTION core.guide_mine(p_place uuid)
RETURNS TABLE (status text, proof text, intent_id uuid, hidden boolean, ref text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT e.status, e.attributes ->> 'proof', i.id, coalesce((e.attributes ->> 'hidden')::boolean, false), upper(right(e.id::text, 6))
    FROM core.edges e LEFT JOIN core.intents i ON i.id::text = e.attributes ->> 'intent_id'
                       AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled')
   WHERE core.guide_is_mine(e) AND e.target_id = p_place AND e.role = 'runs_place' AND e.status <> 'revoked'
   ORDER BY e.status = 'active' DESC LIMIT 1
$$;

-- Bu sayfa işinin rehberdeki işletmesi (sahibi kurulum ekranından açar; gizlediyse oradan geri açar).
CREATE OR REPLACE FUNCTION core.guide_job(p_intent uuid) RETURNS TABLE (id uuid, name text, hidden boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.id, p.name, coalesce((e.attributes ->> 'hidden')::boolean, false)
    FROM core.edges e JOIN core.nodes p ON p.id = e.target_id AND p.visibility = 'public' AND p.status = 'active'
   WHERE e.role = 'runs_place' AND e.status = 'active' AND e.attributes ->> 'intent_id' = p_intent::text AND core.guide_is_mine(e)
   LIMIT 1
$$;

-- İç: işletmeyi şu an yürüten hesap ve yayındaki sayfası. Sayfa kuruma taşınınca (040) sahibi kurumdur.
CREATE OR REPLACE FUNCTION core.guide_runner(p_place uuid, OUT o_owner uuid, OUT o_listing uuid, OUT o_hidden boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(i.owner_id, e.owner_id), l.id, coalesce((e.attributes ->> 'hidden')::boolean, false)
    FROM core.edges e
    LEFT JOIN core.intents i ON i.id::text = e.attributes ->> 'intent_id'
    LEFT JOIN core.nodes l ON l.id::text = i.constraints ->> 'listing_id' AND l.owner_id = i.owner_id AND l.kind = 'listing'
                          AND l.visibility = 'public' AND l.status = 'active' AND NOT l.attributes ? 'unlisted'
                          AND (l.attributes ->> 'expires_at')::timestamptz > now()
   WHERE e.target_id = p_place AND e.role = 'runs_place' AND e.status = 'active' LIMIT 1
$$;

-- Herkese açık özet: üstlenilmiş mi, yayındaki sayfası, gizli mi, puanı. Kimin üstlendiği dönmez.
CREATE OR REPLACE FUNCTION core.guide_info(p_ids uuid[])
RETURNS TABLE (id uuid, claimed boolean, listing_id uuid, hidden boolean, n integer, avg numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.id, g.o_owner IS NOT NULL, g.o_listing, coalesce(g.o_hidden, false), r.n, r.avg
    FROM unnest(p_ids[1:100]) p(id)
    LEFT JOIN LATERAL core.guide_runner(p.id) g ON true
    CROSS JOIN LATERAL (SELECT count(*)::int AS n, round(avg(v.rating), 1) AS avg FROM core.reviews v
                         WHERE v.listing_id IN (p.id, g.o_listing) AND v.status = 'visible') r
$$;

-- ---------------------------------------------------------------------------
-- 2. Yönetici (güven alanı): listedeki numarayı arar, başvuru kodunu sorar
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_claims(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, place_id uuid, name text, city text, district text, phone text, address text, website text,
               ref text, status text, proof text, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT e.id, p.id, p.name, p.city, p.district, p.attributes ->> 'phone', p.attributes ->> 'address', p.attributes ->> 'website',
         upper(right(e.id::text, 6)), e.status, e.attributes ->> 'proof', e.created_at
    FROM core.edges e JOIN core.nodes p ON p.id = e.target_id
   WHERE e.role = 'runs_place' AND (e.status = 'proposed' OR (e.status = 'active' AND e.updated_at > now() - interval '30 days'))
   ORDER BY e.status = 'proposed' DESC, CASE WHEN e.status = 'proposed' THEN e.created_at END, e.updated_at DESC
   LIMIT greatest(1, least(p_limit, 200));
END $$;

CREATE OR REPLACE FUNCTION core.admin_claim_decide(p_id uuid, p_action text, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  v_e  core.edges;
  v_st text := CASE p_action WHEN 'accept' THEN 'active' WHEN 'reject' THEN 'revoked' WHEN 'revoke' THEN 'revoked' END;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 OR v_st IS NULL THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_e FROM core.edges WHERE id = p_id AND role = 'runs_place' FOR UPDATE;
  IF v_e.id IS NULL OR v_e.status <> (CASE p_action WHEN 'revoke' THEN 'active' ELSE 'proposed' END) THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_e.owner_id = v_me OR v_e.attributes ->> 'by' = v_me::text
     OR EXISTS (SELECT 1 FROM core.org_members WHERE org_id = v_e.owner_id AND person_id = v_me AND status <> 'revoked') THEN
    RAISE EXCEPTION 'kendi isinde karar veremezsin' USING ERRCODE = '42501';
  END IF;
  IF v_st = 'active' AND EXISTS (SELECT 1 FROM core.edges WHERE target_id = v_e.target_id AND role = 'runs_place' AND status = 'active') THEN
    RAISE EXCEPTION 'isletme baska hesapta' USING ERRCODE = '23505';
  END IF;
  UPDATE core.edges SET status = v_st, attributes = attributes || jsonb_build_object('reason', btrim(p_reason)) WHERE id = p_id;
  PERFORM core.admin_write_log(v_me, 'claim.' || p_action, 'place', v_e.target_id, btrim(p_reason), jsonb_build_object('claim', p_id));
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_e.owner_id, 'system', 'app', 'internal',
          CASE p_action WHEN 'accept' THEN 'place_claimed' WHEN 'reject' THEN 'place_claim_rejected' ELSE 'place_claim_revoked' END,
          jsonb_build_object('place_id', v_e.target_id, 'reason', btrim(p_reason)));
  RETURN v_st;
END $$;

-- ---------------------------------------------------------------------------
-- 3. Tamamlanan işten puan ('match')
-- ---------------------------------------------------------------------------
ALTER TABLE core.reviews DROP CONSTRAINT IF EXISTS reviews_source_check;
ALTER TABLE core.reviews ADD CONSTRAINT reviews_source_check CHECK (source IN ('booking', 'order', 'match'));

-- İşin rehberdeki işletmesi: iki tarafın onayıyla kapanmış ve seçilen teklif rehberden gelen bir işletmeninse.
CREATE OR REPLACE FUNCTION core.match_place(p_intent uuid, OUT place_id uuid, OUT done_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p.id, (i.result ->> 'at')::timestamptz
    FROM core.intents i
    JOIN core.nodes c ON c.owner_id = i.owner_id AND c.id::text = i.result #>> '{quote,provider_node_id}'
    JOIN core.nodes p ON p.id::text = c.attributes ->> 'place_node_id' AND p.kind = 'provider' AND p.source = 'overture'
   WHERE i.id = p_intent AND i.owner_id = core.current_owner() AND i.state = 'closed'
     AND (i.result ->> 'matched')::boolean AND i.result ->> 'declared_by' = 'both'
$$;

-- Müşteri: yorum bırak (013'ün yerine; randevu ve sipariş kuralı aynı). Dönüş: yorum id'si.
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
  v_tell    uuid;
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
  ELSIF p_source = 'match' THEN
    SELECT p.owner_id, p.id, m.done_at INTO v_owner, v_listing, v_done
      FROM core.match_place(p_id) m JOIN core.nodes p ON p.id = m.place_id;
    SELECT o_owner INTO v_tell FROM core.guide_runner(v_listing);
    -- Karşı taraf bağlantıyla, hesapsız onaylar; bu yüzden puanı bırakanın numarası doğrulanmış olmalı ve bir hesap
    -- aynı işletmeye tek puan bırakır. İşletmeyi üstlenen kendi işletmesine puan veremez.
    IF v_listing IS NOT NULL THEN
      IF NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = coalesce(core.current_actor(), v_me) AND kind = 'phone'
                        AND verified_at IS NOT NULL) THEN
        RAISE EXCEPTION 'yorum: once numarani dogrula' USING ERRCODE = '42501';
      END IF;
      IF v_tell IN (v_me, core.current_actor()) OR EXISTS (SELECT 1 FROM core.edges WHERE target_id = v_listing
             AND role = 'runs_place' AND status = 'active' AND attributes ->> 'by' IN (v_me::text, core.current_actor()::text)) THEN
        RAISE EXCEPTION 'yorum: kendi isletmen' USING ERRCODE = '42501';
      END IF;
      PERFORM pg_advisory_xact_lock(hashtextextended(v_me::text || v_listing::text, 103));
      IF EXISTS (SELECT 1 FROM core.reviews WHERE reviewer_id = v_me AND listing_id = v_listing AND source = 'match') THEN
        RAISE EXCEPTION 'bu is icin zaten yorum var' USING ERRCODE = '23505';
      END IF;
    END IF;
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
  IF p_source <> 'match' THEN
    v_tell := v_owner;
  END IF;
  IF v_tell IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (v_tell, 'user', v_me, 'platform', 'inbound', 'review_left',
            jsonb_build_object('review_id', v_id, 'listing_id', v_listing, 'rating', p_rating));
  END IF;
  RETURN v_id;
END $$;

-- İç: bu sayfanın rehberdeki işletmesi (sayfa, üstlenilen işletme için kurulduysa).
CREATE OR REPLACE FUNCTION core.guide_place_of(p_listing uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT e.target_id FROM core.nodes l
    JOIN core.intents i ON i.owner_id = l.owner_id AND i.kind = 'offer_booking' AND i.constraints ->> 'listing_id' = l.id::text
    JOIN core.edges e ON e.role = 'runs_place' AND e.status = 'active' AND e.attributes ->> 'intent_id' = i.id::text
   WHERE l.id = p_listing LIMIT 1
$$;

-- İşletme: yoruma bir kez kısa yanıt. Rehberdeki işletmenin yorumunu, onu üstlenen yanıtlar.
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
  UPDATE core.reviews r SET reply = v_reply, replied_at = now()
   WHERE r.id = p_review AND v_me IS NOT NULL AND r.reply IS NULL AND r.status = 'visible'
     AND (r.owner_id = v_me OR r.source = 'match' AND (SELECT o_owner FROM core.guide_runner(r.listing_id)) = v_me);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'yorum bulunamadi ya da yanitlanmis' USING ERRCODE = 'P0002';
  END IF;
END $$;

-- İşletme: sayfama ve üstlendiğim rehber kaydına gelen yorumlar (yazanın kimliği dönmez). p_listing sayfa ya da rehber kaydı olabilir.
CREATE OR REPLACE FUNCTION core.my_place_reviews(p_listing uuid)
RETURNS TABLE (id uuid, rating smallint, note text, reply text, source text, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT r.id, r.rating, r.note, r.reply, r.source, r.created_at FROM core.reviews r
   WHERE r.status = 'visible' AND r.listing_id IN (p_listing, core.guide_place_of(p_listing), (SELECT o_listing FROM core.guide_runner(p_listing)))
     AND core.current_owner() IN ((SELECT l.owner_id FROM core.nodes l WHERE l.id = p_listing), (SELECT o_owner FROM core.guide_runner(p_listing)))
   ORDER BY r.created_at DESC LIMIT 30
$$;

-- Herkese açık: sayfanın yorumları (yazanın kimliği yok) ve özet. Üstlenilen işletmenin rehberdeyken aldığı puan sayfada
-- da, sayfasının aldığı puan rehberde de sayılır.
CREATE OR REPLACE FUNCTION core.listing_reviews(p_listing uuid, p_limit integer DEFAULT 10)
RETURNS TABLE (rating smallint, note text, reply text, source text, created_at timestamptz, n integer, avg numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH v AS (
    SELECT r.* FROM core.reviews r
     WHERE r.listing_id IN (p_listing, core.guide_place_of(p_listing), (SELECT o_listing FROM core.guide_runner(p_listing)))
       AND r.status = 'visible'
       AND EXISTS (SELECT 1 FROM core.nodes l WHERE l.id = p_listing AND l.visibility = 'public' AND l.status = 'active')
  )
  SELECT v.rating, v.note, v.reply, v.source, date_trunc('day', v.created_at),
         (SELECT count(*) FROM v)::int, (SELECT round(avg(v2.rating), 1) FROM v v2)
    FROM v ORDER BY v.created_at DESC LIMIT least(greatest(p_limit, 1), 50)
$$;

REVOKE ALL ON FUNCTION core.guide_person(), core.guide_claim(uuid, bytea, text), core.guide_set(uuid, uuid, boolean),
  core.guide_mine(uuid), core.guide_is_mine(core.edges), core.guide_job(uuid), core.guide_runner(uuid), core.guide_info(uuid[]), core.admin_claims(integer),
  core.admin_claim_decide(uuid, text, text), core.match_place(uuid), core.guide_place_of(uuid),
  core.my_place_reviews(uuid), core.guard_runs_place() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.guide_claim(uuid, bytea, text), core.guide_set(uuid, uuid, boolean), core.guide_mine(uuid),
  core.guide_job(uuid), core.guide_info(uuid[]), core.admin_claims(integer), core.admin_claim_decide(uuid, text, text), core.match_place(uuid),
  core.my_place_reviews(uuid) TO n3_app;
COMMIT;
