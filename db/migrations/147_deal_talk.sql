-- =============================================================================
-- 147 — Anlaşan iki taraf sitede yazışır, iş bu yazışmadan izlenir.
--
--   1. Konuşma (115) iki yeni kayıtta da vardır: kazanan teklif ("deal") ve ilana ilgi bildirme ("interest"). Numara karşı tarafa
--      verilmez. Oda = kazanan teklifin kimliği: iş sıradakine geçerse (145) onunla yeni bir konuşma olur.
--      deal: 'requester' ilan sahibi, 'provider' kazanan (035'teki adımların tarafları) · interest: 'requester' ilgilenen.
--   2. Koşul değişikliği sözle değil iki onayla olur: taraflardan biri gün, yer, tutar ya da şart önerir ('deal_offer'), öteki kabul
--      eder ya da etmez ('deal_answer'). Hangi koşulların önerilebileceği işlem kaydındadır (`bid.agree`); burada ad yoktur.
--   3. Sıranın kimde olduğu yazışmadan çıkar (core.deal_turn): ilk mesaj, cevap, öneriye cevap, günü belirleme, olup olmadığını
--      söyleme, karşı onay. İlan sahibinin ilk mesajı 144'teki "görüştük" yerine geçer.
--   4. Sırası gelen susarsa hatırlatılır, sonra iki tarafa da yazılır, sonra iş sonuçla kapanır (`bid.follow`: gün): hiç cevap vermeyen
--      kazanan işi bırakmış sayılır ve sıradakine sorulabilir; tek taraf "tamam" dediyse onun sözüyle kapanır; iki taraf da
--      susarsa kimse suçlanmadan kapanır. Kaydında `follow` olmayan işlemde bu süreler işlemez.
--
-- 115, 140, 144 ya da 145 yeniden çalıştırılırsa bu da çalıştırılmalı.
-- Çalıştırma (depo klasöründen, 146'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/147_deal_talk.sql
-- Ardından site yeniden başlatılır.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS agreed jsonb CHECK (agreed IS NULL OR jsonb_typeof(agreed) = 'object');   -- {bid, terms}: iki onaylı koşullar
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS follow_due timestamptz;     -- takip bu anda yeniden bakar
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS follow_key text;            -- hatırlatılan sıra
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS follow_n integer NOT NULL DEFAULT 0;
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS lapsed text;                -- hangi sırada susulduğu için kapandı
CREATE INDEX IF NOT EXISTS biddings_follow_idx ON core.biddings (follow_due) WHERE status = 'won' AND talked_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS events_deal_idx ON core.events ((payload ->> 'room'), created_at)
  WHERE kind IN ('deal_offer', 'deal_answer') AND intent_id IS NULL;

-- Kişinin bu ilandaki en iyi teklifi
CREATE OR REPLACE FUNCTION core.bid_best(p_listing uuid, p_who uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.id FROM core.bids x JOIN core.biddings g ON g.listing_id = x.listing_id WHERE x.listing_id = p_listing AND x.bidder_id = p_who
   ORDER BY CASE g.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC LIMIT 1
$$;

-- ---------------------------------------------------------------------------
-- 1. Konuşmanın tarafları. 115'teki işlev; farkı son iki kayıt türü.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.work_room(p_kind text, p_ref uuid)
RETURNS TABLE (owner_id uuid, customer_id uuid, side text, business text, customer text, ended_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.owner_id, x.customer_id, CASE WHEN x.owner_id = core.current_owner() THEN 'provider' ELSE 'requester' END,
         coalesce(x.title, n.name, 'İşletme'), coalesce(nullif(x.contact ->> 'name', ''), 'Müşteri'), x.ended_at
    FROM (SELECT o.owner_id, o.customer_id, o.listing_id, o.contact, o.terms ->> 'title' AS title,
                 CASE WHEN o.status = 'accepted' OR (o.status = 'pending' AND o.hold_until > now())
                        OR (o.status = 'fulfilled' AND o.return_req IS NOT NULL AND NOT o.return_req ? 'rejected_at') THEN NULL
                      ELSE coalesce(o.decided_at, o.hold_until) END AS ended_at
            FROM core.shop_orders o
           WHERE p_kind = 'order' AND o.id = p_ref
             AND (NOT coalesce(o.terms ? 'ship_days', false)
                  OR EXISTS (SELECT 1 FROM core.deal_payments p WHERE p.ref_kind = 'order' AND p.ref_id = o.id
                                AND p.status IN ('paid', 'refunding', 'refunded', 'review')))
          UNION ALL
          SELECT b.owner_id, b.customer_id, b.listing_id, b.contact, NULL,
                 CASE WHEN b.status IN ('pending', 'confirmed') THEN CASE WHEN b.ends_at < now() THEN b.ends_at END
                      ELSE coalesce(b.decided_at, b.updated_at) END
            FROM core.bookings b
           WHERE p_kind = 'booking' AND b.id = p_ref AND b.customer_id IS NOT NULL
          UNION ALL
          SELECT w.bidder_id, l.owner_id, l.id, jsonb_build_object('name', CASE g.best WHEN 'low' THEN 'Alıcı' ELSE 'Satıcı' END),
                 coalesce(nullif(w.contact ->> 'name', ''), 'Teklif veren'),
                 CASE WHEN g.winner_bid = w.id THEN CASE WHEN g.status <> 'won' THEN coalesce(g.decided_at, g.ends_at) END ELSE k.at END
            FROM core.bids w
            JOIN core.biddings g ON g.listing_id = w.listing_id
            JOIN core.nodes l ON l.id = w.listing_id AND NOT l.attributes ? 'moderation'
            LEFT JOIN core.bid_walks k ON k.listing_id = w.listing_id AND k.bidder_id = w.bidder_id
           WHERE p_kind = 'deal' AND w.id = p_ref
             AND (g.winner_bid = w.id OR k.bidder_id IS NOT NULL AND w.id = core.bid_best(w.listing_id, w.bidder_id))
          UNION ALL
          SELECT e.owner_id, e.actor_node_id, l.id, jsonb_build_object('name', coalesce(nullif(left(e.payload #>> '{from,title}', 60), ''), 'İlgilenen kişi')),
                 e.payload ->> 'listing_title', CASE WHEN l.status IS DISTINCT FROM 'active' THEN coalesce(l.updated_at, e.created_at) END
            FROM core.events e LEFT JOIN core.nodes l ON l.id::text = e.payload ->> 'listing_id' AND l.owner_id = e.owner_id
           WHERE p_kind = 'interest' AND e.id = p_ref AND e.kind = 'interest_received') x
    LEFT JOIN core.nodes n ON n.id = x.listing_id
   WHERE core.current_owner() IN (x.owner_id, x.customer_id)
$$;

-- 115'teki işlev; farkı anlaşmaların ilan sahibine, ilginin ilgilenene düşmesi
CREATE OR REPLACE FUNCTION core.work_room_inbox(p_limit integer DEFAULT 6)
RETURNS TABLE (kind text, ref uuid, name text, unread integer, last_text text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH refs AS (
    SELECT DISTINCT m.payload ->> 'ref_kind' AS kind, (m.payload ->> 'room')::uuid AS ref FROM core.events m
     WHERE m.owner_id = core.current_owner() AND m.kind = 'room_msg' AND m.intent_id IS NULL AND m.payload ? 'ref_kind'
       AND m.payload ->> 'side' = 'requester' AND m.created_at > now() - interval '30 days'
    UNION
    SELECT 'order', o.id FROM core.shop_orders o WHERE o.customer_id = core.current_owner() AND o.updated_at > now() - interval '180 days'
    UNION
    SELECT 'booking', b.id FROM core.bookings b WHERE b.customer_id = core.current_owner() AND b.ends_at > now() - interval '60 days'
    UNION
    SELECT 'deal', w.id FROM core.nodes l JOIN core.biddings g ON g.listing_id = l.id AND g.decided_at > now() - interval '90 days'
      JOIN core.bids w ON w.listing_id = l.id AND (w.id = g.winner_bid OR w.bidder_id = ANY (g.passed))
     WHERE l.owner_id = core.current_owner() AND l.kind = 'listing'
    UNION
    SELECT 'interest', (s.payload ->> 'ref')::uuid FROM core.events s
     WHERE s.owner_id = core.current_owner() AND s.kind = 'interest_sent' AND s.payload ? 'ref' AND s.created_at > now() - interval '90 days'
  )
  SELECT x.kind, x.ref, x.name, x.unread, l.t FROM (
    SELECT r.kind, r.ref, CASE w.side WHEN 'provider' THEN w.customer ELSE w.business END AS name,
           core.work_room_unread(w.owner_id, r.ref, w.side) AS unread
      FROM refs r, LATERAL core.work_room(r.kind, r.ref) w) x,
    LATERAL (SELECT left(m.payload ->> 'text', 80) AS t, m.created_at AS at FROM core.events m
              WHERE m.intent_id IS NULL AND m.kind = 'room_msg' AND m.payload ->> 'room' = x.ref::text
              ORDER BY m.created_at DESC LIMIT 1) l
   WHERE x.unread > 0 ORDER BY l.at DESC LIMIT least(greatest(p_limit, 1), 20)
$$;

-- 115'teki işlev; farkı süren anlaşmanın konuşması silinmez, öneri ve cevaplar da konuşmayla gider
CREATE OR REPLACE FUNCTION core.work_room_purge(p_days integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  DELETE FROM core.events e
   WHERE e.intent_id IS NULL AND e.kind IN ('room_msg', 'room_seen', 'room_blocked', 'deal_offer', 'deal_answer') AND e.payload ? 'ref_kind'
     AND NOT EXISTS (SELECT 1 FROM core.shop_orders o WHERE o.id::text = e.payload ->> 'room'
                        AND (o.status IN ('pending', 'accepted') OR o.updated_at > now() - make_interval(days => greatest(p_days, 30))))
     AND NOT EXISTS (SELECT 1 FROM core.bookings b WHERE b.id::text = e.payload ->> 'room'
                        AND b.ends_at > now() - make_interval(days => greatest(p_days, 30)))
     AND NOT (e.payload ->> 'ref_kind' = 'deal' AND EXISTS (SELECT 1 FROM core.bids w JOIN core.biddings g ON g.listing_id = w.listing_id
                WHERE w.id::text = e.payload ->> 'room' AND (g.status = 'won' OR g.decided_at > now() - make_interval(days => greatest(p_days, 30)))))
     AND NOT (e.payload ->> 'ref_kind' = 'interest' AND EXISTS (SELECT 1 FROM core.events m
                WHERE m.intent_id IS NULL AND m.kind = 'room_msg' AND m.payload ->> 'room' = e.payload ->> 'room'
                  AND m.created_at > now() - make_interval(days => greatest(p_days, 30))));
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- 116'daki işlev; farkı numaranın istenmemesi (yazılırsa biçimi denetlenir): cevap konuşmadan gelir
CREATE OR REPLACE FUNCTION core.express_interest(p_listing uuid, p_payload jsonb)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  l        core.nodes%ROWTYPE;
  v_intent uuid;
  v_event  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 8192
     OR p_payload ->> 'phone' !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_payload ->> 'note', '')) > 280 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND (attributes ->> 'expires_at')::timestamptz > now();
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND (constraints ->> 'listing_id' = l.id::text OR id::text = l.attributes #>> '{supply,job}')
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind,
                           payload, verified, external_ref_id)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'interest_received',
          jsonb_strip_nulls(jsonb_build_object('listing_id', l.id, 'listing_title', l.name,
                             'phone', p_payload ->> 'phone', 'note', coalesce(p_payload ->> 'note', ''),
                             'from', coalesce(p_payload -> 'from', '{}'::jsonb))),
          false, 'interest:' || v_me::text || ':' || l.id::text)
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_event;

  IF v_event IS NOT NULL THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('event_id', v_event));
  END IF;
  RETURN v_event;
END $$;

-- ---------------------------------------------------------------------------
-- 2. Anlaşma: öneri ve cevap
-- ---------------------------------------------------------------------------
-- Kazananın işi (ilan sahibinin); iş bitmişse NULL
CREATE OR REPLACE FUNCTION core.deal_intent(p_bid uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT i.id FROM core.bids w JOIN core.biddings g ON g.winner_bid = w.id AND g.status = 'won' JOIN core.nodes l ON l.id = w.listing_id
    JOIN core.intents i ON i.owner_id = l.owner_id AND i.phase = 'fulfil' AND i.constraints #>> '{match,quote,bid_id}' = w.id::text
   WHERE w.id = p_bid LIMIT 1
$$;

-- Cevap bekleyen öneri: sonuncusu, cevaplanmadıysa
CREATE OR REPLACE FUNCTION core.deal_pending(p_bid uuid) RETURNS core.events
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT o.* FROM (SELECT x.* FROM core.events x WHERE x.intent_id IS NULL AND x.kind = 'deal_offer' AND x.payload ->> 'room' = p_bid::text
                    ORDER BY x.created_at DESC, x.id DESC LIMIT 1) o
   WHERE NOT EXISTS (SELECT 1 FROM core.events a WHERE a.intent_id IS NULL AND a.kind = 'deal_answer' AND a.payload ->> 'room' = p_bid::text
                        AND a.payload ->> 'offer' = o.id::text)
$$;

-- Yazılan her şey işi canlı tutar; ilan sahibinin ilk sözü "görüştük" yerine geçer (144), kazananın cevabı onu doğrular.
CREATE OR REPLACE FUNCTION core.deal_said() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_bid uuid := (NEW.payload ->> 'room')::uuid;
  v_own boolean := NEW.payload ->> 'side' = 'requester';
BEGIN
  UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, now() + interval '30 days') WHERE id = core.deal_intent(v_bid);
  UPDATE core.biddings
     SET talked_by = CASE WHEN v_own THEN coalesce(talked_by, 'owner') WHEN talked_at IS NOT NULL THEN 'bidder' ELSE talked_by END,
         talked_at = CASE WHEN v_own THEN coalesce(talked_at, now()) ELSE talked_at END,
         denied_at = CASE WHEN v_own THEN NULL ELSE denied_at END, follow_due = now(), follow_key = NULL, follow_n = 0
   WHERE winner_bid = v_bid AND status = 'won';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS events_deal_said ON core.events;
CREATE TRIGGER events_deal_said AFTER INSERT ON core.events
  FOR EACH ROW WHEN (NEW.intent_id IS NULL AND NEW.kind IN ('room_msg', 'deal_offer', 'deal_answer') AND NEW.payload ->> 'ref_kind' = 'deal')
  EXECUTE FUNCTION core.deal_said();

-- Yönetim konuşmayı kapattıysa susan kimse suçlanmaz: iş "cevap vermedi" diye değil, kalan adımla izlenir.
CREATE OR REPLACE FUNCTION core.deal_shut() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.biddings SET talked_at = coalesce(talked_at, now()), denied_at = NULL, follow_due = now() WHERE winner_bid = (NEW.payload ->> 'room')::uuid AND status = 'won';
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS events_deal_shut ON core.events;
CREATE TRIGGER events_deal_shut AFTER INSERT ON core.events
  FOR EACH ROW WHEN (NEW.intent_id IS NULL AND NEW.kind = 'room_blocked' AND NEW.payload ->> 'ref_kind' = 'deal')
  EXECUTE FUNCTION core.deal_shut();

-- Yeni kazananla koşullar, takip ve kapanış nedeni baştan başlar.
CREATE OR REPLACE FUNCTION core.deal_fresh() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.biddings SET agreed = NULL, follow_key = NULL, follow_n = 0, follow_due = NULL, lapsed = NULL WHERE listing_id = NEW.listing_id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS biddings_deal_fresh ON core.biddings;
CREATE TRIGGER biddings_deal_fresh AFTER UPDATE OF status ON core.biddings
  FOR EACH ROW WHEN (NEW.status = 'won' AND OLD.status <> 'won') EXECUTE FUNCTION core.deal_fresh();

-- Öneri: {koşul kimliği: değer}. Yeni öneri, cevap bekleyenin yerine geçer.
CREATE OR REPLACE FUNCTION core.deal_offer(p_ref uuid, p_terms jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w      record;
  b      core.biddings%ROWTYPE;
  v_rule jsonb;
  v_out  jsonb := '{}';
  k      text;
  v      text;
  t      text;
  v_id   uuid;
  v_at   timestamptz;
BEGIN
  SELECT * INTO w FROM core.work_room('deal', p_ref);
  PERFORM 1 FROM core.intents WHERE id = core.deal_intent(p_ref) FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE winner_bid = p_ref AND status = 'won' FOR UPDATE;
  IF w.owner_id IS NULL OR b.listing_id IS NULL OR core.deal_intent(p_ref) IS NULL THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events x WHERE x.intent_id IS NULL AND x.kind = 'room_blocked' AND x.payload ->> 'room' = p_ref::text) THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  v_rule := core.bid_rule(b.listing_id) -> 'agree';
  IF jsonb_typeof(p_terms) IS DISTINCT FROM 'object' OR p_terms = '{}' OR v_rule IS NULL THEN
    RAISE EXCEPTION 'oneri: gecersiz' USING ERRCODE = '22023';
  END IF;
  FOR k, v IN SELECT * FROM jsonb_each_text(p_terms) LOOP
    SELECT r ->> 'input' INTO t FROM jsonb_array_elements(v_rule) r WHERE r ->> 'id' = k;
    IF t = 'money' AND v ~ '^[1-9][0-9]{0,9}$' AND v::bigint <= 1000000000 THEN
      v_out := v_out || jsonb_build_object(k, v::bigint);
    ELSIF t = 'text' AND length(btrim(coalesce(v, ''))) BETWEEN 1 AND 300 THEN
      v_out := v_out || jsonb_build_object(k, btrim(v));
    ELSIF t = 'time' THEN
      BEGIN
        v_at := v::timestamptz;
      EXCEPTION WHEN OTHERS THEN
        RAISE EXCEPTION 'oneri: gun gecersiz' USING ERRCODE = '22023';
      END;
      IF v_at IS NULL OR v_at <= now() OR v_at > now() + interval '366 days' THEN
        RAISE EXCEPTION 'oneri: gun gecersiz' USING ERRCODE = '22023';
      END IF;
      v_out := v_out || jsonb_build_object(k, v_at);
    ELSE
      RAISE EXCEPTION 'oneri: gecersiz' USING ERRCODE = '22023';
    END IF;
  END LOOP;
  IF (SELECT count(*) FROM core.events WHERE intent_id IS NULL AND kind = 'deal_offer' AND payload ->> 'room' = p_ref::text) >= 50 THEN
    RAISE EXCEPTION 'oda: mesaj siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (w.owner_id, CASE w.side WHEN 'provider' THEN 'provider' ELSE 'user' END, core.current_owner(), 'app',
          CASE w.side WHEN 'provider' THEN 'outbound' ELSE 'inbound' END, 'deal_offer',
          jsonb_build_object('ref_kind', 'deal', 'room', p_ref, 'side', w.side, 'terms', v_out))
  RETURNING id INTO v_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', b.listing_id));
  RETURN v_id;
END $$;

-- Karşı tarafın cevabı. Kabul: koşullar iki onaylıdır; tutar değiştiyse işin tutarı odur (ilk tutar kayıtta kalır).
CREATE OR REPLACE FUNCTION core.deal_answer(p_ref uuid, p_offer uuid, p_yes boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w       record;
  b       core.biddings%ROWTYPE;
  o       core.events;
  v_int   uuid;
  v_money text;
  v_time  text;
BEGIN
  SELECT * INTO w FROM core.work_room('deal', p_ref);
  v_int := core.deal_intent(p_ref);
  PERFORM 1 FROM core.intents WHERE id = v_int FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE winner_bid = p_ref AND status = 'won' FOR UPDATE;
  o := core.deal_pending(p_ref);
  IF w.owner_id IS NULL OR b.listing_id IS NULL OR v_int IS NULL OR o.id IS NULL OR o.id IS DISTINCT FROM p_offer OR p_yes IS NULL
     OR o.payload ->> 'side' = w.side THEN
    RAISE EXCEPTION 'oneri: gecti' USING ERRCODE = '55000';
  END IF;
  SELECT r ->> 'id' INTO v_time FROM jsonb_array_elements(core.bid_rule(b.listing_id) -> 'agree') r WHERE r ->> 'input' = 'time' LIMIT 1;
  IF p_yes AND (o.payload #>> ARRAY['terms', v_time])::timestamptz <= now() THEN
    RAISE EXCEPTION 'oneri: gun gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_yes THEN
    UPDATE core.biddings SET agreed = jsonb_build_object('bid', p_ref, 'terms',
             CASE WHEN agreed ->> 'bid' = p_ref::text THEN agreed -> 'terms' ELSE '{}' END || (o.payload -> 'terms')) WHERE listing_id = b.listing_id;
    SELECT r ->> 'id' INTO v_money FROM jsonb_array_elements(core.bid_rule(b.listing_id) -> 'agree') r WHERE r ->> 'input' = 'money' LIMIT 1;
    UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, (o.payload #>> ARRAY['terms', v_time])::timestamptz + interval '30 days') WHERE id = v_int;
    IF o.payload -> 'terms' ? v_money THEN
      UPDATE core.intents SET constraints = jsonb_set(constraints, '{match,quote}', jsonb_build_object('price_won', constraints #> '{match,quote,price}')
               || (constraints #> '{match,quote}') || jsonb_build_object('price', o.payload #> ARRAY['terms', v_money], 'price_source', 'agreed')) WHERE id = v_int;
    END IF;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (w.owner_id, CASE w.side WHEN 'provider' THEN 'provider' ELSE 'user' END, core.current_owner(), 'app',
          CASE w.side WHEN 'provider' THEN 'outbound' ELSE 'inbound' END, 'deal_answer',
          jsonb_build_object('ref_kind', 'deal', 'room', p_ref, 'side', w.side, 'offer', o.id, 'yes', p_yes));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', b.listing_id));
END $$;

-- ---------------------------------------------------------------------------
-- 3. Sıra kimde: {who: requester | provider | both | none, why, since}
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.deal_turn(b core.biddings) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int  uuid := core.deal_intent(b.winner_bid);
  v_step jsonb;
  v_at   timestamptz;
  v_day  timestamptz;
  v_own  timestamptz;
  v_bid  timestamptz;
  v_last timestamptz;
  o      core.events;
BEGIN
  IF b.status <> 'won' OR v_int IS NULL THEN
    RETURN NULL;
  END IF;
  -- Yazılan her söz süreyi baştan başlatır: konuşan kimse susmuş sayılmaz
  SELECT min(e.created_at) FILTER (WHERE e.payload ->> 'side' = 'requester'), min(e.created_at) FILTER (WHERE e.payload ->> 'side' = 'provider'), max(e.created_at)
    INTO v_own, v_bid, v_last FROM core.events e
   WHERE e.intent_id IS NULL AND e.payload ->> 'room' = b.winner_bid::text
     AND (e.kind = 'room_msg' OR e.kind IN ('deal_offer', 'deal_answer'));
  SELECT s INTO v_step FROM core.match_state(v_int) m, jsonb_array_elements(m -> 'steps') s WHERE s ->> 'id' = m ->> 'current';
  IF (v_step ->> 'requester')::boolean OR (v_step ->> 'provider')::boolean THEN
    SELECT max(e.created_at) INTO v_at FROM core.events e WHERE e.intent_id = v_int AND e.kind = 'step_confirmed' AND e.payload ->> 'step' = v_step ->> 'id';
    RETURN jsonb_build_object('who', CASE WHEN (v_step ->> 'requester')::boolean THEN 'provider' ELSE 'requester' END, 'why', 'confirm', 'since', greatest(v_at, v_last),
             'said', EXISTS (SELECT 1 FROM core.events e WHERE e.intent_id IS NULL AND e.payload ->> 'room' = b.winner_bid::text AND e.kind IN ('room_msg', 'deal_offer', 'deal_answer')
                                AND e.created_at > v_at AND e.payload ->> 'side' = CASE WHEN (v_step ->> 'requester')::boolean THEN 'provider' ELSE 'requester' END));
  END IF;
  SELECT max(e.created_at) INTO v_at FROM core.events e WHERE e.intent_id IS NULL AND e.kind = 'room_blocked' AND e.payload ->> 'room' = b.winner_bid::text;
  o := core.deal_pending(b.winner_bid);
  IF o.id IS NOT NULL AND v_at IS NULL THEN
    RETURN jsonb_build_object('who', CASE o.payload ->> 'side' WHEN 'requester' THEN 'provider' ELSE 'requester' END, 'why', 'offer', 'since', greatest(o.created_at, v_last));
  END IF;
  IF b.agreed ->> 'bid' = b.winner_bid::text THEN
    SELECT max((b.agreed #>> ARRAY['terms', r ->> 'id'])::timestamptz) INTO v_day
      FROM jsonb_array_elements(core.bid_rule(b.listing_id) -> 'agree') r WHERE r ->> 'input' = 'time';
    IF v_day IS NOT NULL THEN
      RETURN CASE WHEN v_day > now() THEN jsonb_build_object('who', 'none', 'why', 'wait', 'since', v_day)
                  ELSE jsonb_build_object('who', 'both', 'why', 'done', 'since', greatest(v_day, v_last), 'said', coalesce(v_last > v_day, false)) END;
    END IF;
  END IF;
  IF v_at IS NOT NULL THEN
    RETURN jsonb_build_object('who', 'both', 'why', 'shut', 'since', v_at);
  END IF;
  IF b.talked_at IS NULL THEN
    RETURN jsonb_build_object('who', 'requester', 'why', 'write', 'since', b.decided_at);
  ELSIF v_own IS NOT NULL AND v_bid IS NULL THEN
    RETURN jsonb_build_object('who', 'provider', 'why', 'reply', 'since', v_own);
  END IF;
  RETURN jsonb_build_object('who', 'both', 'why', 'day', 'since', greatest(v_last, b.talked_at));
END $$;

CREATE OR REPLACE FUNCTION core.deal_key(t jsonb) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT (t ->> 'why') || ':' || extract(epoch FROM (t ->> 'since')::timestamptz)::bigint
$$;

-- Teklif durumuna eklenen (bidding_view'e): konuşma, sıra, koşullar. Kazananın numarası burada yoktur.
-- STABLE değildir: aynı sorguda bidding_view süresi dolanı kapatmış olabilir, yeni halini görmelidir.
CREATE OR REPLACE FUNCTION core.bid_deal(p_listing uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_own boolean;
  b     core.biddings%ROWTYPE;
  w     core.bids%ROWTYPE;
  t     jsonb;
  o     core.events;
  a     core.events;
  v_ref uuid;
  v_why text;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing;
  SELECT * INTO w FROM core.bids WHERE id = b.winner_bid;
  v_own := v_me = (SELECT owner_id FROM core.nodes WHERE id = p_listing);
  IF v_me IS NULL OR b.listing_id IS NULL THEN
    RETURN '{}';
  END IF;
  IF v_own OR w.bidder_id = v_me THEN
    v_ref := w.id;
  ELSIF EXISTS (SELECT 1 FROM core.bid_walks WHERE listing_id = p_listing AND bidder_id = v_me) THEN
    v_ref := core.bid_best(p_listing, v_me);
  END IF;
  IF v_ref IS NULL THEN
    RETURN '{}';
  END IF;
  IF v_ref = w.id THEN
    t := core.deal_turn(b);
    IF b.status = 'won' THEN
      o := core.deal_pending(w.id);
      SELECT x.* INTO a FROM core.events x WHERE x.intent_id IS NULL AND x.kind = 'deal_answer' AND x.payload ->> 'room' = w.id::text ORDER BY x.created_at DESC, x.id DESC LIMIT 1;
    END IF;
    v_why := b.lapsed;
  ELSE
    SELECT why INTO v_why FROM core.bid_walks WHERE listing_id = p_listing AND bidder_id = v_me;
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'winner', CASE WHEN v_own AND b.status IN ('won', 'sold') THEN nullif(w.contact, '{}') - 'phone' || jsonb_strip_nulls(jsonb_build_object('note', w.note)) END,
    'lapsed', v_why,
    'agree', CASE WHEN v_ref = w.id AND b.status IN ('won', 'sold') THEN core.bid_rule(p_listing) -> 'agree' END,
    'talk', jsonb_build_object('ref', v_ref, 'unread', core.work_room_unread(CASE WHEN v_own THEN w.bidder_id ELSE v_me END, v_ref, CASE WHEN v_own THEN 'requester' ELSE 'provider' END),
      'side', CASE WHEN v_own THEN 'requester' ELSE 'provider' END, 'turn', t,
      'told', CASE WHEN t IS NOT NULL AND b.follow_key = core.deal_key(t) THEN nullif(b.follow_n, 0) END,
      'offer', CASE WHEN o.id IS NOT NULL THEN jsonb_build_object('id', o.id, 'side', o.payload -> 'side', 'terms', o.payload -> 'terms') END,
      'answer', CASE WHEN a.id IS NOT NULL THEN jsonb_build_object('id', a.id, 'side', a.payload -> 'side', 'yes', a.payload -> 'yes') END,
      'agreed', CASE WHEN v_ref = w.id AND b.agreed ->> 'bid' = w.id::text THEN b.agreed -> 'terms' END)));
END $$;

-- Konuşmanın içindeki kayıt: ilan, iş, adımlar ve öneriler (iki tarafa aynı)
CREATE OR REPLACE FUNCTION core.deal_record(p_ref uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('listing_id', g.listing_id, 'title', l.name, 'best', g.best, 'amount', w.amount_try, 'agree', core.bid_rule(g.listing_id) -> 'agree', 'turn', CASE WHEN g.winner_bid = w.id THEN core.deal_turn(g) END, 'status', CASE WHEN g.winner_bid = w.id THEN g.status ELSE 'dropped' END,
           'intent_id', CASE WHEN r.customer_id = core.current_owner() THEN core.deal_intent(w.id) END, 'steps', CASE WHEN core.deal_intent(w.id) IS NOT NULL THEN core.match_state(core.deal_intent(w.id)) END,
           'log', (SELECT jsonb_agg(jsonb_build_object('id', e.id, 'at', e.created_at, 'kind', e.kind, 'side', e.payload -> 'side', 'terms', e.payload -> 'terms', 'yes', e.payload -> 'yes') ORDER BY e.created_at, e.id)
                     FROM core.events e WHERE e.intent_id IS NULL AND e.kind IN ('deal_offer', 'deal_answer') AND e.payload ->> 'room' = p_ref::text),
           'done', (SELECT jsonb_agg(jsonb_build_object('at', e.created_at, 'side', e.payload -> 'side', 'step', e.payload -> 'step') ORDER BY e.created_at, e.id)
                      FROM core.events e WHERE e.owner_id = l.owner_id AND e.kind = 'step_confirmed' AND e.intent_id = core.deal_intent(w.id)),
           'won_at', CASE WHEN g.winner_bid = w.id AND cardinality(g.passed) = 0 THEN g.ends_at END, 'decided_at', CASE WHEN g.winner_bid = w.id AND g.status <> 'won' THEN g.decided_at END, 'lapsed', CASE WHEN g.winner_bid = w.id THEN g.lapsed END))
    FROM core.work_room('deal', p_ref) r JOIN core.bids w ON w.id = p_ref JOIN core.biddings g ON g.listing_id = w.listing_id JOIN core.nodes l ON l.id = g.listing_id
$$;

-- İlgi konuşmasının başındaki kayıt: hangi ilan, ne yazmıştı
CREATE OR REPLACE FUNCTION core.interest_record(p_ref uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('title', e.payload -> 'listing_title', 'note', nullif(e.payload ->> 'note', ''), 'at', e.created_at))
    FROM core.work_room('interest', p_ref) r JOIN core.events e ON e.id = p_ref
$$;

-- ---------------------------------------------------------------------------
-- 4. Takip
-- ---------------------------------------------------------------------------
ALTER TABLE core.bid_walks ADD COLUMN IF NOT EXISTS why text;      -- 'reply': yazılan mesaja hiç cevap vermedi
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
SELECT NULL, 'outcome', k, 'public', 'active', 'seed', a
  FROM (VALUES ('no_word', '{"label":"Sonucu bildirilmedi","state":"cancelled","matched":false,"on_platform":false,"by":"system","order":96}'::jsonb),
               ('one_word', '{"label":"Tek tarafın sözüyle tamamlandı","state":"closed","matched":true,"on_platform":true,"by":"system","order":11}'::jsonb)) s(k, a),
       LATERAL core.outcome_check(k, a)
ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE SET attributes = EXCLUDED.attributes WHERE core.nodes.status <> 'archived';

CREATE OR REPLACE FUNCTION core.deals_follow(p_limit integer DEFAULT 200) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id   uuid;
  v_int  core.intents%ROWTYPE;
  v_out  core.nodes%ROWTYPE;
  b      core.biddings%ROWTYPE;
  w      core.bids%ROWTYPE;
  r      jsonb;
  t      jsonb;
  v_n    integer := 0;
  v_due  timestamptz;
  v_who  text;
  v_won  uuid;
BEGIN
  FOR v_id, v_won IN SELECT listing_id, winner_bid FROM core.biddings WHERE status = 'won' AND talked_at IS NOT NULL AND coalesce(follow_due, '-infinity') <= now()
               ORDER BY follow_due NULLS FIRST LIMIT least(greatest(p_limit, 1), 2000) LOOP
    BEGIN
      -- Kilit sırası her yerde aynı: iş, sonra teklif toplama
      SELECT * INTO v_int FROM core.intents WHERE id = core.deal_intent(v_won) FOR UPDATE;
      SELECT * INTO b FROM core.biddings WHERE listing_id = v_id AND winner_bid = v_won AND status = 'won' FOR UPDATE;
      CONTINUE WHEN NOT FOUND;
      r := core.bid_rule(v_id) -> 'follow';
      t := core.deal_turn(b);
      IF r IS NULL OR t IS NULL THEN
        UPDATE core.biddings SET follow_due = now() + interval '1 day' WHERE listing_id = v_id;
        CONTINUE;
      ELSIF t ->> 'who' = 'none' THEN
        UPDATE core.biddings SET follow_key = NULL, follow_n = 0, follow_due = (t ->> 'since')::timestamptz WHERE listing_id = v_id;
        CONTINUE;
      END IF;
      IF b.follow_key IS DISTINCT FROM core.deal_key(t) THEN      -- sıra değişti: sayaç baştan
        b.follow_n := 0;
        -- Gün geçince hemen sorulur; öteki sıralarda önce bir süre beklenir
        v_due := (t ->> 'since')::timestamptz + CASE WHEN t ->> 'why' = 'done' AND NOT (t ->> 'said')::boolean THEN interval '2 hours' ELSE make_interval(days => (r ->> 'remind')::int) END;
        IF v_due > now() THEN
          UPDATE core.biddings SET follow_key = core.deal_key(t), follow_n = 0, follow_due = v_due WHERE listing_id = v_id;
          CONTINUE;
        END IF;
      END IF;
      IF b.follow_n < 2 THEN
        UPDATE core.biddings SET follow_key = core.deal_key(t), follow_n = b.follow_n + 1,
               follow_due = now() + make_interval(days => CASE b.follow_n WHEN 0 THEN (r ->> 'days')::int - (r ->> 'remind')::int ELSE (r ->> 'close')::int - (r ->> 'days')::int END)
         WHERE listing_id = v_id;
        SELECT * INTO w FROM core.bids WHERE id = b.winner_bid;
        -- İlki sırası gelene, ikincisi iki tarafa
        INSERT INTO core.jobs (owner_id, job_type, payload)
        SELECT x.o, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', v_id)
          FROM (VALUES (v_int.owner_id, 'requester'), (w.bidder_id, 'provider')) x(o, side) WHERE b.follow_n = 1 OR t ->> 'who' IN (x.side, 'both');
        CONTINUE;
      END IF;
      -- Son hatırlatmadan sonra da ses çıkmadı
      SELECT * INTO w FROM core.bids WHERE id = b.winner_bid;
      IF t ->> 'why' = 'reply' THEN
        UPDATE core.biddings SET lapsed = 'reply' WHERE listing_id = v_id;
        PERFORM core.match_release(v_int.id, 'requester');
        INSERT INTO core.bid_walks (listing_id, bidder_id, best, by, terms, why) VALUES (v_id, w.bidder_id, b.best, 'bidder', w.terms, 'reply') ON CONFLICT (listing_id, bidder_id) DO NOTHING;
      ELSE
        v_who := CASE WHEN t ->> 'why' = 'confirm' AND NOT (t ->> 'said')::boolean THEN CASE t ->> 'who' WHEN 'provider' THEN 'requester' ELSE 'provider' END END;      -- onaylamış taraf; öteki bir şey yazdıysa susmuş değildir, tek söz sonuç olmaz
        SELECT * INTO v_out FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND name = CASE WHEN v_who IS NULL THEN 'no_word' ELSE 'one_word' END AND status = 'active';
        CONTINUE WHEN NOT FOUND;
        UPDATE core.biddings SET status = CASE WHEN v_who IS NULL THEN 'dropped' ELSE 'sold' END, lapsed = t ->> 'why', decided_at = now() WHERE listing_id = v_id;
        UPDATE core.intents SET state = v_out.attributes ->> 'state', phase = 'done',
               result = jsonb_strip_nulls(jsonb_build_object('outcome', v_out.name, 'label', v_out.attributes ->> 'label', 'matched', v_out.attributes -> 'matched', 'on_platform', v_out.attributes -> 'on_platform',
                          'declared_by', coalesce(v_who, 'system'), 'quote', constraints #> '{match,quote}', 'listing_id', v_id, 'at', now()))
         WHERE id = v_int.id;
        INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
        VALUES (v_int.owner_id, v_int.id, 'system', 'app', 'internal', 'intent_closed', jsonb_build_object('outcome', v_out.name, 'state', v_out.attributes ->> 'state',
                'matched', v_out.attributes -> 'matched', 'on_platform', v_out.attributes -> 'on_platform', 'declared_by', coalesce(v_who, 'system'), 'kind', v_int.kind));
      END IF;
      INSERT INTO core.jobs (owner_id, job_type, payload)
      SELECT x, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', v_id) FROM unnest(ARRAY[v_int.owner_id, w.bidder_id]) x;
      v_n := v_n + 1;
    EXCEPTION WHEN OTHERS THEN
      RAISE WARNING 'anlasma takip edilemedi (%): %', v_id, SQLERRM;
    END;
  END LOOP;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.work_room(text, uuid), core.bid_best(uuid, uuid), core.work_room_inbox(integer), core.work_room_purge(integer), core.express_interest(uuid, jsonb),
  core.deal_intent(uuid), core.deal_pending(uuid), core.deal_said(), core.deal_shut(), core.deal_fresh(), core.deal_offer(uuid, jsonb), core.deal_answer(uuid, uuid, boolean), core.deal_turn(core.biddings),
  core.deal_key(jsonb), core.bid_deal(uuid), core.deal_record(uuid), core.interest_record(uuid), core.deals_follow(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.work_room_inbox(integer), core.work_room_purge(integer), core.express_interest(uuid, jsonb), core.deal_offer(uuid, jsonb),
  core.deal_answer(uuid, uuid, boolean), core.bid_deal(uuid), core.deal_record(uuid), core.interest_record(uuid), core.deals_follow(integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.bid_deal(uuid), core.deals_follow(integer) TO n3_worker;

RESET ROLE;
COMMIT;
