-- =============================================================================
-- 140 — Süreli teklif toplama (açık artırma): ilan yayındayken teklif gelir, süre bitince iş sonuçla kapanır.
--
-- İşlem sözlüğündeki `bid` adımı (031) olan her ilanda çalışır; burada sektör ya da işlem adı yoktur.
--   1. İlan `bid` koşullarıyla (başlangıç, en az artış, gün) yayına girince teklif toplama kendiliğinden başlar
--      (kredi, kart ve havale yolları aynı düğümü yazar; başlatan tetikleyicidir).
--   2. Teklif: core.bid_place. Numarası doğrulanmış, ilan sahibi olmayan kişi; tutar en az sıradaki tutar. Son dakikalarda
--      gelen teklif süreyi uzatır. Koşullar ilk tekliften sonra değişmez.
--      Ters ihalede (141) yön terstir: tavan fiyattan aşağı inilir, en düşük teklif kazanır.
--   3. Süre bitince core.bidding_settle: en iyi teklif kazanır (TBK md. 274-275), iş karşılıklı onaya geçer (035 adımları).
--      Teklif yoksa iş "Satılmadı" sonucuyla kapanır. İlanı erken kaldırmak iptaldir. Üçü de kayda geçer.
--   4. Kazananın adı ve numarası yalnız ilan sahibine görünür. Başkasının kim olduğu hiçbir yerde görünmez.
--   5. Kazanan vazgeçer ya da ödemezse satıcı işi bırakır (TBK md. 278) ve yeniden yayınlayabilir.
-- Platform para tutmaz: ödeme alıcıyla satıcı arasındadır.
--
-- Süresi dolanları core.biddings_due kapatır: ilana bakılınca, uygulamanın kendi döngüsünde ve sonuç görevinde
-- (python -m app.results.sweep) çağrılır.
--
-- Çalıştırma (depo klasöründen, 139'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/140_auctions.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 030_outcomes.sql
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.biddings (
  listing_id  uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  best        text NOT NULL DEFAULT 'high',      -- high: en yüksek kazanır (açık artırma) · low: en düşük kazanır (ters ihale, 141)
  start_try   bigint NOT NULL CHECK (start_try BETWEEN 1 AND 1000000000),
  step_try    bigint NOT NULL CHECK (step_try BETWEEN 1 AND 1000000000),
  extend_min  integer NOT NULL DEFAULT 0 CHECK (extend_min BETWEEN 0 AND 60),
  steps       jsonb NOT NULL CHECK (jsonb_typeof(steps) = 'array'),      -- eşleşmeden sonraki adımlar, başlarken kopyalanır
  started_at  timestamptz NOT NULL DEFAULT now(),
  ends_at     timestamptz NOT NULL,
  -- open: sürüyor · won: kazanan var, teslim bekleniyor · sold · unsold: teklif gelmedi · cancelled: satıcı kaldırdı ·
  -- dropped: kazananla tamamlanmadı
  status      text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'won', 'sold', 'unsold', 'cancelled', 'dropped')),
  winner_bid  uuid,
  decided_at  timestamptz
);
ALTER TABLE core.biddings DROP CONSTRAINT IF EXISTS biddings_best_check;
ALTER TABLE core.biddings ADD CONSTRAINT biddings_best_check CHECK (best IN ('high', 'low'));
CREATE INDEX IF NOT EXISTS biddings_due_idx ON core.biddings (ends_at) WHERE status = 'open';

-- Yalnız eklenir; tutar sonradan değişmez.
CREATE TABLE IF NOT EXISTS core.bids (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  listing_id  uuid NOT NULL REFERENCES core.biddings(listing_id) ON DELETE CASCADE,
  bidder_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  amount_try  bigint NOT NULL CHECK (amount_try BETWEEN 1 AND 1000000000),
  contact     jsonb NOT NULL CHECK (jsonb_typeof(contact) = 'object'),    -- yalnız kazanınca ilan sahibine
  terms       text NOT NULL,                                              -- onayladığı koşulların sürümü
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (listing_id, amount_try)
);
CREATE INDEX IF NOT EXISTS bids_bidder_idx ON core.bids (bidder_id, created_at DESC);

