-- =============================================================================
-- 148 — "Olmadı" cevabı: anlaşan iki taraftan biri işin neden olmadığını söyler, ötekine sorulur.
--
--   1. Sebepler işlem kaydındadır (`bid.fail.why`): kimlik, ad, kusur (`other`: karşı taraf, `none`: kimse), isteğe bağlı olarak hangi
--      tarafın söyleyebileceği (`side`) ve yalnız gün geçince söylenebileceği (`late`). Kodda sebep, sektör ya da işlem adı yoktur.
--   2. Öteki "doğru" derse iş o sebeple kapanır; "öyle değil" derse iş sürer, anlaşamazlarsa anlaşmazlıkla kapatabilirler.
--      Yeni gün önermek de cevaptır, sözün yerine geçer. Hiç cevap gelmezse süresi dolunca söz kabul edilmiş sayılır (`bid.fail`).
--   3. Kayıt: kusur yalnız karşı taraf kabul ettiyse ya da hiç ses vermediyse yazılır. Koşulda anlaşamamak, elde olmayan engel,
--      sözlerin çelişmesi kimsenin kaydına geçmez. Kapanınca sıradaki teklife sorulabilir (145).
--
--   4. Teklif ücreti: teklifin iletilmesi, sonucun ve şartların gösterilmesi içindir. İlan sahibi kazanana yazdıktan sonra iş
--      onun yüzünden ya da sözler çeliştiği için biterse yalnız kazananın ücreti döner; hiç yazmadıysa hepsininki (144).
--
-- Çalıştırma (depo klasöründen, 147'den sonra; tekrar çalıştırılabilir). Site yeniden başlatılmadan önce çalıştırılır:
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/148_deal_fails.sql
-- 031'i de yeniler (işlem kayıtları); ayrıca çalıştırmak gerekmez.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.bid_walks ADD COLUMN IF NOT EXISTS label text;                                                       -- söylenen sebep
ALTER TABLE core.bid_walks ADD COLUMN IF NOT EXISTS how text CHECK (how IN ('yes', 'silent', 'open', 'split'));       -- kabul, sessizlik, cevapsız, anlaşmazlık
ALTER TABLE core.bid_walks ADD COLUMN IF NOT EXISTS fault text CHECK (fault IN ('requester', 'provider'));
ALTER TABLE core.bid_walks DROP CONSTRAINT IF EXISTS bid_walks_by_check;
ALTER TABLE core.bid_walks ADD CONSTRAINT bid_walks_by_check CHECK (by IN ('owner', 'bidder', 'none'));               -- none: kimsenin kaydına geçmez

-- Bu tarafın şu an söyleyebileceği sebepler. Gün belliyse "gelmedi" gibi sözler ancak o gün geçince söylenir.
CREATE OR REPLACE FUNCTION core.deal_fails(b core.biddings, p_side text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_agg(jsonb_build_object('id', f ->> 'id', 'label', f ->> 'label') ORDER BY n)
    FROM jsonb_array_elements(core.bid_rule(b.listing_id) #> '{fail,why}') WITH ORDINALITY x(f, n)
   WHERE b.status = 'won' AND b.talked_at IS NOT NULL AND coalesce(f ->> 'side', p_side) = p_side
     AND NOT (coalesce((f ->> 'late')::boolean, false) AND b.agreed ->> 'bid' = b.winner_bid::text
              AND EXISTS (SELECT 1 FROM jsonb_array_elements(core.bid_rule(b.listing_id) -> 'agree') r
                           WHERE r ->> 'input' = 'time' AND (b.agreed #>> ARRAY['terms', r ->> 'id'])::timestamptz > now()))
$$;

-- Sözleri çelişti mi: son söz "öyle değil" ve ardından yeni öneri gelmedi.
CREATE OR REPLACE FUNCTION core.deal_split(p_bid uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT x.kind = 'deal_answer' AND x.payload ? 'claim' AND NOT (x.payload ->> 'yes')::boolean FROM core.events x
                    WHERE x.intent_id IS NULL AND x.kind IN ('deal_offer', 'deal_answer') AND x.payload ->> 'room' = p_bid::text
                    ORDER BY x.created_at DESC, x.kind = 'deal_answer' DESC, x.id DESC LIMIT 1), false)
$$;

-- 144'teki işlev; farkı kimin ücretinin döndüğü. İlan sahibi yazdıysa kaybedenler hizmeti almıştır, yalnız kazanan
-- (itiraz ediyorsa itiraz eden) ücretini geri alır. Hiç yazılmadıysa ya da kazanan yoksa hepsi döner.
CREATE OR REPLACE FUNCTION core.bid_fees_back(p_listing uuid, p_reason text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f     core.bid_fees%ROWTYPE;
  v_who uuid;
  v_n   integer := 0;
BEGIN
  SELECT b.bidder_id INTO v_who FROM core.bids b JOIN core.biddings g ON g.listing_id = b.listing_id AND g.status IN ('won', 'dropped')
   WHERE b.listing_id = p_listing AND (b.bidder_id = core.current_owner() OR b.id = g.winner_bid)
   ORDER BY b.bidder_id = core.current_owner() DESC NULLS LAST LIMIT 1;
  IF NOT EXISTS (SELECT 1 FROM core.events x JOIN core.bids b ON x.payload ->> 'room' = b.id::text
                  WHERE b.listing_id = p_listing AND b.bidder_id = v_who AND x.intent_id IS NULL AND x.kind IN ('room_msg', 'deal_offer', 'deal_answer')
                    AND x.payload ->> 'ref_kind' = 'deal' AND x.payload ->> 'side' = 'requester') THEN
    v_who := NULL;
  END IF;
  FOR f IN SELECT * FROM core.bid_fees WHERE listing_id = p_listing AND back_at IS NULL AND (v_who IS NULL OR bidder_id = v_who) ORDER BY bidder_id FOR UPDATE LOOP
    IF f.op_id IS NOT NULL THEN
      PERFORM core.credit_refund(f.op_id, p_reason);
      v_n := v_n + 1;
    END IF;
    UPDATE core.bid_fees SET back_at = now() WHERE listing_id = f.listing_id AND bidder_id = f.bidder_id;
  END LOOP;
  RETURN v_n;
END $$;

-- İç: işi bu sözle kapatır, ilan sahibinin işi sıradaki teklife açılır. Kapatan kişi kimse sayılmaz: 145 ve 146'nın
-- "kim bıraktı" kayıtları, isteği gönderenin kimliğine bakar; kusur yalnız buradaki kurala göre yazılır.
CREATE OR REPLACE FUNCTION core.deal_fail(p_listing uuid, c jsonb, p_how text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    text := coalesce(current_setting('app.owner_id', true), '');
  v_fault text;
  b       core.biddings%ROWTYPE;
  w       core.bids%ROWTYPE;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing AND status = 'won' FOR UPDATE;
  SELECT * INTO w FROM core.bids WHERE id = b.winner_bid;
  IF w.id IS NULL THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF p_how IN ('yes', 'silent') AND c #>> '{claim,fault}' = 'other' THEN
    v_fault := CASE c ->> 'side' WHEN 'requester' THEN 'provider' ELSE 'requester' END;
  END IF;
  PERFORM set_config('app.owner_id', '', true);
  UPDATE core.biddings SET lapsed = 'fail' WHERE listing_id = p_listing;
  PERFORM core.match_release(core.deal_intent(b.winner_bid), 'requester');
  INSERT INTO core.bid_walks (listing_id, bidder_id, best, by, terms, why, label, how, fault)
  VALUES (p_listing, w.bidder_id, b.best, CASE WHEN v_fault IS DISTINCT FROM 'provider' THEN 'none' WHEN p_how = 'yes' THEN 'bidder' ELSE 'owner' END, w.terms,
          c #>> '{claim,id}', c #>> '{claim,label}', p_how, v_fault)
  ON CONFLICT (listing_id, bidder_id) DO NOTHING;
  IF v_fault = 'requester' OR p_how = 'split' THEN
    PERFORM core.bid_fees_back(p_listing, CASE p_how WHEN 'split' THEN 'kazanan ile ilan sahibinin sözü çelişti' ELSE 'ilan sahibi işi tamamlamadı' END);
  END IF;
  PERFORM set_config('app.owner_id', v_me, true);
END $$;

-- "Olmadı" sözü: öneri gibi gider, öteki cevaplar.
CREATE OR REPLACE FUNCTION core.deal_claim(p_ref uuid, p_why text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w    record;
  b    core.biddings%ROWTYPE;
  f    jsonb;
  v_id uuid;
BEGIN
  SELECT * INTO w FROM core.work_room('deal', p_ref);
  PERFORM 1 FROM core.intents WHERE id = core.deal_intent(p_ref) FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE winner_bid = p_ref AND status = 'won' FOR UPDATE;
  IF w.owner_id IS NULL OR b.listing_id IS NULL OR core.deal_intent(p_ref) IS NULL OR core.deal_turn(b) ->> 'why' IN ('claim', 'shut') THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF NOT coalesce(core.deal_fails(b, w.side) @> jsonb_build_array(jsonb_build_object('id', p_why)), false) THEN
    RAISE EXCEPTION 'oneri: gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT x INTO f FROM jsonb_array_elements(core.bid_rule(b.listing_id) #> '{fail,why}') x WHERE x ->> 'id' = p_why;
  IF (SELECT count(*) FROM core.events WHERE intent_id IS NULL AND kind = 'deal_offer' AND payload ->> 'room' = p_ref::text) >= 50 THEN
    RAISE EXCEPTION 'oda: mesaj siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (w.owner_id, CASE w.side WHEN 'provider' THEN 'provider' ELSE 'user' END, core.current_owner(), 'app',
          CASE w.side WHEN 'provider' THEN 'outbound' ELSE 'inbound' END, 'deal_offer',
          jsonb_build_object('ref_kind', 'deal', 'room', p_ref, 'side', w.side, 'terms', '{}'::jsonb, 'claim', jsonb_build_object('id', p_why, 'label', f ->> 'label', 'fault', f ->> 'fault')))
  RETURNING id INTO v_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', b.listing_id));
  RETURN v_id;
END $$;

-- Sözleri çelişen iki taraftan biri işi anlaşmazlıkla kapatır: kimsenin kaydına geçmez, teklif ücretleri döner.
CREATE OR REPLACE FUNCTION core.deal_part(p_ref uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w record;
  b core.biddings%ROWTYPE;
  c jsonb;
BEGIN
  SELECT * INTO w FROM core.work_room('deal', p_ref);
  PERFORM 1 FROM core.intents WHERE id = core.deal_intent(p_ref) FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE winner_bid = p_ref AND status = 'won' FOR UPDATE;
  IF w.owner_id IS NULL OR b.listing_id IS NULL OR core.deal_intent(p_ref) IS NULL OR NOT core.deal_split(p_ref) THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  SELECT x.payload INTO c FROM core.events x WHERE x.intent_id IS NULL AND x.kind = 'deal_offer' AND x.payload ->> 'room' = p_ref::text ORDER BY x.created_at DESC, x.id DESC LIMIT 1;
  PERFORM core.deal_fail(b.listing_id, c, 'split');
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', b.listing_id));
END $$;

-- 147'deki işlevler; farkı "olmadı" sözü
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
  -- "Olmadı" sözüne cevap (148): doğruysa iş öyle kapanır, değilse sürer
  IF o.payload ? 'claim' THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (w.owner_id, CASE w.side WHEN 'provider' THEN 'provider' ELSE 'user' END, core.current_owner(), 'app',
            CASE w.side WHEN 'provider' THEN 'outbound' ELSE 'inbound' END, 'deal_answer',
            jsonb_build_object('ref_kind', 'deal', 'room', p_ref, 'side', w.side, 'offer', o.id, 'yes', p_yes, 'claim', o.payload -> 'claim'));
    IF p_yes THEN
      PERFORM core.deal_fail(b.listing_id, o.payload, 'yes');
    END IF;
    INSERT INTO core.jobs (owner_id, job_type, payload)
    VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('bidding', 'deal', 'listing_id', b.listing_id));
    RETURN;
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
  v_shut timestamptz;
  v_who  text;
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
  SELECT max(e.created_at) INTO v_shut FROM core.events e WHERE e.intent_id IS NULL AND e.kind = 'room_blocked' AND e.payload ->> 'room' = b.winner_bid::text;
  o := core.deal_pending(b.winner_bid);
  IF v_shut IS NOT NULL THEN
    o := NULL;
  ELSIF o.payload ? 'claim' THEN      -- "olmadı" dendi (148): öteki cevap verecek
    v_who := CASE o.payload ->> 'side' WHEN 'requester' THEN 'provider' ELSE 'requester' END;
    RETURN jsonb_build_object('who', v_who, 'why', 'claim', 'since', greatest(o.created_at, v_last),
             'said', EXISTS (SELECT 1 FROM core.events e WHERE e.intent_id IS NULL AND e.payload ->> 'room' = b.winner_bid::text AND e.kind = 'room_msg'
                                AND e.created_at > o.created_at AND e.payload ->> 'side' = v_who));
  END IF;
  SELECT s INTO v_step FROM core.match_state(v_int) m, jsonb_array_elements(m -> 'steps') s WHERE s ->> 'id' = m ->> 'current';
  IF (v_step ->> 'requester')::boolean OR (v_step ->> 'provider')::boolean THEN
    SELECT max(e.created_at) INTO v_at FROM core.events e WHERE e.intent_id = v_int AND e.kind = 'step_confirmed' AND e.payload ->> 'step' = v_step ->> 'id';
    RETURN jsonb_build_object('who', CASE WHEN (v_step ->> 'requester')::boolean THEN 'provider' ELSE 'requester' END, 'why', 'confirm', 'since', greatest(v_at, v_last),
             'said', EXISTS (SELECT 1 FROM core.events e WHERE e.intent_id IS NULL AND e.payload ->> 'room' = b.winner_bid::text AND e.kind IN ('room_msg', 'deal_offer', 'deal_answer')
                                AND e.created_at > v_at AND e.payload ->> 'side' = CASE WHEN (v_step ->> 'requester')::boolean THEN 'provider' ELSE 'requester' END));
  END IF;
  IF o.id IS NOT NULL THEN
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
  IF v_shut IS NOT NULL THEN
    RETURN jsonb_build_object('who', 'both', 'why', 'shut', 'since', v_shut);
  END IF;
  IF b.talked_at IS NULL THEN
    RETURN jsonb_build_object('who', 'requester', 'why', 'write', 'since', b.decided_at);
  ELSIF v_own IS NOT NULL AND v_bid IS NULL THEN
    RETURN jsonb_build_object('who', 'provider', 'why', 'reply', 'since', v_own);
  END IF;
  RETURN jsonb_build_object('who', 'both', 'why', 'day', 'since', greatest(v_last, b.talked_at));
END $$;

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
  k     core.bid_walks%ROWTYPE;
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
  IF b.status <> 'won' OR v_ref <> w.id THEN      -- hangi sözle kapandı (148)
    SELECT * INTO k FROM core.bid_walks WHERE listing_id = p_listing AND bidder_id = CASE WHEN v_own THEN w.bidder_id ELSE v_me END AND label IS NOT NULL;
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'fail', CASE WHEN k.label IS NOT NULL THEN jsonb_build_object('label', k.label, 'how', k.how, 'fault', k.fault) END,
    'winner', CASE WHEN v_own AND b.status IN ('won', 'sold') THEN nullif(w.contact, '{}') - 'phone' || jsonb_strip_nulls(jsonb_build_object('note', w.note)) END,
    'lapsed', v_why,
    'agree', CASE WHEN v_ref = w.id AND b.status IN ('won', 'sold') THEN core.bid_rule(p_listing) -> 'agree' END,
    'talk', jsonb_build_object('ref', v_ref, 'unread', core.work_room_unread(CASE WHEN v_own THEN w.bidder_id ELSE v_me END, v_ref, CASE WHEN v_own THEN 'requester' ELSE 'provider' END),
      'side', CASE WHEN v_own THEN 'requester' ELSE 'provider' END, 'turn', t,
      'told', CASE WHEN t IS NOT NULL AND b.follow_key = core.deal_key(t) THEN nullif(b.follow_n, 0) END,
      'offer', CASE WHEN o.id IS NOT NULL THEN jsonb_build_object('id', o.id, 'side', o.payload -> 'side', 'terms', o.payload -> 'terms', 'claim', o.payload #> '{claim,label}') END,
      'answer', CASE WHEN a.id IS NOT NULL THEN jsonb_build_object('id', a.id, 'side', a.payload -> 'side', 'yes', a.payload -> 'yes', 'claim', a.payload #> '{claim,label}') END,
      'fails', CASE WHEN t ->> 'why' NOT IN ('claim', 'shut') THEN core.deal_fails(b, CASE WHEN v_own THEN 'requester' ELSE 'provider' END) END,
      'split', CASE WHEN t ->> 'why' NOT IN ('confirm', 'shut') AND core.deal_split(w.id) THEN true END,
      'agreed', CASE WHEN v_ref = w.id AND b.agreed ->> 'bid' = w.id::text THEN b.agreed -> 'terms' END)));
END $$;

CREATE OR REPLACE FUNCTION core.deal_record(p_ref uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('listing_id', g.listing_id, 'title', l.name, 'best', g.best, 'amount', w.amount_try, 'agree', core.bid_rule(g.listing_id) -> 'agree', 'turn', CASE WHEN g.winner_bid = w.id THEN core.deal_turn(g) END, 'status', CASE WHEN g.winner_bid = w.id THEN g.status ELSE 'dropped' END,
           'intent_id', CASE WHEN r.customer_id = core.current_owner() THEN core.deal_intent(w.id) END, 'steps', CASE WHEN core.deal_intent(w.id) IS NOT NULL THEN core.match_state(core.deal_intent(w.id)) END,
           'log', (SELECT jsonb_agg(jsonb_build_object('id', e.id, 'at', e.created_at, 'kind', e.kind, 'side', e.payload -> 'side', 'terms', e.payload -> 'terms', 'claim', e.payload #> '{claim,label}', 'yes', e.payload -> 'yes') ORDER BY e.created_at, e.id)
                     FROM core.events e WHERE e.intent_id IS NULL AND e.kind IN ('deal_offer', 'deal_answer') AND e.payload ->> 'room' = p_ref::text),
           'done', (SELECT jsonb_agg(jsonb_build_object('at', e.created_at, 'side', e.payload -> 'side', 'step', e.payload -> 'step') ORDER BY e.created_at, e.id)
                      FROM core.events e WHERE e.owner_id = l.owner_id AND e.kind = 'step_confirmed' AND e.intent_id = core.deal_intent(w.id)),
           'won_at', CASE WHEN g.winner_bid = w.id AND cardinality(g.passed) = 0 THEN g.ends_at END, 'decided_at', CASE WHEN g.winner_bid = w.id AND g.status <> 'won' THEN g.decided_at END, 'lapsed', CASE WHEN g.winner_bid = w.id THEN g.lapsed END,
           'fail', (SELECT jsonb_build_object('label', k.label, 'how', k.how, 'at', k.at) FROM core.bid_walks k WHERE k.listing_id = g.listing_id AND k.bidder_id = w.bidder_id AND k.label IS NOT NULL)))
    FROM core.work_room('deal', p_ref) r JOIN core.bids w ON w.id = p_ref JOIN core.biddings g ON g.listing_id = w.listing_id JOIN core.nodes l ON l.id = g.listing_id
$$;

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
  v_claim boolean;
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
      v_claim := coalesce(t ->> 'why' = 'claim', false);
      IF v_claim THEN      -- “olmadı” sözünün kendi süresi vardır (148): bir hatırlatma, sonra kapanış
        r := core.bid_rule(v_id) -> 'fail';
      END IF;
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
      IF b.follow_n < (CASE WHEN v_claim THEN 1 ELSE 2 END) THEN
        UPDATE core.biddings SET follow_key = core.deal_key(t), follow_n = b.follow_n + 1,
               follow_due = now() + make_interval(days => CASE WHEN v_claim THEN (r ->> 'close')::int - (r ->> 'remind')::int WHEN b.follow_n = 0 THEN (r ->> 'days')::int - (r ->> 'remind')::int ELSE (r ->> 'close')::int - (r ->> 'days')::int END)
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
      IF v_claim THEN      -- hiç yazmadıysa söz kabul edilmiş sayılır; yazıp cevaplamadıysa kimseye yazılmaz
        PERFORM core.deal_fail(v_id, (core.deal_pending(v_won)).payload, CASE WHEN (t ->> 'said')::boolean THEN 'open' ELSE 'silent' END);
      ELSIF t ->> 'why' = 'reply' THEN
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

-- 146'daki işlev; farkı ilan sahibinin anlaştığı işi tamamlamadığı ilan sayısı
CREATE OR REPLACE FUNCTION core.bid_quits(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('quit', CASE WHEN b.quit_at IS NOT NULL THEN true END,
           'owner_quit', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id
                                  WHERE o.owner_id = n.owner_id AND s.best = b.best AND s.listing_id <> b.listing_id AND s.quit_at IS NOT NULL), 0),
           -- 148: anlaştığı işi tamamlamadığı, kendi kabulüyle ya da süresinde cevap vermediği için yazılan
           'owner_failed', nullif((SELECT count(*) FROM core.bid_walks k JOIN core.nodes o ON o.id = k.listing_id
                                    WHERE o.owner_id = n.owner_id AND k.best = b.best AND k.listing_id <> b.listing_id AND k.fault = 'requester'), 0)))
    FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id
   WHERE b.listing_id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation'
$$;

REVOKE ALL ON FUNCTION core.deal_fails(core.biddings, text), core.deal_split(uuid), core.deal_fail(uuid, jsonb, text), core.deal_claim(uuid, text), core.deal_part(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.deal_claim(uuid, text), core.deal_part(uuid) TO n3_app;

RESET ROLE;
COMMIT;
