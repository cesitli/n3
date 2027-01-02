-- =============================================================================
-- 145 — Kazanan vazgeçerse ya da ulaşılamazsa: sıradaki teklif ve vazgeçenin kaydı. Kişi başı depozito.
--
--   1. Sıradaki teklif: kazananla olmayınca ilan sahibi bir kez "sıradakine sor" der. Sıradaki en iyi teklifin sahibine, kendi verdiği
--      tutarla sorulur; süre işlem kaydındadır (`bid.next`, gün). Kabul ederse iş onunla sürer ve görüşme süresi (144) yeniden başlar.
--      İstemezse ya da süre dolarsa kendiliğinden bir sonrakine sorulur. Teklifi bağlamaz: kabul etmek zorunda değildir, etmemek kayda
--      geçmez. Yeniden ücret alınmaz. İlan sahibi yeniden yayınlarsa ya da işi kapatırsa soru düşer.
--   2. Kayıt: kazanıp bırakan (ya da ilan sahibinin "olmadı" dediği ve 3 gün içinde itiraz etmeyen) kişinin sonraki tekliflerinde ilan
--      sahibi bunu görür. Yalnız koşullarda bunu okumuş olanda (koşul sürümü b4) ve aynı roldeki işlerde.
--   3. Depozito kişi başınadır: ilan sahibi kaç kişilik ayıracağını seçer (`bid.places`), süre bitmeden ekleyebilir. Önce teklif
--      verenden başlayarak o kadar kişi güvencelidir; sonrakiler bunu görerek teklif verir. Cevapsız kapanışta yalnız güvenceli teklif
--      verenlerin payı yanar, kalanı sahibine döner.
--
-- 144 yeniden çalıştırılırsa bu da çalıştırılmalı.
-- Çalıştırma (depo klasöründen, 144'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/145_next_bid.sql
-- Ardından site yeniden başlatılır.
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
\set credit `cat db/seed/credit.json`
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

SELECT core.credit_seed(:'credit'::jsonb) AS fiyat_kalemi;

ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS passed uuid[] NOT NULL DEFAULT '{}';      -- sırası geçenler: bırakan, istemeyen, cevap vermeyen
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS offer_bid uuid;                           -- şu an sorulan teklif
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS offer_by timestamptz;
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_ops uuid[] NOT NULL DEFAULT '{}';  -- ayrılan krediler: ilki ve sonradan eklenenler
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_unit integer CHECK (deposit_unit > 0);       -- kişi başı pay, kuruş
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_places integer CHECK (deposit_places > 0);   -- kaç kişilik ayrıldı
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_burned integer;                              -- cevapsız kapanışta yanan, kuruş
CREATE INDEX IF NOT EXISTS biddings_offer_idx ON core.biddings (offer_by) WHERE offer_bid IS NOT NULL;

CREATE TABLE IF NOT EXISTS core.bid_walks (
  listing_id uuid NOT NULL,                        -- denetim izi: bilerek FK yok
  bidder_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  best       text NOT NULL,                        -- rol: ters ihalede veren, açık artırmada alan
  by         text NOT NULL CHECK (by IN ('owner', 'bidder')),      -- kimin sözü
  terms      text NOT NULL,
  at         timestamptz NOT NULL DEFAULT now(),
  denied_at  timestamptz,                          -- kazanan "doğru değil" dedi
  PRIMARY KEY (listing_id, bidder_id)
);
CREATE INDEX IF NOT EXISTS bid_walks_bidder_idx ON core.bid_walks (bidder_id);
ALTER TABLE core.bid_walks ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.bid_walks FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.bid_walks FROM PUBLIC;          -- okuma ve yazma yalnız fonksiyonla

-- Kazananı düşmüş ilanın, hâlâ biriyle eşleşmemiş işi; yoksa NULL (yeniden yayınlandı, kapandı, cevapsız kaldı).
CREATE OR REPLACE FUNCTION core.bid_free_intent(p_listing uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT i.id FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id AND n.status <> 'active' AND NOT n.attributes ? 'moderation'
    JOIN core.intents i ON i.owner_id = n.owner_id AND i.constraints ->> 'listing_id' = p_listing::text
   WHERE b.listing_id = p_listing AND b.status = 'dropped' AND NOT b.silent AND i.phase = 'awaiting_quotes' AND NOT i.constraints ? 'match'
     AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') AND core.bid_rule(p_listing) ? 'next' LIMIT 1
$$;

-- Sırası gelmemiş teklifler, en iyiden; her kişinin en iyisi.
CREATE OR REPLACE FUNCTION core.bid_rest(p_listing uuid) RETURNS SETOF core.bids
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.* FROM core.biddings b JOIN core.bids x ON x.listing_id = b.listing_id AND x.contact ? 'phone'
    JOIN core.nodes p ON p.id = x.bidder_id AND p.status = 'active'
   WHERE b.listing_id = p_listing AND x.bidder_id <> ALL (b.passed) AND x.bidder_id IS DISTINCT FROM (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid)
     AND x.id = (SELECT y.id FROM core.bids y WHERE y.listing_id = b.listing_id AND y.bidder_id = x.bidder_id
                  ORDER BY CASE b.best WHEN 'low' THEN -y.amount_try ELSE y.amount_try END DESC LIMIT 1)
   ORDER BY CASE b.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC
$$;

-- İç: sıradakine sor; kalmadıysa false ve ilan sahibine haber.
CREATE OR REPLACE FUNCTION core.bid_offer_next(p_listing uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  x       core.bids%ROWTYPE;
  v_owner uuid := (SELECT owner_id FROM core.nodes WHERE id = p_listing);
  v_int   uuid := core.bid_free_intent(p_listing);
BEGIN
  IF v_int IS NOT NULL THEN
    SELECT * INTO x FROM core.bid_rest(p_listing) LIMIT 1;
  END IF;
  IF x.id IS NULL THEN
    UPDATE core.biddings SET offer_bid = NULL, offer_by = NULL WHERE listing_id = p_listing;
    IF v_int IS NOT NULL THEN
      INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
      VALUES (v_owner, v_int, 'notify_owner', jsonb_build_object('bidding', 'none_left', 'listing_id', p_listing));
    END IF;
    RETURN false;
  END IF;
  UPDATE core.biddings SET offer_bid = x.id, offer_by = now() + make_interval(days => (core.bid_rule(p_listing) ->> 'next')::int) WHERE listing_id = p_listing;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (x.bidder_id, 'system', 'app', 'internal', 'bid_offered', jsonb_build_object('listing_id', p_listing, 'bid_id', x.id, 'amount_try', x.amount_try));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (x.bidder_id, 'notify_owner', jsonb_build_object('bidding', 'offer', 'listing_id', p_listing));
  RETURN true;
END $$;

-- İlan sahibi: sıradakine sor (true) ya da sormayı bırak (false).
CREATE OR REPLACE FUNCTION core.bid_next_ask(p_listing uuid, p_on boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE b core.biddings%ROWTYPE;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = core.current_owner()) THEN
    RAISE EXCEPTION 'teklif: ilan bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.intents WHERE id = core.bid_free_intent(p_listing) FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF core.bid_free_intent(p_listing) IS NULL THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF p_on IS NOT TRUE THEN
    UPDATE core.biddings SET offer_bid = NULL, offer_by = NULL WHERE listing_id = p_listing;
  ELSIF b.offer_bid IS NULL AND NOT core.bid_offer_next(p_listing) THEN
    RAISE EXCEPTION 'teklif: siradaki yok' USING ERRCODE = '55000';
  END IF;
END $$;

-- Sırası gelen kişinin cevabı. Kabul: kazanan odur, iş onunla sürer.
CREATE OR REPLACE FUNCTION core.bid_offer_answer(p_listing uuid, p_yes boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_int   uuid := core.bid_free_intent(p_listing);
  v_owner uuid := (SELECT owner_id FROM core.nodes WHERE id = p_listing);
  b       core.biddings%ROWTYPE;
  x       core.bids%ROWTYPE;
BEGIN
  PERFORM 1 FROM core.intents WHERE id = v_int FOR UPDATE;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  SELECT * INTO x FROM core.bids WHERE id = b.offer_bid AND bidder_id = v_me;
  IF x.id IS NULL OR p_yes IS NULL OR b.offer_by <= now() OR core.bid_free_intent(p_listing) IS NULL THEN
    RAISE EXCEPTION 'teklif: sira gecti' USING ERRCODE = '55000';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', 'bid_offer_answer', jsonb_build_object('listing_id', p_listing, 'bid_id', x.id, 'yes', p_yes));
  IF NOT p_yes THEN
    UPDATE core.biddings SET passed = array_append(passed, v_me) WHERE listing_id = p_listing;
    PERFORM core.bid_offer_next(p_listing);
    RETURN;
  END IF;
  UPDATE core.biddings SET status = 'won', winner_bid = x.id, decided_at = now(), offer_bid = NULL, offer_by = NULL,
         talked_at = NULL, talked_by = NULL, denied_at = NULL, left_by = NULL, nudged_at = NULL WHERE listing_id = p_listing;
  UPDATE core.intents
     SET phase = 'fulfil', state = 'awaiting_external', ttl_expires_at = greatest(ttl_expires_at, now() + interval '30 days'),
         constraints = constraints || jsonb_build_object('match', jsonb_build_object(
           'id', uuidv7(), 'steps', b.steps, 'at', now(),
           'quote', jsonb_build_object('listing_id', p_listing, 'bid_id', x.id, 'provider', x.contact ->> 'name', 'price', x.amount_try, 'currency', 'TRY',
                                       'price_source', 'bid', 'best', b.best, 'verified', true, 'received_at', x.created_at)))
   WHERE id = v_int;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_owner, v_int, 'system', 'app', 'internal', 'bidding_won', jsonb_build_object('listing_id', p_listing, 'bid_id', x.id, 'amount_try', x.amount_try, 'next', true)),
         (v_me, NULL, 'system', 'app', 'internal', 'bid_won', jsonb_build_object('listing_id', p_listing, 'bid_id', x.id, 'amount_try', x.amount_try, 'next', true));
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (v_owner, v_int, 'notify_owner', jsonb_build_object('bidding', 'won', 'listing_id', p_listing));
END $$;

-- Cevapsız kalan sorular: kişi geçilir, sıradakine sorulur. Dönüş: kaç soru düştü.
CREATE OR REPLACE FUNCTION core.bid_offers_due(p_limit integer DEFAULT 200) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id uuid;
  b    core.biddings%ROWTYPE;
  v_n  integer := 0;
BEGIN
  FOR v_id IN SELECT listing_id FROM core.biddings WHERE offer_bid IS NOT NULL AND offer_by <= now() ORDER BY offer_by LIMIT least(greatest(p_limit, 1), 2000) LOOP
    BEGIN
      PERFORM 1 FROM core.intents WHERE id = core.bid_free_intent(v_id) FOR UPDATE;
      SELECT * INTO b FROM core.biddings WHERE listing_id = v_id AND offer_bid IS NOT NULL AND offer_by <= now() FOR UPDATE;
      CONTINUE WHEN NOT FOUND;
      UPDATE core.biddings SET passed = array_append(passed, (SELECT bidder_id FROM core.bids WHERE id = b.offer_bid)) WHERE listing_id = v_id;
      PERFORM core.bid_offer_next(v_id);
      v_n := v_n + 1;
    EXCEPTION WHEN OTHERS THEN
      RAISE WARNING 'siradaki teklif sorulamadi (%): %', v_id, SQLERRM;
    END;
  END LOOP;
  RETURN v_n;
END $$;

-- 144'teki işlev; farkı bırakanın kaydı ve sıradaki kişiye geçişte kaybedenlere yeniden haber gitmemesi
CREATE OR REPLACE FUNCTION core.bidding_over() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ans jsonb;
  v_by  text;
  w     core.bids%ROWTYPE;
BEGIN
  IF NEW.status = 'won' THEN
    v_ans := core.bid_rule(NEW.listing_id) -> 'answer';      -- kaydında yoksa süre işlemez
    UPDATE core.biddings SET answer_by = now() + make_interval(days => (v_ans ->> 'days')::int), remind_at = now() + make_interval(days => (v_ans ->> 'remind')::int)
     WHERE listing_id = NEW.listing_id;
    IF OLD.status <> 'open' THEN      -- sıradaki kişiye geçti: kaybedenler sonucu zaten duydu
      RETURN NULL;
    END IF;
    INSERT INTO core.jobs (owner_id, job_type, payload)
    SELECT DISTINCT x.bidder_id, 'notify_owner', jsonb_build_object('bidding', 'lost', 'listing_id', NEW.listing_id) FROM core.bids x
     WHERE x.listing_id = NEW.listing_id AND x.bidder_id <> (SELECT bidder_id FROM core.bids WHERE id = NEW.winner_bid);
    RETURN NULL;
  END IF;
  IF NEW.status = 'dropped' AND NOT NEW.silent THEN
    UPDATE core.biddings b SET left_by = CASE WHEN n.owner_id = core.current_owner() THEN 'owner' ELSE 'bidder' END
      FROM core.nodes n WHERE b.listing_id = NEW.listing_id AND n.id = b.listing_id AND core.current_owner() IS NOT NULL;
  END IF;
  IF NEW.status = 'dropped' AND NOT NEW.silent THEN
    SELECT * INTO w FROM core.bids WHERE id = NEW.winner_bid;
    SELECT left_by INTO v_by FROM core.biddings WHERE listing_id = NEW.listing_id;
    UPDATE core.biddings SET passed = array_append(passed, w.bidder_id) WHERE listing_id = NEW.listing_id;
    -- Kazanan bıraktı ya da ilan sahibi onunla olmadığını söyledi. İşini toptan iptal eden ilan sahibi kazanana söz yazmış sayılmaz.
    IF v_by IS NOT NULL AND NOT (v_by = 'owner' AND EXISTS (SELECT 1 FROM core.intents i JOIN core.nodes n ON n.id = NEW.listing_id AND n.owner_id = i.owner_id
                                                             WHERE i.constraints ->> 'listing_id' = NEW.listing_id::text AND i.state = 'cancelled')) THEN
      INSERT INTO core.bid_walks (listing_id, bidder_id, best, by, terms) VALUES (NEW.listing_id, w.bidder_id, NEW.best, v_by, w.terms)
      ON CONFLICT (listing_id, bidder_id) DO NOTHING;
    END IF;
  END IF;
  IF NEW.status = 'cancelled' OR NEW.status = 'dropped' AND NEW.denied_at IS NOT NULL THEN
    PERFORM core.bid_fees_back(NEW.listing_id, CASE WHEN NEW.status = 'cancelled' THEN 'ilan kaldırıldı' ELSE 'kazanan aranmadığını bildirdi' END);
  END IF;
  PERFORM core.bid_deposit_end(NEW.listing_id, NEW.silent);
  RETURN NULL;
END $$;

-- 144'teki işlev; farkı ilan sahibinin "olmadı" dediği kazananın, iş başkasına geçse de itiraz edebilmesi
CREATE OR REPLACE FUNCTION core.bid_deniable(b core.biddings, p_int uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(b.denied_at IS NULL AND b.talked_by = 'owner' AND b.status = 'won'
                  AND (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid) = core.current_owner()
                  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(core.match_state(p_int) -> 'steps') s WHERE (s ->> 'provider')::boolean), false)
      OR EXISTS (SELECT 1 FROM core.bid_walks k WHERE k.listing_id = b.listing_id AND k.bidder_id = core.current_owner() AND k.by = 'owner'
                    AND k.denied_at IS NULL AND k.at > now() - interval '3 days')
$$;

CREATE OR REPLACE FUNCTION core.bidding_talked(p_listing uuid, p_called boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_owner uuid := (SELECT owner_id FROM core.nodes WHERE id = p_listing);
  v_side  text;
  v_int   uuid;
  b       core.biddings%ROWTYPE;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  v_side := CASE WHEN v_me = v_owner THEN 'owner' WHEN v_me = (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid)
                  OR EXISTS (SELECT 1 FROM core.bid_walks WHERE listing_id = p_listing AND bidder_id = v_me) THEN 'bidder' END;
  IF v_side IS NULL OR p_called IS NULL OR NOT p_called AND v_side = 'owner' THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF p_called THEN
    UPDATE core.biddings SET talked_at = coalesce(talked_at, now()), talked_by = v_side, denied_at = CASE WHEN v_side = 'owner' THEN denied_at END
     WHERE listing_id = p_listing AND status = 'won' AND (v_side = 'owner' OR v_me = (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid)) AND (talked_at IS NULL OR v_side = 'bidder' AND talked_by = 'owner');
  ELSE
    SELECT i.id INTO v_int FROM core.intents i WHERE i.owner_id = v_owner AND i.phase = 'fulfil' AND i.constraints #>> '{match,quote,bid_id}' = b.winner_bid::text;
    IF core.bid_deniable(b, v_int) IS NOT TRUE THEN
      RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
    END IF;
    UPDATE core.bid_walks SET denied_at = now() WHERE listing_id = p_listing AND bidder_id = v_me AND by = 'owner' AND denied_at IS NULL;
    IF NOT FOUND THEN                                 -- iş sürüyor
      UPDATE core.biddings SET denied_at = now() WHERE listing_id = p_listing;
    ELSIF b.status = 'dropped' AND b.offer_bid IS NULL THEN
      PERFORM core.bid_fees_back(p_listing, 'kazanan ile ilan sahibinin sözü çelişti');
    END IF;
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (v_owner, v_int, 'notify_owner', jsonb_build_object('bidding', 'denied', 'listing_id', p_listing));
  END IF;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', 'bid_talked', jsonb_build_object('listing_id', p_listing, 'side', v_side, 'called', p_called));
  RETURN true;
END $$;

-- 3. Depozito kişi başınadır. İlan sahibi kaç kişilik ayıracağını seçer; süre bitmeden ekleyebilir. p_kurus: gördüğü kişi başı tutar.
DROP FUNCTION IF EXISTS core.bid_deposit_set(uuid, boolean, integer);
CREATE OR REPLACE FUNCTION core.bid_deposit_set(p_listing uuid, p_on boolean, p_kurus integer, p_places integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_key  text := core.bid_rule(p_listing) ->> 'deposit';
  v_type text;
  v_unit integer;
  v_op   uuid;
  b      core.biddings%ROWTYPE;
  p      record;
BEGIN
  SELECT attributes ->> 'type' INTO v_type FROM core.nodes
   WHERE id = p_listing AND owner_id = v_me AND kind = 'listing' AND status = 'active' AND NOT attributes ? 'moderation' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'teklif: ilan bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF NOT FOUND OR b.status <> 'open' OR b.ends_at <= now() THEN
    RAISE EXCEPTION 'teklif: sure bitti' USING ERRCODE = '55000';
  END IF;
  IF p_on IS NULL OR NOT p_on AND b.deposit_op IS NULL THEN
    RETURN;
  END IF;
  IF p_on THEN
    IF p_places IS NULL OR NOT core.bid_places(p_listing) @> to_jsonb(p_places) OR b.deposit_op IS NOT NULL AND b.deposit_unit IS NULL THEN
      RAISE EXCEPTION 'teklif: kisi sayisi' USING ERRCODE = '22023';
    END IF;
    IF core.bid_deposit_price(p_listing) IS NULL THEN
      RAISE EXCEPTION 'fiyat aktif degil' USING ERRCODE = 'N3K03';
    END IF;
    IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
      RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
    END IF;
    PERFORM core.credit_lock(v_me);
    SELECT * INTO p FROM core.credit_price_calc(v_key, jsonb_build_object('type_key', v_type));
    v_unit := coalesce(b.deposit_unit, p.amount_kurus);      -- sonradan eklenen de ilk söylenen pay kadardır
    IF p_kurus IS DISTINCT FROM v_unit THEN
      RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
    END IF;
    PERFORM core.credit_release_expired_for(v_me);
    v_op := core.credit_take(v_me, 'hold', v_unit * p_places, coalesce(core.current_actor(), v_me), v_key, p.version, 'listing', p_listing, NULL,
                             'deposit:' || uuidv7(), now() + make_interval(hours => p.hold_ttl_hours), NULL);
    UPDATE core.biddings SET deposit_op = coalesce(deposit_op, v_op), deposit_ops = array_append(deposit_ops, v_op), deposit_unit = v_unit,
           deposit_places = coalesce(deposit_places, 0) + p_places, deposit_kurus = coalesce(deposit_kurus, 0) + v_unit * p_places
     WHERE listing_id = p_listing;
  ELSE
    IF EXISTS (SELECT 1 FROM core.bids WHERE listing_id = p_listing) THEN
      RAISE EXCEPTION 'teklif: depozito kalir' USING ERRCODE = '55000';
    END IF;
    PERFORM core.credit_settle(o, false, 'depozitodan vazgeçildi') FROM unnest(array_append(array_remove(b.deposit_ops, b.deposit_op), b.deposit_op)) o;
    UPDATE core.biddings SET deposit_op = NULL, deposit_ops = '{}', deposit_kurus = NULL, deposit_unit = NULL, deposit_places = NULL WHERE listing_id = p_listing;
  END IF;
  -- Rıza kanıtı: neyi, ne zaman kabul etti
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', 'bid_deposit', jsonb_build_object('listing_id', p_listing, 'on', p_on, 'kurus', coalesce(v_unit, b.deposit_unit),
          'places', p_places, 'terms', 'd2'));
END $$;

-- Ayrılabilecek kişi sayıları (işlem kaydından)
CREATE OR REPLACE FUNCTION core.bid_places(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(core.bid_rule(p_listing) -> 'places', '[10]')
$$;

-- Depozitonun karşıladığı kişiler: ilk teklif verme sırasına göre. Kişi sayısı yazılmamış eski depozitoda herkes.
CREATE OR REPLACE FUNCTION core.bid_covered(b core.biddings) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.bidder_id FROM core.bids x WHERE b.deposit_op IS NOT NULL AND x.listing_id = b.listing_id
   GROUP BY x.bidder_id ORDER BY min(x.created_at), min(x.id::text) LIMIT CASE WHEN b.deposit_unit IS NOT NULL THEN b.deposit_places END
$$;

-- 144'teki işlev; farkı payın kişi başı olması: yalnız teklif verenlerin payı harcanır, kalanı sahibine döner.
CREATE OR REPLACE FUNCTION core.bid_deposit_end(p_listing uuid, p_share boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  b       core.biddings%ROWTYPE;
  l       core.credit_ledger%ROWTYPE;
  v_who   uuid[] := '{}';
  v_each  integer;
  v_lot   uuid;
  v_id    uuid;
  v_ok    boolean := true;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF b.deposit_op IS NULL OR b.deposit_end IS NOT NULL THEN
    RETURN;
  END IF;
  SELECT * INTO l FROM core.credit_ledger WHERE op_id = b.deposit_op AND entry_kind = 'hold' LIMIT 1;
  IF p_share THEN
    SELECT coalesce(array_agg(o), '{}') INTO v_who FROM core.bid_covered(b) o JOIN core.nodes n ON n.id = o AND n.status = 'active';
    v_each := coalesce(b.deposit_unit, b.deposit_kurus / nullif(cardinality(v_who), 0));
  END IF;
  -- Önce ayrılanın tamamı çözülür, sonra yalnız yanan pay harcanır. Ayrılan kredinin süresi geçmişse harcanamaz: o zaman hediye de verilmez.
  FOREACH v_id IN ARRAY array_append(array_remove(b.deposit_ops, b.deposit_op), b.deposit_op) LOOP
    IF core.credit_settle(v_id, false, CASE WHEN p_share THEN 'ilan cevapsız kaldı' ELSE 'depozito geri döndü' END) <> 'released' THEN
      v_ok := false;
    END IF;
  END LOOP;
  IF v_ok AND coalesce(v_each, 0) > 0 AND cardinality(v_who) > 0 THEN
    BEGIN
      PERFORM core.credit_take(l.owner_id, 'spend', v_each * cardinality(v_who), NULL, l.price_key, l.price_version, 'listing', p_listing, NULL,
                               'bid_burn:' || p_listing, NULL, 'ilan sahibi cevap vermedi');
    EXCEPTION WHEN SQLSTATE 'N3K01' THEN      -- ayrılan kredinin kullanım süresi bu arada bitmiş
      v_ok := false;
    END;
  ELSE
    v_ok := false;
  END IF;
  IF NOT v_ok THEN
    UPDATE core.biddings SET deposit_end = 'back' WHERE listing_id = p_listing;
    RETURN;
  END IF;
  FOREACH v_id IN ARRAY v_who LOOP
    v_lot := uuidv7();
    PERFORM core.credit_lock(v_id);
    INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, ref_kind, ref_id, lot_expires_at, idem_key, reason)
    VALUES (v_lot, v_id, v_lot, v_lot, 'bonus', v_each, l.price_key, 'listing', p_listing, now() + interval '1 year', 'bid_share:' || p_listing,
            'cevapsız kalan ilan için hediye');
  END LOOP;
  UPDATE core.biddings SET deposit_end = 'shared', deposit_share = v_each, deposit_burned = v_each * cardinality(v_who) WHERE listing_id = p_listing;
END $$;

-- Depozitonun bakana görünen hali
CREATE OR REPLACE FUNCTION core.bid_deposit_face(b core.biddings) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_who uuid[];
  v_bid boolean := EXISTS (SELECT 1 FROM core.bids WHERE listing_id = b.listing_id AND bidder_id = v_me);
BEGIN
  IF b.deposit_op IS NULL OR NOT (b.status IN ('open', 'won') OR v_bid OR EXISTS (SELECT 1 FROM core.nodes WHERE id = b.listing_id AND owner_id = v_me)) THEN
    RETURN NULL;
  END IF;
  SELECT coalesce(array_agg(o), '{}') INTO v_who FROM core.bid_covered(b) o;
  RETURN jsonb_strip_nulls(jsonb_build_object('kurus', b.deposit_kurus, 'unit', b.deposit_unit, 'places', b.deposit_places, 'taken', cardinality(v_who),
    'end', b.deposit_end, 'burned', b.deposit_burned, 'covered', CASE WHEN v_bid THEN v_me = ANY (v_who) END,
    'share', CASE WHEN v_me = ANY (v_who) THEN b.deposit_share END));
END $$;

-- 144'teki işlev; farkı sıradaki teklif ve bırakanın kaydı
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
  v_free  uuid;
  v_off   core.bids%ROWTYPE;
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
  v_free := core.bid_free_intent(p_listing);
  IF v_free IS NOT NULL AND b.offer_by > now() THEN
    SELECT * INTO v_off FROM core.bids WHERE id = b.offer_bid;
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'listing_id', p_listing, 'title', v_name, 'best', b.best, 'status', b.status, 'start', b.start_try, 'step', b.step_try, 'extend', b.extend_min,
    'started_at', b.started_at, 'ends_at', b.ends_at, 'now', now(), 'bids', v_n, 'bidders', v_who, 'top', CASE WHEN b.status IN ('won', 'sold') THEN v_win.amount_try ELSE v_top.amount_try END,
    'next', CASE WHEN b.status = 'open' THEN core.bid_next(b, v_top.amount_try) END,
    'own', v_me IS NOT NULL AND v_me = v_owner, 'mine', v_mine,
    'leading', CASE WHEN v_mine IS NOT NULL AND b.status = 'open' THEN v_top.bidder_id = v_me END,
    'won', CASE WHEN v_mine IS NOT NULL AND b.winner_bid IS NOT NULL THEN v_win.bidder_id = v_me END,
    'winner', CASE WHEN v_me = v_owner AND b.status IN ('won', 'sold') THEN nullif(v_win.contact, '{}') || jsonb_strip_nulls(jsonb_build_object('note', v_win.note)) END,
    'winner_face', CASE WHEN v_mine IS NOT NULL AND v_win.bidder_id <> v_me AND v_win.terms >= 'b3' THEN core.bid_face(v_win) END,
    'answer_days', (core.bid_rule(p_listing) #>> '{answer,days}')::int,
    'answer_by', CASE WHEN v_party AND b.status = 'won' AND b.talked_at IS NULL THEN b.answer_by END,
    'nudged', CASE WHEN v_party AND b.status = 'won' AND b.talked_at IS NULL AND b.nudged_at IS NOT NULL THEN true END,
    'silent', CASE WHEN b.silent AND (v_me = v_owner OR v_mine IS NOT NULL) THEN true END,
    'fee_back', CASE WHEN v_mine IS NOT NULL THEN (SELECT CASE WHEN f.amount_kurus > 0 THEN f.back_at IS NOT NULL END FROM core.bid_fees f
                                                    WHERE f.listing_id = p_listing AND f.bidder_id = v_me AND f.back_at IS NOT NULL) END,
    'deposit', core.bid_deposit_face(b),
    'deposit_offer', CASE WHEN v_me = v_owner AND b.status = 'open' AND (b.deposit_op IS NULL OR b.deposit_unit IS NOT NULL) AND core.bid_deposit_price(p_listing) IS NOT NULL
                          THEN jsonb_build_object('unit', coalesce(b.deposit_unit, core.bid_deposit_price(p_listing)), 'places', core.bid_places(p_listing)) END,
    'can_deny', CASE WHEN v_mine IS NOT NULL AND core.bid_deniable(b, v_int) THEN true END,
    -- Sıradaki teklif (145): ilan sahibine kaç kişi kaldığı ya da kimin cevabının beklendiği, sırası gelene teklifi
    'next_left', CASE WHEN v_me = v_owner AND v_free IS NOT NULL AND v_off.id IS NULL THEN nullif((SELECT count(DISTINCT bidder_id) FROM core.bid_rest(p_listing)), 0) END,
    'next_top', CASE WHEN v_me = v_owner AND v_free IS NOT NULL AND v_off.id IS NULL THEN (SELECT amount_try FROM core.bid_rest(p_listing) LIMIT 1) END,
    'offer', CASE WHEN v_off.id IS NOT NULL AND v_me IN (v_owner, v_off.bidder_id) THEN jsonb_build_object('by', b.offer_by, 'amount', v_off.amount_try, 'mine', v_off.bidder_id = v_me) END,
    'round', nullif(cardinality(b.passed), 0),
    'walked', (SELECT k.by FROM core.bid_walks k WHERE k.listing_id = p_listing AND k.bidder_id = v_me),
    'denied', CASE WHEN v_party AND b.denied_at IS NOT NULL THEN true END,
    -- sicil aynı roldeki işlerden (talep açan ya da satan)
    'owner_denied', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id
                             WHERE o.owner_id = v_owner AND s.best = b.best AND s.listing_id <> p_listing
                               AND (s.denied_at IS NOT NULL AND s.status <> 'sold'
                                    OR EXISTS (SELECT 1 FROM core.bid_walks k WHERE k.listing_id = s.listing_id AND k.denied_at IS NOT NULL))), 0),
    'owner_silent', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id WHERE s.silent AND s.best = b.best AND o.owner_id = v_owner), 0),
    'steps', CASE WHEN v_int IS NOT NULL THEN core.match_state(v_int) END));