ALTER TABLE core.biddings ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.biddings FORCE ROW LEVEL SECURITY;
ALTER TABLE core.bids ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.bids FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.biddings, core.bids FROM PUBLIC;      -- okuma ve yazma yalnız fonksiyonla

-- Süre bitti mi: kazanan ya da "Satılmadı". Dönüş: yeni durum (bitmediyse NULL).
CREATE OR REPLACE FUNCTION core.bidding_settle(p_listing uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  b        core.biddings%ROWTYPE;
  v_node   core.nodes%ROWTYPE;
  v_int    core.intents%ROWTYPE;
  v_top    core.bids%ROWTYPE;
  v_out    core.nodes%ROWTYPE;
  v_result jsonb;
  v_n      integer;
BEGIN
  -- Kilit sırası her yerde aynı: iş, ilan, teklif toplama
  SELECT * INTO v_node FROM core.nodes WHERE id = p_listing;
  SELECT * INTO v_int FROM core.intents
   WHERE owner_id = v_node.owner_id AND constraints ->> 'listing_id' = p_listing::text
     AND state NOT IN ('closed', 'failed', 'expired', 'cancelled')
   ORDER BY updated_at DESC LIMIT 1 FOR UPDATE;
  PERFORM 1 FROM core.nodes WHERE id = p_listing FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF NOT FOUND OR b.status <> 'open' OR b.ends_at > now() THEN
    RETURN NULL;
  END IF;
  SELECT * INTO v_top FROM core.bids WHERE listing_id = p_listing ORDER BY CASE b.best WHEN 'low' THEN -amount_try ELSE amount_try END DESC LIMIT 1;
  SELECT count(*) INTO v_n FROM core.bids WHERE listing_id = p_listing;

  IF v_int.id IS NULL THEN                       -- işi artık olmayan ilan: kimseye söz verilmez
    UPDATE core.biddings SET status = 'cancelled', decided_at = now() WHERE listing_id = p_listing;
    UPDATE core.nodes SET status = 'archived' WHERE id = p_listing AND status = 'active';
    RETURN 'cancelled';
  END IF;

  IF v_top.id IS NOT NULL THEN
    UPDATE core.biddings SET status = 'won', winner_bid = v_top.id, decided_at = now() WHERE listing_id = p_listing;
    UPDATE core.nodes SET status = 'archived' WHERE id = p_listing AND status = 'active';
    UPDATE core.intents
       SET phase = 'fulfil', state = 'awaiting_external', ttl_expires_at = greatest(ttl_expires_at, now() + interval '30 days'),
           constraints = constraints || jsonb_build_object('match', jsonb_build_object(
             'id', uuidv7(), 'steps', b.steps, 'at', now(),
             'quote', jsonb_build_object('listing_id', p_listing, 'bid_id', v_top.id, 'provider', v_top.contact ->> 'name',
                                         'price', v_top.amount_try, 'currency', 'TRY', 'price_source', 'bid', 'best', b.best, 'verified', true,
                                         'received_at', v_top.created_at)))
     WHERE id = v_int.id;
    INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
    VALUES (v_node.owner_id, v_int.id, 'system', 'app', 'internal', 'bidding_won',
            jsonb_build_object('listing_id', p_listing, 'bid_id', v_top.id, 'amount_try', v_top.amount_try, 'bids', v_n,
                               'ended_at', b.ends_at)),
           (v_top.bidder_id, NULL, 'system', 'app', 'internal', 'bid_won',
            jsonb_build_object('listing_id', p_listing, 'bid_id', v_top.id, 'amount_try', v_top.amount_try));
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (v_node.owner_id, v_int.id, 'notify_owner', jsonb_build_object('bidding', 'won')),
           (v_top.bidder_id, NULL, 'notify_owner', jsonb_build_object('bidding', 'won', 'listing_id', p_listing));
    RETURN 'won';
  END IF;

  SELECT * INTO v_out FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND status = 'active'
     AND name = CASE b.best WHEN 'low' THEN 'no_bids' ELSE 'unsold' END;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sonuc turu bilinmiyor: teklif gelmedi' USING ERRCODE = '22023';
  END IF;
  UPDATE core.biddings SET status = 'unsold', decided_at = now() WHERE listing_id = p_listing;
  UPDATE core.nodes SET status = 'archived' WHERE id = p_listing AND status = 'active';
  v_result := jsonb_build_object('outcome', v_out.name, 'label', v_out.attributes ->> 'label', 'matched', false, 'on_platform', false,
                                 'declared_by', 'system', 'listing_id', p_listing, 'ended_at', b.ends_at, 'at', now());
  UPDATE core.intents SET state = v_out.attributes ->> 'state', phase = 'done', result = v_result WHERE id = v_int.id;
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_node.owner_id AND intent_id = v_int.id AND token_type = 'magic_link' AND used_at IS NULL AND revoked_at IS NULL;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_node.owner_id, v_int.id, 'system', 'app', 'internal', 'intent_closed',
          jsonb_build_object('outcome', v_out.name, 'state', v_out.attributes ->> 'state', 'matched', false, 'on_platform', false,
                             'declared_by', 'system', 'kind', v_int.kind));
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (v_node.owner_id, v_int.id, 'notify_owner', jsonb_build_object('bidding', 'unsold'));
  RETURN 'unsold';
