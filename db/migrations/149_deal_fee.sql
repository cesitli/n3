-- =============================================================================
-- 149 — İşlem ücreti, işlemin koşuludur ve sonucuna göre alınır; öteki teklif verenlerin hakkı korunur.
--
--   1. İşlem ücreti: işlem kaydındaki `share` (031) hangi fiyat kaleminin uygulanacağını, hangi rollerin payı olduğunu ve hangi
--      sonuçta kimden kesileceğini söyler. Çekirdek (share_*) işlemi, türü, aktörü ve taraf sayısını bilmez: koşul iş açılırken
--      donar, her rol payını kredisinden ayırır, iş bir sonuçla (done, left, clear, split) bitince kayıttaki karşılığı uygulanır ve
--      kanıtı yazılır. Bir işlemi bağlamak için kaydına `share` eklenir, sonucu share_settle'a bildirilir. İlk bağlanan: teklif
--      toplayan işler (aşağıda "Bağlantı").
--   2. Şişirilen fiyat sıradakine yansımaz: kazanıp bırakanın teklifleri hiç verilmemiş sayılır; sırası gelene, o olmasaydı yetecek
--      kendi en uygun teklifi sorulur.
--   3. Kazanan, tutarı sonradan sıradaki teklifin gerisine çekemez: iki taraf anlaşsa da öteki teklif verenler geçilmiş olur.
--
-- Kodda işlem, sektör ya da aktör adı yoktur. Kalem kapalıyken (Yönetim > Fiyatlar) ücret hiç yoktur, ekranda da yazmaz.
--
-- Çalıştırma (depo klasöründen, 148'den sonra; tekrar çalıştırılabilir). 145 ya da 147 yeniden çalıştırılırsa bu da çalıştırılmalı.
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/149_deal_fee.sql
-- 031'i de yeniler (işlem kayıtları); ayrıca çalıştırmak gerekmez.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
\set credit `cat db/seed/credit.json`
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT core.credit_seed(:'credit'::jsonb) AS fiyat_kalemi;

-- ---------------------------------------------------------------------------
-- 1. Çekirdek: pay koşulu, ayırma, sonuç
-- ---------------------------------------------------------------------------
-- Donmuş koşul. subject_id: işin kaydı (ilan, sipariş, randevu ...)
CREATE TABLE IF NOT EXISTS core.share_terms (
  subject_id uuid PRIMARY KEY,                     -- denetim izi: bilerek FK yok
  action     text NOT NULL,
  type_key   text,
  price_key  text NOT NULL,
  version    integer NOT NULL,
  rule       jsonb NOT NULL,
  who        text[] NOT NULL,
  pays       jsonb NOT NULL,
  at         timestamptz NOT NULL DEFAULT now()
);
-- Bir aktörün bu işteki payı. ref_id: anlaşma (bir işte sırayla birden çok olabilir). state: held (ayrıldı) · taken (kesildi) · back (döndü)
CREATE TABLE IF NOT EXISTS core.shares (
  ref_id       uuid NOT NULL,
  role         text NOT NULL,
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  subject_id   uuid NOT NULL,
  amount_kurus integer NOT NULL CHECK (amount_kurus > 0),
  op_id        uuid NOT NULL,
  state        text NOT NULL DEFAULT 'held' CHECK (state IN ('held', 'taken', 'back')),
  created_at   timestamptz NOT NULL DEFAULT now(),
  ended_at     timestamptz,
  PRIMARY KEY (ref_id, role, owner_id)
);
CREATE INDEX IF NOT EXISTS shares_owner_idx ON core.shares (owner_id);
ALTER TABLE core.share_terms ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.share_terms FORCE ROW LEVEL SECURITY;
ALTER TABLE core.shares ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.shares FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.share_terms, core.shares FROM PUBLIC;        -- okuma ve yazma yalnız fonksiyonla

-- Koşulu dondurur: işlemde `share` yoksa ya da fiyat kalemi kapalıysa bu işte pay yoktur, sonradan da istenmez.
CREATE OR REPLACE FUNCTION core.share_fix(p_subject uuid, p_action text, p_type text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  INSERT INTO core.share_terms (subject_id, action, type_key, price_key, version, rule, who, pays)
  SELECT p_subject, a.name, p_type, p.name, (p.attributes ->> 'version')::int, p.attributes -> 'rule',
         ARRAY(SELECT jsonb_array_elements_text(a.attributes #> '{share,who}')), a.attributes #> '{share,pays}'
    FROM core.nodes a JOIN core.nodes p ON p.owner_id IS NULL AND p.kind = 'price' AND p.status = 'active' AND p.name = a.attributes #>> '{share,price}'
   WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_action AND core.credit_rule_valid(p.attributes -> 'rule')
  ON CONFLICT (subject_id) DO NOTHING
$$;

-- Donmuş kurala göre bu değerdeki işte bir rolün payı; kural yoksa ya da bu türde fiyatı yoksa NULL. 055'teki hesabın aynısıdır.
CREATE OR REPLACE FUNCTION core.share_kurus(p_subject uuid, p_value_try bigint) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT nullif(CASE rule ->> 'kind'
    WHEN 'fixed' THEN (rule ->> 'amount_kurus')::int
    WHEN 'percent' THEN least(greatest(coalesce(round(p_value_try::numeric * 100 * (rule ->> 'bps')::numeric / 10000), 0), (rule ->> 'min_kurus')::numeric), (rule ->> 'max_kurus')::numeric)::int
    WHEN 'by_key' THEN coalesce((rule -> 'amounts' ->> CASE WHEN rule ->> 'field' = 'type_key' THEN type_key END)::int, (rule ->> 'default_kurus')::int)
  END, 0) FROM core.share_terms WHERE subject_id = p_subject
$$;

-- Bu aktörün bu rolde henüz ayırmadığı pay; ayırdıysa, rolün payı yoksa ya da ücret yoksa NULL
CREATE OR REPLACE FUNCTION core.share_due(p_subject uuid, p_ref uuid, p_role text, p_who uuid, p_value_try bigint) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.share_kurus(p_subject, p_value_try) FROM core.share_terms t
   WHERE t.subject_id = p_subject AND p_role = ANY (t.who) AND NOT EXISTS (SELECT 1 FROM core.shares s WHERE s.ref_id = p_ref AND s.role = p_role AND s.owner_id = p_who)
$$;

-- İç: bakan aktör payını ayırır. p_kurus: gördüğü tutar; farklıysa alınmaz. Rolü ve değeri çağıran bağlantı doğrular.
CREATE OR REPLACE FUNCTION core.share_hold(p_subject uuid, p_ref uuid, p_role text, p_value_try bigint, p_kurus integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t     core.share_terms%ROWTYPE;
  v_me  uuid := core.current_owner();
  v_who uuid := coalesce(core.current_actor(), core.current_owner());
  v_due integer;
  v_op  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  PERFORM core.credit_lock(v_me);
  v_due := core.share_due(p_subject, p_ref, p_role, v_me, p_value_try);
  IF v_due IS NULL THEN
    RETURN;                                        -- ikinci dokunuş bir şey yapmaz
  END IF;
  IF p_kurus IS DISTINCT FROM v_due THEN
    RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  SELECT * INTO t FROM core.share_terms WHERE subject_id = p_subject;
  PERFORM core.credit_release_expired_for(v_me);
  v_op := core.credit_take(v_me, 'hold', v_due, v_who, t.price_key, t.version,
                           'share', p_ref, NULL, 'charge:share:' || p_ref || ':' || p_role, now() + interval '90 days', NULL);
  INSERT INTO core.shares (ref_id, role, owner_id, subject_id, amount_kurus, op_id) VALUES (p_ref, p_role, v_me, p_subject, v_due, v_op);
  -- Kanıt: kim, hangi rolde, hangi koşulu, ne zaman kabul etti
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', 'share_held', jsonb_build_object('subject_id', p_subject, 'ref_id', p_ref, 'role', p_role, 'amount_kurus', v_due,
          'rule', t.rule, 'pays', t.pays, 'actor_id', v_who));
END $$;

-- İç: iş bu sonuçla bitti. p_result: done (tamamlandı) · left (biri yarıda bıraktı, p_fault rolü) · clear (kusursuz bitti) · split (sözler çelişti).
-- Kimden kesileceğini donmuş koşul söyler. Bir kez çalışır; her aktöre kendi kanıtı yazılır.
CREATE OR REPLACE FUNCTION core.share_settle(p_ref uuid, p_result text, p_fault text, p_why text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  s      core.shares%ROWTYPE;
  v_pays jsonb;
  v_hit  boolean;
  v      text;
BEGIN
  FOR s IN SELECT * FROM core.shares WHERE ref_id = p_ref AND state = 'held' ORDER BY owner_id, role FOR UPDATE LOOP
    SELECT pays -> p_result INTO v_pays FROM core.share_terms WHERE subject_id = s.subject_id;
    v_hit := coalesce(CASE WHEN jsonb_typeof(v_pays) = 'array' THEN v_pays ? s.role ELSE v_pays = '"all"' OR v_pays = '"fault"' AND s.role = p_fault END, false);
    v := core.credit_settle(s.op_id, v_hit, p_why);
    v := CASE WHEN v IN ('spent', 'already_spent') THEN 'taken' ELSE 'back' END;
    UPDATE core.shares SET state = v, ended_at = now() WHERE ref_id = s.ref_id AND role = s.role AND owner_id = s.owner_id;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (s.owner_id, 'system', 'app', 'internal', 'share_settled', jsonb_strip_nulls(jsonb_build_object('subject_id', s.subject_id, 'ref_id', p_ref, 'role', s.role,
            'result', p_result, 'fault', p_fault, 'amount_kurus', s.amount_kurus, 'state', v, 'reason', p_why)));
  END LOOP;
END $$;

-- İç: haklı itiraz; kesilen pay geri verilir.
CREATE OR REPLACE FUNCTION core.share_undo(p_ref uuid, p_role text, p_why text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE s core.shares%ROWTYPE;
BEGIN
  FOR s IN SELECT * FROM core.shares WHERE ref_id = p_ref AND role = p_role AND state = 'taken' FOR UPDATE LOOP
    PERFORM core.credit_refund(s.op_id, p_why);
    UPDATE core.shares SET state = 'back', ended_at = now() WHERE ref_id = s.ref_id AND role = s.role AND owner_id = s.owner_id;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (s.owner_id, 'system', 'app', 'internal', 'share_settled', jsonb_build_object('subject_id', s.subject_id, 'ref_id', p_ref, 'role', s.role, 'amount_kurus', s.amount_kurus, 'state', 'back', 'reason', p_why));
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- Bağlantı: teklif toplayan işler. İşin kaydı ilan, anlaşma kazanan teklif, değer kazanan tutardır.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.bid_share_fix() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT 'fee' = ANY (coalesce(core.listing_closed(NEW.listing_id), '{}')) THEN
    PERFORM core.share_fix(n.id, n.attributes ->> 'kind', n.attributes ->> 'type') FROM core.nodes n WHERE n.id = NEW.listing_id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS biddings_share_fix ON core.biddings;
CREATE TRIGGER biddings_share_fix AFTER INSERT ON core.biddings FOR EACH ROW EXECUTE FUNCTION core.bid_share_fix();

CREATE OR REPLACE FUNCTION core.deal_share_due(p_bid uuid, p_side text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.share_due(b.listing_id, w.id, p_side, CASE p_side WHEN 'provider' THEN w.bidder_id ELSE n.owner_id END, w.amount_try)
    FROM core.bids w JOIN core.biddings b ON b.winner_bid = w.id AND b.status = 'won' JOIN core.nodes n ON n.id = b.listing_id WHERE w.id = p_bid
$$;

CREATE OR REPLACE FUNCTION core.deal_share(p_ref uuid, p_kurus integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w record;
  b core.biddings%ROWTYPE;
BEGIN
  SELECT * INTO w FROM core.work_room('deal', p_ref);
  PERFORM 1 FROM core.intents WHERE id = core.deal_intent(p_ref) FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE winner_bid = p_ref AND status = 'won' FOR UPDATE;
  IF w.owner_id IS NULL OR b.listing_id IS NULL OR core.deal_intent(p_ref) IS NULL THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  PERFORM core.share_hold(b.listing_id, p_ref, w.side, (SELECT amount_try FROM core.bids WHERE id = p_ref), p_kurus);
END $$;

-- İşin sonucu. "Olmadı" sözüyle bitenin kusuru ayrıca yazılır (bid_walked). Adı biddings_over ve biddings_quit'ten sonra gelir.
CREATE OR REPLACE FUNCTION core.bid_share_over() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE b core.biddings%ROWTYPE;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = NEW.listing_id;
  IF b.status = 'sold' THEN
    PERFORM core.share_settle(OLD.winner_bid, 'done', NULL, 'iş tamamlandı');
  ELSIF b.quit_at IS NOT NULL THEN
    PERFORM core.share_settle(OLD.winner_bid, 'left', 'requester', 'ilan sahibi işi bıraktı');
  ELSIF b.lapsed IS NULL AND b.left_by = 'bidder' THEN
    PERFORM core.share_settle(OLD.winner_bid, 'left', 'provider', 'kazanan işi bıraktı');
  ELSIF b.lapsed IS DISTINCT FROM 'fail' THEN
    PERFORM core.share_settle(OLD.winner_bid, 'clear', NULL, 'iş tamamlanmadı');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS biddings_share_over ON core.biddings;
CREATE TRIGGER biddings_share_over AFTER UPDATE OF status ON core.biddings
  FOR EACH ROW WHEN (OLD.status = 'won' AND NEW.status IN ('sold', 'dropped')) EXECUTE FUNCTION core.bid_share_over();

-- "Olmadı" (148): kusur, kusursuz bitiş ya da çelişen sözler. Kazanan sonradan "doğru değil" derse kesilen payı geri verilir.
CREATE OR REPLACE FUNCTION core.bid_share_walked() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    PERFORM core.share_settle(winner_bid, CASE WHEN NEW.how = 'split' THEN 'split' WHEN NEW.fault IS NULL THEN 'clear' ELSE 'left' END, NEW.fault, coalesce(NEW.label, 'iş tamamlanmadı'))
       FROM core.biddings WHERE listing_id = NEW.listing_id;
  ELSE
    PERFORM core.share_undo(x.id, 'provider', 'kazanan söze itiraz etti') FROM core.bids x WHERE x.listing_id = NEW.listing_id AND x.bidder_id = NEW.bidder_id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS bid_walks_share ON core.bid_walks;
CREATE TRIGGER bid_walks_share AFTER INSERT ON core.bid_walks FOR EACH ROW WHEN (NEW.how IS NOT NULL) EXECUTE FUNCTION core.bid_share_walked();
DROP TRIGGER IF EXISTS bid_walks_share_denied ON core.bid_walks;
CREATE TRIGGER bid_walks_share_denied AFTER UPDATE OF denied_at ON core.bid_walks
  FOR EACH ROW WHEN (OLD.denied_at IS NULL AND NEW.denied_at IS NOT NULL) EXECUTE FUNCTION core.bid_share_walked();

-- ---------------------------------------------------------------------------
-- 2. Sıradakinin hakkı
-- ---------------------------------------------------------------------------
-- 145'teki işlev; farkı ilk sıradakinin tutarı: kalanları geçmeye yeten kendi tekliflerinden kendisi için en uygunu.
CREATE OR REPLACE FUNCTION core.bid_rest(p_listing uuid) RETURNS SETOF core.bids
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH b AS (SELECT * FROM core.biddings WHERE listing_id = p_listing),
  r AS (
    SELECT x.id, x.bidder_id, CASE b.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END AS v,
           row_number() OVER (ORDER BY CASE b.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC) AS n
      FROM b JOIN core.bids x ON x.listing_id = b.listing_id AND x.contact ? 'phone'
      JOIN core.nodes p ON p.id = x.bidder_id AND p.status = 'active'
     WHERE x.bidder_id <> ALL (b.passed) AND x.bidder_id IS DISTINCT FROM (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid)
       AND x.id = (SELECT y.id FROM core.bids y WHERE y.listing_id = b.listing_id AND y.bidder_id = x.bidder_id
                    ORDER BY CASE b.best WHEN 'low' THEN -y.amount_try ELSE y.amount_try END DESC LIMIT 1))
  SELECT x.* FROM r JOIN core.bids x ON x.id = CASE WHEN r.n > 1 THEN r.id ELSE (
      SELECT y.id FROM core.bids y, b WHERE y.listing_id = b.listing_id AND y.bidder_id = r.bidder_id AND y.contact ? 'phone'
         AND CASE b.best WHEN 'low' THEN -y.amount_try ELSE y.amount_try END > coalesce((SELECT o.v FROM r o WHERE o.n = 2), '-infinity'::numeric)
       ORDER BY CASE b.best WHEN 'low' THEN -y.amount_try ELSE y.amount_try END LIMIT 1) END
   ORDER BY r.n
$$;

-- 147'deki işlev; farkı: kişi bir teklifiyle kazandıysa konuşması o teklifindir (sıradan kazanan en iyi teklifiyle kazanmamış olabilir)
CREATE OR REPLACE FUNCTION core.bid_best(p_listing uuid, p_who uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.id FROM core.bids x JOIN core.biddings g ON g.listing_id = x.listing_id WHERE x.listing_id = p_listing AND x.bidder_id = p_who
   ORDER BY EXISTS (SELECT 1 FROM core.events e WHERE e.owner_id = p_who AND e.kind = 'bid_won' AND e.payload ->> 'bid_id' = x.id::text) DESC,
            CASE g.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC LIMIT 1
$$;

-- ---------------------------------------------------------------------------
-- 3. Yazmadan önceki denetim: pay ayrıldı mı, tutar sıradakinin gerisine düşüyor mu. "Olmadı" sözü ve cevabı ücrete bağlı değildir.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.deal_gate() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_bid  uuid;
  v_due  integer;
  v_new  bigint;
  v_next bigint;
BEGIN
  v_bid := CASE WHEN NEW.kind = 'step_confirmed' THEN (SELECT (constraints #>> '{match,quote,bid_id}')::uuid FROM core.intents WHERE id = NEW.intent_id)
                ELSE (NEW.payload ->> 'room')::uuid END;
  IF v_bid IS NULL OR NEW.payload ? 'claim' THEN
    RETURN NEW;
  END IF;
  v_due := core.deal_share_due(v_bid, NEW.payload ->> 'side');
  IF v_due IS NOT NULL THEN
    RAISE EXCEPTION 'ucret: once ayrilir' USING ERRCODE = '55000', DETAIL = v_due::text;
  END IF;
  IF NEW.kind = 'deal_offer' THEN
    SELECT (NEW.payload -> 'terms' ->> (r ->> 'id'))::bigint, CASE b.best WHEN 'low' THEN min(x.amount_try) ELSE max(x.amount_try) END INTO v_new, v_next
      FROM core.biddings b CROSS JOIN LATERAL jsonb_array_elements(core.bid_rule(b.listing_id) -> 'agree') r
      JOIN core.bids x ON x.listing_id = b.listing_id AND x.bidder_id <> ALL (b.passed) AND x.bidder_id <> (SELECT bidder_id FROM core.bids WHERE id = v_bid)
     WHERE b.winner_bid = v_bid AND r ->> 'input' = 'money' AND NEW.payload -> 'terms' ? (r ->> 'id') GROUP BY b.best, r LIMIT 1;
    IF v_new > v_next AND (SELECT best FROM core.biddings WHERE winner_bid = v_bid) = 'low' OR v_new < v_next AND (SELECT best FROM core.biddings WHERE winner_bid = v_bid) <> 'low' THEN
      RAISE EXCEPTION 'oneri: siradakinin gerisi' USING ERRCODE = 'N3B04', DETAIL = v_next::text;
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS events_deal_gate ON core.events;
CREATE TRIGGER events_deal_gate BEFORE INSERT ON core.events
  FOR EACH ROW WHEN (NEW.kind = 'step_confirmed' OR NEW.intent_id IS NULL AND NEW.kind IN ('room_msg', 'deal_offer', 'deal_answer') AND NEW.payload ->> 'ref_kind' = 'deal')
  EXECUTE FUNCTION core.deal_gate();

-- ---------------------------------------------------------------------------
-- 4. Ekrana giden yüz: bidding_view'a eklenir. share: kural (herkese), bakanın payı ve durumu. mine: kazananın kazandığı tutar.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.bid_share(p_listing uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  b      core.biddings%ROWTYPE;
  w      core.bids%ROWTYPE;
  t      core.share_terms%ROWTYPE;
  s      core.shares%ROWTYPE;
  v_side text;
  v_due  integer;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing;
  SELECT * INTO w FROM core.bids WHERE id = b.winner_bid;
  SELECT * INTO t FROM core.share_terms WHERE subject_id = p_listing;
  v_side := CASE WHEN v_me = (SELECT owner_id FROM core.nodes WHERE id = p_listing) THEN 'requester'
                 WHEN v_me = w.bidder_id OR EXISTS (SELECT 1 FROM core.bid_walks WHERE listing_id = p_listing AND bidder_id = v_me) THEN 'provider' END;
  IF v_side IS NOT NULL THEN
    SELECT d.* INTO s FROM core.shares d WHERE d.role = v_side AND d.owner_id = v_me
       AND d.ref_id = CASE WHEN v_side = 'provider' THEN core.bid_best(p_listing, v_me) ELSE w.id END;
    IF b.status = 'won' AND (v_side = 'requester' OR v_me = w.bidder_id) THEN
      v_due := core.deal_share_due(w.id, v_side);
    END IF;
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'mine', CASE WHEN v_me = w.bidder_id AND b.status IN ('won', 'sold') THEN w.amount_try END,
    'share', CASE WHEN t.subject_id IS NOT NULL THEN jsonb_strip_nulls(jsonb_build_object('rule', t.rule, 'who', t.who, 'pays', t.pays, 'due', v_due, 'state', s.state, 'kurus', s.amount_kurus)) END));
END $$;

REVOKE ALL ON FUNCTION core.share_fix(uuid, text, text), core.share_kurus(uuid, bigint), core.share_due(uuid, uuid, text, uuid, bigint), core.share_hold(uuid, uuid, text, bigint, integer),
  core.share_settle(uuid, text, text, text), core.share_undo(uuid, text, text), core.bid_share_fix(), core.deal_share_due(uuid, text), core.deal_share(uuid, integer),
  core.bid_share_over(), core.bid_share_walked(), core.bid_rest(uuid), core.bid_best(uuid, uuid), core.deal_gate(), core.bid_share(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.deal_share(uuid, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.bid_share(uuid) TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