END $$;

-- 144'teki işlev; farkı teklif verenin kazanıp bırakma sayısı
CREATE OR REPLACE FUNCTION core.bid_list(p_listing uuid, p_limit integer DEFAULT 50) RETURNS SETOF jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH a AS (
    SELECT b.listing_id, b.best, b.winner_bid, n.owner_id = core.current_owner() AS own, b.status <> 'open' AS done,
           EXISTS (SELECT 1 FROM core.bids i WHERE i.listing_id = b.listing_id AND i.bidder_id = core.current_owner()) AS mine
      FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id
     WHERE b.listing_id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation'
  ), who AS (
    SELECT x.bidder_id, row_number() OVER (ORDER BY min(x.created_at), min(x.id::text)) AS no, max(x.terms) >= 'b2' AS told, max(x.terms) >= 'b4' AS told4 FROM core.bids x WHERE x.listing_id = p_listing GROUP BY 1
  ), top AS (
    SELECT x.* FROM core.bids x, a WHERE x.listing_id = a.listing_id
     ORDER BY CASE a.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC LIMIT least(greatest(p_limit, 1), 200)
  )
  SELECT jsonb_strip_nulls(jsonb_build_object(
           'amount', x.amount_try, 'at', x.created_at,
           'mine', CASE WHEN x.bidder_id = core.current_owner() THEN true END,
           'won', CASE WHEN x.id = a.winner_bid THEN true END,
           -- şartı ilan sahibi ve yazan görür; süre bitince kazananınkini öteki teklif verenler de (koşul sürümü b3)
           'note', CASE WHEN a.own OR x.bidder_id = core.current_owner() OR a.done AND a.mine AND x.id = a.winner_bid AND x.terms >= 'b3' THEN x.note END,
           'who', CASE WHEN a.own THEN w.no END,
           'left', CASE WHEN a.own AND w.told4 THEN nullif((SELECT count(*) FROM core.bid_walks k WHERE k.bidder_id = x.bidder_id AND k.best = a.best AND k.terms >= 'b4' AND k.by = 'bidder'), 0) END,
           -- ilan sahibinin sözü: kazanan 3 gün içinde itiraz etmediyse görünür
           'failed', CASE WHEN a.own AND w.told4 THEN nullif((SELECT count(*) FROM core.bid_walks k WHERE k.bidder_id = x.bidder_id AND k.best = a.best AND k.terms >= 'b4' AND k.by = 'owner'
                                                                AND k.denied_at IS NULL AND k.at <= now() - interval '3 days'), 0) END,
           'done', CASE WHEN a.own AND w.told THEN
              (SELECT count(*) FROM core.results r WHERE r.state = 'confirmed' AND x.bidder_id IN (r.provider_id, r.customer_id))
            + (SELECT count(*) FROM core.biddings d JOIN core.bids y ON y.id = d.winner_bid WHERE d.status = 'sold' AND y.bidder_id = x.bidder_id) END))
    FROM top x JOIN a ON true JOIN who w USING (bidder_id)
   ORDER BY CASE a.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC
$$;

-- 144'teki işlev; farkı cevapsız kalan sorular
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
  RETURN v_n + core.biddings_silence() + core.bid_offers_due();
END $$;

REVOKE ALL ON FUNCTION core.bid_free_intent(uuid), core.bid_rest(uuid), core.bid_offer_next(uuid), core.bid_next_ask(uuid, boolean),
  core.bid_offer_answer(uuid, boolean), core.bid_offers_due(integer), core.bid_deposit_set(uuid, boolean, integer, integer), core.bid_places(uuid),
  core.bid_covered(core.biddings), core.bid_deposit_end(uuid, boolean), core.bid_deposit_face(core.biddings) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.bid_next_ask(uuid, boolean), core.bid_offer_answer(uuid, boolean), core.bid_deposit_set(uuid, boolean, integer, integer) TO n3_app;

RESET ROLE;
COMMIT;