END $$;

-- Süresi dolan bütün ilanlar (döngü ve gece görevi). Bir ilandaki hata ötekileri durdurmaz; dönüş kapatılan sayısı.
CREATE OR REPLACE FUNCTION core.biddings_due(p_limit integer DEFAULT 200) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id uuid;
  v_n  integer := 0;
BEGIN
  FOR v_id IN SELECT listing_id FROM core.biddings WHERE status = 'open' AND ends_at <= now()
               ORDER BY ends_at LIMIT least(greatest(p_limit, 1), 2000) LOOP
    BEGIN
      IF core.bidding_settle(v_id) IS NOT NULL THEN
        v_n := v_n + 1;
      END IF;
    EXCEPTION WHEN OTHERS THEN
      RAISE WARNING 'teklif toplama kapanamadi (%): %', v_id, SQLERRM;
    END;
  END LOOP;
  RETURN v_n;
END $$;

-- İlan düğümü yayına girince başlar; koşullar ilk tekliften sonra, bitiş saati ise hiçbir zaman uygulamadan değişmez.
CREATE OR REPLACE FUNCTION core.bidding_node() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  b       core.biddings%ROWTYPE;
  t       jsonb := NEW.attributes -> 'bid';
  v_end   timestamptz;
  v_after jsonb;
  v_best  text;
  v_ok    boolean;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    SELECT * INTO b FROM core.biddings WHERE listing_id = NEW.id FOR UPDATE;
  END IF;
  IF b.listing_id IS NULL AND (t IS NULL OR NEW.status <> 'active') THEN
    RETURN NEW;
  END IF;
  IF t IS NOT NULL THEN
    v_ok := jsonb_typeof(t) = 'object' AND coalesce(t ->> 'start', '') ~ '^[1-9][0-9]{0,9}$' AND coalesce(t ->> 'step', '') ~ '^[1-9][0-9]{0,9}$'
            AND coalesce(t ->> 'days', '') ~ '^([1-9]|1[0-4])$' AND coalesce(t ->> 'extend', '0') ~ '^([0-9]|[1-5][0-9]|60)$';
    IF v_ok IS NOT TRUE THEN
      RAISE EXCEPTION 'teklif: kosullar gecersiz' USING ERRCODE = '22023';
    END IF;
  END IF;

  IF b.listing_id IS NULL THEN
    SELECT attributes -> 'after', jsonb_path_query_first(attributes, '$.steps[*].bid.best') #>> '{}' INTO v_after, v_best FROM core.nodes
     WHERE owner_id IS NULL AND kind = 'action' AND name = NEW.attributes ->> 'kind' AND jsonb_path_exists(attributes, '$.steps[*].bid');
    IF v_after IS NULL THEN
      RAISE EXCEPTION 'teklif: bu islemde teklif toplanmaz' USING ERRCODE = '22023';
    END IF;
    v_end := now() + make_interval(days => (t ->> 'days')::int);
    INSERT INTO core.biddings (listing_id, best, start_try, step_try, extend_min, steps, ends_at)
    VALUES (NEW.id, coalesce(v_best, 'high'), (t ->> 'start')::bigint, (t ->> 'step')::bigint, coalesce((t ->> 'extend')::int, 0), v_after, v_end);
    UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', v_end) WHERE id = NEW.id;
    RETURN NEW;
  END IF;

  IF b.status = 'open' AND NEW.status <> 'active' THEN      -- satıcı kaldırdı; süresi dolmuşsa önce sonucu yazılır
    IF core.bidding_settle(NEW.id) IS NULL THEN
      UPDATE core.biddings SET status = 'cancelled', decided_at = now() WHERE listing_id = NEW.id;
      INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
      SELECT DISTINCT x.bidder_id, 'system', 'app', 'internal', 'bid_cancelled', jsonb_build_object('listing_id', NEW.id)
        FROM core.bids x WHERE x.listing_id = NEW.id;
    END IF;
    RETURN NEW;
  END IF;
  IF b.status = 'open' AND t IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.bids WHERE listing_id = NEW.id)
     AND ((t ->> 'start')::bigint, (t ->> 'step')::bigint) IS DISTINCT FROM (b.start_try, b.step_try) THEN
    UPDATE core.biddings SET start_try = (t ->> 'start')::bigint, step_try = (t ->> 'step')::bigint WHERE listing_id = NEW.id RETURNING * INTO b;
  END IF;
  -- Yayındaki kayıtta duran koşul ve bitiş saati her zaman buradakidir
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', b.ends_at,
           'bid', coalesce(t, '{}') || jsonb_build_object('start', b.start_try, 'step', b.step_try))
   WHERE id = NEW.id AND ((attributes ->> 'expires_at')::timestamptz IS DISTINCT FROM b.ends_at
                          OR attributes #>> '{bid,start}' IS DISTINCT FROM b.start_try::text OR attributes #>> '{bid,step}' IS DISTINCT FROM b.step_try::text);
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS nodes_bidding_new ON core.nodes;
CREATE TRIGGER nodes_bidding_new AFTER INSERT ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'listing' AND NEW.attributes ? 'bid') EXECUTE FUNCTION core.bidding_node();
DROP TRIGGER IF EXISTS nodes_bidding_change ON core.nodes;
CREATE TRIGGER nodes_bidding_change AFTER UPDATE OF status, attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'listing' AND (NEW.attributes ? 'bid' OR OLD.attributes ? 'bid')) EXECUTE FUNCTION core.bidding_node();

-- İşin sonucu teklif toplamaya da yazılır: teslim tamamsa satıldı, kazanan bırakıldıysa tamamlanmadı. İş başka biriyle
-- yürümeye başladıysa ya da kapandıysa süren teklif toplama iptal olur.
CREATE OR REPLACE FUNCTION core.bidding_intent() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_won uuid := (OLD.constraints #>> '{match,quote,listing_id}')::uuid;
BEGIN
  IF OLD.phase = 'fulfil' AND v_won IS NOT NULL AND NEW.phase IS DISTINCT FROM 'fulfil' OR NEW.state = 'cancelled' AND v_won IS NOT NULL THEN
    UPDATE core.biddings SET decided_at = now(),
           status = CASE WHEN NEW.state = 'closed' AND NEW.result ->> 'outcome' = 'quote_selected' THEN 'sold' ELSE 'dropped' END
     WHERE listing_id = v_won AND status = 'won';
  ELSIF NEW.constraints #>> '{match,quote,listing_id}' IS NULL
        AND (NEW.phase = 'fulfil' OR NEW.state IN ('closed', 'failed', 'expired', 'cancelled')) THEN
    UPDATE core.nodes n SET status = 'archived' FROM core.biddings b
     WHERE n.id::text = NEW.constraints ->> 'listing_id' AND n.owner_id = NEW.owner_id AND n.status = 'active'
       AND b.listing_id = n.id AND b.status = 'open';
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS intents_bidding ON core.intents;
CREATE TRIGGER intents_bidding AFTER UPDATE OF phase, state ON core.intents
  FOR EACH ROW WHEN ((OLD.phase IS DISTINCT FROM NEW.phase OR OLD.state IS DISTINCT FROM NEW.state) AND NEW.constraints ? 'listing_id')
  EXECUTE FUNCTION core.bidding_intent();

-- Sıradaki sınır: açık artırmada en az, ters ihalede en çok bu kadar yazılır. NULL: ters ihalede daha aşağısı kalmadı.
CREATE OR REPLACE FUNCTION core.bid_next(b core.biddings, p_top bigint) RETURNS bigint
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN p_top IS NULL THEN b.start_try WHEN b.best <> 'low' THEN p_top + b.step_try
              WHEN p_top > b.step_try THEN p_top - b.step_try END
$$;

-- Teklif ver. p_phone_hash: yazdığı numaranın özeti; doğruladığı numarayla aynı olmalı (kazanana ulaşılabilsin).
-- Bu arada geçildiyse N3B01 döner; ayrıntısında yeni en az tutar.
CREATE OR REPLACE FUNCTION core.bid_place(p_listing uuid, p_amount bigint, p_contact jsonb, p_phone_hash bytea, p_terms text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  b      core.biddings%ROWTYPE;
  v_node core.nodes%ROWTYPE;
  v_top  core.bids%ROWTYPE;
  v_id   uuid;
  v_int  uuid;
  v_end  timestamptz;
  v_next bigint;
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_me AND kind = 'phone' AND verified_at IS NOT NULL) THEN
    RAISE EXCEPTION 'teklif: numarani dogrula' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_me AND kind = 'phone' AND verified_at IS NOT NULL AND value_hmac = p_phone_hash) THEN
    RAISE EXCEPTION 'teklif: numara farkli' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object' OR (p_contact - 'name' - 'phone') <> '{}'
     OR length(btrim(coalesce(p_contact ->> 'name', ''))) NOT BETWEEN 2 AND 60 OR core.has_hidden_chars(p_contact::text)
     OR coalesce(p_contact ->> 'phone', '') !~ '^\+[0-9]{8,15}$' OR length(coalesce(p_terms, '')) NOT BETWEEN 1 AND 20 THEN
    RAISE EXCEPTION 'teklif: bilgiler gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_node FROM core.nodes WHERE id = p_listing;
  SELECT i.id INTO v_int FROM core.intents i
   WHERE i.owner_id = v_node.owner_id AND i.constraints ->> 'listing_id' = p_listing::text LIMIT 1 FOR UPDATE;
  SELECT * INTO v_node FROM core.nodes WHERE id = p_listing FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF b.listing_id IS NULL OR b.status <> 'open' OR b.ends_at <= now() OR v_node.status <> 'active' OR v_node.visibility <> 'public' THEN
    RAISE EXCEPTION 'teklif: bitti' USING ERRCODE = '55000';
  END IF;
  IF v_node.owner_id = v_me THEN
    RAISE EXCEPTION 'teklif: kendi ilanin' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_top FROM core.bids WHERE listing_id = p_listing ORDER BY CASE b.best WHEN 'low' THEN -amount_try ELSE amount_try END DESC LIMIT 1;
  IF v_top.bidder_id = v_me THEN
    RAISE EXCEPTION 'teklif: en yuksek senin' USING ERRCODE = '55000';
  END IF;
  IF p_amount IS NULL OR p_amount NOT BETWEEN 1 AND 1000000000 THEN
    RAISE EXCEPTION 'teklif: tutar gecersiz' USING ERRCODE = '22023';
  END IF;
  v_next := core.bid_next(b, v_top.amount_try);
  IF v_next IS NULL THEN
    RAISE EXCEPTION 'teklif: daha dusuk olmaz' USING ERRCODE = '55000';
  END IF;
  IF b.best = 'low' AND p_amount > v_next OR b.best <> 'low' AND p_amount < v_next THEN
    RAISE EXCEPTION 'teklif: %', CASE b.best WHEN 'low' THEN 'yuksek' ELSE 'dusuk' END USING ERRCODE = 'N3B01', DETAIL = v_next::text;
  END IF;
  INSERT INTO core.bids (listing_id, bidder_id, amount_try, contact, terms)
  VALUES (p_listing, v_me, p_amount, p_contact, p_terms) RETURNING id INTO v_id;
  v_end := greatest(b.ends_at, now() + make_interval(mins => b.extend_min));
  IF v_end > b.ends_at THEN
    UPDATE core.biddings SET ends_at = v_end WHERE listing_id = p_listing;
    UPDATE core.nodes SET attributes = attributes || jsonb_build_object('expires_at', v_end) WHERE id = p_listing;
  END IF;
  UPDATE core.intents SET ttl_expires_at = greatest(ttl_expires_at, v_end + interval '30 days')
   WHERE id = v_int;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'outbound', 'bid_placed',
          jsonb_build_object('listing_id', p_listing, 'bid_id', v_id, 'amount_try', p_amount, 'terms', p_terms));
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_node.owner_id, v_int, 'user', 'app', 'inbound', 'bid_received',
          jsonb_build_object('listing_id', p_listing, 'bid_id', v_id, 'amount_try', p_amount));
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (v_node.owner_id, v_int, 'notify_owner', jsonb_build_object('bidding', 'bid', 'listing_id', p_listing));
  IF v_top.bidder_id IS NOT NULL THEN
    INSERT INTO core.jobs (owner_id, job_type, payload)
    VALUES (v_top.bidder_id, 'notify_owner', jsonb_build_object('bidding', 'outbid', 'listing_id', p_listing));
  END IF;
  RETURN v_id;
END $$;

-- Herkesin gördüğü durum; bakan teklif verdiyse kendi yeri. Kazananın adı ve numarası yalnız ilan sahibine, adımlar iki tarafa.
CREATE OR REPLACE FUNCTION core.bidding_view(p_listing uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  b       core.biddings%ROWTYPE;
  v_owner uuid;
  v_name  text;
  v_top   core.bids%ROWTYPE;
  v_win   core.bids%ROWTYPE;
  v_mine  bigint;
  v_n     integer;
  v_who   integer;
  v_int   uuid;
  v_party boolean;
BEGIN
  SELECT n.owner_id, n.name INTO v_owner, v_name FROM core.nodes n
   WHERE n.id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation';
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  PERFORM 1 FROM core.biddings WHERE listing_id = p_listing AND status = 'open' AND ends_at <= now();
  IF FOUND THEN
    PERFORM core.bidding_settle(p_listing);
  END IF;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  SELECT * INTO v_top FROM core.bids WHERE listing_id = p_listing ORDER BY CASE b.best WHEN 'low' THEN -amount_try ELSE amount_try END DESC LIMIT 1;
  SELECT count(*), count(DISTINCT bidder_id), CASE b.best WHEN 'low' THEN min(amount_try) FILTER (WHERE bidder_id = v_me)
         ELSE max(amount_try) FILTER (WHERE bidder_id = v_me) END INTO v_n, v_who, v_mine
    FROM core.bids WHERE listing_id = p_listing;
  SELECT * INTO v_win FROM core.bids WHERE id = b.winner_bid;
  v_party := v_me IS NOT NULL AND v_me IN (v_owner, v_win.bidder_id);
  IF v_party AND b.status = 'won' THEN
    SELECT i.id INTO v_int FROM core.intents i
     WHERE i.owner_id = v_owner AND i.phase = 'fulfil' AND i.constraints #>> '{match,quote,bid_id}' = b.winner_bid::text;
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'listing_id', p_listing, 'title', v_name, 'best', b.best, 'status', b.status, 'start', b.start_try, 'step', b.step_try, 'extend', b.extend_min,
    'started_at', b.started_at, 'ends_at', b.ends_at, 'now', now(), 'bids', v_n, 'bidders', v_who, 'top', v_top.amount_try,
    'next', CASE WHEN b.status = 'open' THEN core.bid_next(b, v_top.amount_try) END,
    'own', v_me IS NOT NULL AND v_me = v_owner, 'mine', v_mine,
    'leading', CASE WHEN v_mine IS NOT NULL AND b.status = 'open' THEN v_top.bidder_id = v_me END,
    'won', CASE WHEN v_mine IS NOT NULL AND b.winner_bid IS NOT NULL THEN v_win.bidder_id = v_me END,
    'winner', CASE WHEN v_me = v_owner AND b.status IN ('won', 'sold') THEN nullif(v_win.contact, '{}') END,
    'steps', CASE WHEN v_int IS NOT NULL THEN core.match_state(v_int) END));
END $$;

-- Kazanan: sırası gelen adımı onaylar ya da (ilk onayından önce) vazgeçer.
CREATE OR REPLACE FUNCTION core.bidding_step(p_listing uuid, p_step text, p_decision text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int uuid;
BEGIN
  SELECT i.id INTO v_int
    FROM core.biddings b
    JOIN core.bids w ON w.id = b.winner_bid AND w.bidder_id = core.current_owner()
    JOIN core.nodes n ON n.id = b.listing_id
    JOIN core.intents i ON i.owner_id = n.owner_id AND i.phase = 'fulfil' AND i.constraints #>> '{match,quote,bid_id}' = w.id::text
   WHERE b.listing_id = p_listing AND b.status = 'won';
  IF v_int IS NULL THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF p_decision = 'confirm' THEN
    PERFORM core.step_apply(v_int, p_step, 'provider');
  ELSIF p_decision = 'decline' THEN
    PERFORM core.match_release(v_int, 'provider');
  ELSE
    RAISE EXCEPTION 'adim: gecersiz karar' USING ERRCODE = '22023';
  END IF;
END $$;

-- Teklif verdiğim ilanlar, son teklifimden eskiye.
CREATE OR REPLACE FUNCTION core.my_bids(p_limit integer DEFAULT 20) RETURNS SETOF jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_id uuid;
  v    jsonb;
BEGIN
  FOR v_id IN SELECT x.listing_id FROM core.bids x WHERE v_me IS NOT NULL AND x.bidder_id = v_me
               GROUP BY x.listing_id ORDER BY max(x.created_at) DESC LIMIT least(greatest(p_limit, 1), 100) LOOP
    v := core.bidding_view(v_id);
    IF v IS NOT NULL THEN
      RETURN NEXT v;
    END IF;
  END LOOP;
END $$;

-- Hesap birleşince teklifler de gider; kendi ilanına verilmiş duruma düşen teklif taşınmaz.
CREATE OR REPLACE FUNCTION core.bids_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_to uuid := (NEW.attributes ->> 'merged_into')::uuid;
BEGIN
  UPDATE core.bids x SET bidder_id = v_to FROM core.nodes n WHERE x.bidder_id = NEW.id AND n.id = x.listing_id AND n.owner_id <> v_to;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS nodes_bids_follow ON core.nodes;
CREATE TRIGGER nodes_bids_follow AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.attributes ? 'merged_into' AND NOT OLD.attributes ? 'merged_into') EXECUTE FUNCTION core.bids_follow();

-- Kaybeden ve sonuçlanan tekliflerin adı ve numarası 30 gün sonra silinir; tutar ve zaman kanıt olarak kalır.
CREATE OR REPLACE FUNCTION core.bids_forget() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_n integer;
BEGIN
  UPDATE core.bids x SET contact = '{}' FROM core.biddings b
   WHERE b.listing_id = x.listing_id AND b.status NOT IN ('open', 'won') AND b.decided_at < now() - interval '30 days' AND x.contact <> '{}';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.bidding_settle(uuid), core.biddings_due(integer), core.bidding_node(), core.bidding_intent(), core.bids_forget(),
  core.bid_place(uuid, bigint, jsonb, bytea, text), core.bidding_view(uuid), core.bidding_step(uuid, text, text), core.my_bids(integer),
  core.bids_follow(), core.bid_next(core.biddings, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.biddings_due(integer), core.bids_forget(), core.bid_place(uuid, bigint, jsonb, bytea, text), core.bidding_view(uuid),
  core.bidding_step(uuid, text, text), core.my_bids(integer) TO n3_app;

RESET ROLE;
COMMIT;
