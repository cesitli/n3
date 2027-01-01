-- =============================================================================
-- 144 — Teklif ücreti, teklifte şart, kazananın görünmesi, cevapsız kalan ilan, seçmeli depozito.
--
--   1. Ücret: süreli ilana (140, 141) teklif veren, ilan başına bir kez `bid_fee` kalemini öder; yeniden teklif vermek ücretsizdir.
--      Kalem fiyatsız ve kapalı yüklenir: iki finans yöneticisi açana kadar teklif ücretsizdir. İlk X ilan ücretsiz olabilir
--      (free_first). İlan kaldırılırsa ya da ilan sahibi kazananı aramazsa ücret krediye, ücretsiz hak da hesaba döner.
--   2. Şart: teklife kısa not ("malzeme dahil, 3 günde biter"). İlan sahibi hepsini görür.
--   3. Kazanan: süre bitince kaybedenler kazananın tutarını, şartını ve kısaltılmış adını görür (açık tek sayfası varsa adını).
--      Tam ad ve numara yine yalnız ilan sahibine. Yalnız bunu koşullarda okumuş kazanan için (koşul sürümü b3).
--   4. Cevapsız ilan: süre bitince iki taraftan biri 3 gün içinde "görüştük" demezse iş "İlan sahibi cevap vermedi" diye kapanır,
--      ücretler döner, sonraki ilanında kaç kez cevap vermediği yazar. Bir gün sonra hatırlatılır.
--      Bu dosyadan önce kazanılmış işler kendiliğinden kapanmaz. Hatırlatma en az bir gün önce gitmeden kapanmaz (site kapalı
--      kaldıysa süre uzar); ilanı yönetim gizlediyse sahibi cevapsız sayılmaz.
--   5. Söz çelişirse: ilan sahibi "görüştük" der ya da işi bırakır, kazanan "beni aramadı" derse ikisi de kaydolur, sahibine haber
--      gider, sonraki ilanında yazar; iş tamamlanmazsa ücretler döner.
--   6. Depozito (isteğe bağlı): ilan sahibi `bid_deposit` kadar kredisini ayırır, ilanda yazar. Teklif gelene kadar vazgeçebilir.
--      Yalnız cevapsız kapanışta (4) harcanır ve teklif verenlere eşit hediye kredi verilir: kredi hesaptan hesaba geçmez, hediyeyi
--      site verir, toplamı depozitoyu geçmez, paraya çevrilmez. Öteki her sonuçta (teklif gelmedi, kaldırıldı, tamamlandı, bırakıldı,
--      söz çelişti) bir kesinti olmadan geri döner. Kalem fiyatsız ve kapalı yüklenir.
--
-- Süreler, ücret ve depozito kalemi işlem kaydındadır (db/seed/actions.json, `bid`: answer, fee, deposit); burada işlem, tür ya da
-- aktör adı yoktur. Kaydında `answer` olmayan işlemde cevapsız kapanış, `fee` olmayanda ücret, `deposit` olmayanda depozito yoktur.
--
-- 140 ya da 141 yeniden çalıştırılırsa bu da çalıştırılmalı; 090 yeniden çalıştırılırsa da.
-- Çalıştırma (depo klasöründen, 143'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/144_bid_fee.sql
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
UPDATE core.nodes SET attributes = attributes || '{"basis": ["type_key"]}'
 WHERE owner_id IS NULL AND kind = 'price' AND name IN ('bid_fee', 'bid_deposit') AND NOT attributes ? 'basis';

ALTER TABLE core.bids ADD COLUMN IF NOT EXISTS note text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 300);
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS answer_by timestamptz;      -- bu ana kadar görüşülmezse iş kapanır
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS remind_at timestamptz;      -- bu anda hatırlatılır
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS talked_at timestamptz;
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS nudged_at timestamptz;
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS silent boolean NOT NULL DEFAULT false;
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS talked_by text CHECK (talked_by IN ('owner', 'bidder'));
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS left_by text CHECK (left_by IN ('owner', 'bidder'));       -- işi kim bıraktı
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS denied_at timestamptz;      -- kazanan "beni aramadı" dedi
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_op uuid;            -- ayrılan kredi (blokaj)
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_kurus integer CHECK (deposit_kurus > 0);
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_end text CHECK (deposit_end IN ('back', 'shared'));
ALTER TABLE core.biddings ADD COLUMN IF NOT EXISTS deposit_share integer;      -- kişi başına verilen hediye, kuruş
-- Hediye kredi bugüne kadar yalnız yüklemeyle geliyordu (077); depozitodan gelen de ayrı partidir
ALTER TABLE core.credit_ledger DROP CONSTRAINT IF EXISTS credit_ledger_bonus_chk;
ALTER TABLE core.credit_ledger ADD CONSTRAINT credit_ledger_bonus_chk
  CHECK (entry_kind <> 'bonus' OR amount_kurus > 0 AND lot_id = id AND (payment_id IS NOT NULL OR price_key IS NOT NULL AND ref_id IS NOT NULL));
CREATE INDEX IF NOT EXISTS biddings_answer_idx ON core.biddings (answer_by) WHERE status = 'won' AND talked_at IS NULL;
CREATE INDEX IF NOT EXISTS biddings_silent_idx ON core.biddings (listing_id) WHERE silent;

-- Alınan ücret ya da kullanılan ücretsiz hak (amount_kurus 0). back_at: geri döndü.
CREATE TABLE IF NOT EXISTS core.bid_fees (
  listing_id   uuid NOT NULL,                      -- denetim izi: bilerek FK yok
  bidder_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  price_key    text NOT NULL,
  amount_kurus integer NOT NULL CHECK (amount_kurus >= 0),
  op_id        uuid CHECK ((op_id IS NULL) = (amount_kurus = 0)),
  back_at      timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (listing_id, bidder_id)
);
CREATE INDEX IF NOT EXISTS bid_fees_bidder_idx ON core.bid_fees (bidder_id);
ALTER TABLE core.bid_fees ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.bid_fees FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.bid_fees FROM PUBLIC;           -- okuma ve yazma yalnız fonksiyonla

-- İlanın işleminin teklif kuralı (sözlükteki `bid` adımı)
CREATE OR REPLACE FUNCTION core.bid_rule(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_path_query_first(a.attributes, '$.steps[*].bid') FROM core.nodes n
    JOIN core.nodes a ON a.owner_id IS NULL AND a.kind = 'action' AND a.name = n.attributes ->> 'kind' WHERE n.id = p_listing AND n.kind = 'listing'
$$;

-- Bakan kişi bu ilana teklif verirse ne öder. state: none (ücret yok) · paid (bu ilanda alındı) · free (ücretsiz hak) · due
CREATE OR REPLACE FUNCTION core.bid_fee(p_listing uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_type  text;
  v_key   text := core.bid_rule(p_listing) ->> 'fee';
  v_first integer;
  v_used  integer;
  p       record;
BEGIN
  SELECT attributes ->> 'type' INTO v_type FROM core.nodes WHERE id = p_listing AND kind = 'listing';
  IF NOT FOUND OR v_key IS NULL OR 'fee' = ANY (coalesce(core.listing_closed(p_listing), '{}')) THEN
    RETURN '{"state": "none"}';
  END IF;
  -- Ücretten önce teklif vermiş olandan sonradan ücret istenmez
  IF EXISTS (SELECT 1 FROM core.bids WHERE listing_id = p_listing AND bidder_id = v_me) THEN
    RETURN '{"state": "paid"}';
  END IF;
  BEGIN
    SELECT * INTO p FROM core.credit_price_calc(v_key, jsonb_build_object('type_key', v_type));
  EXCEPTION WHEN SQLSTATE 'N3K03' THEN             -- kalem kapalı ya da bu türde fiyatı yok
    RETURN '{"state": "none"}';
  END;
  SELECT coalesce((attributes #>> '{rule,free_first}')::int, 0) INTO v_first
    FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = v_key AND status = 'active';
  SELECT count(*) INTO v_used FROM core.bid_fees WHERE bidder_id = v_me AND price_key = v_key AND amount_kurus = 0 AND back_at IS NULL;
  IF v_used < v_first THEN
    RETURN jsonb_build_object('state', 'free', 'key', v_key, 'first', v_first, 'left', v_first - v_used, 'amount_kurus', p.amount_kurus);
  END IF;
  RETURN jsonb_build_object('state', 'due', 'key', v_key, 'amount_kurus', p.amount_kurus);
END $$;

-- Ücretler geri: ilan kaldırıldı ya da ilan sahibi cevap vermedi. İkinci çağrı bir şey yapmaz.
CREATE OR REPLACE FUNCTION core.bid_fees_back(p_listing uuid, p_reason text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  f   core.bid_fees%ROWTYPE;
  v_n integer := 0;
BEGIN
  FOR f IN SELECT * FROM core.bid_fees WHERE listing_id = p_listing AND back_at IS NULL ORDER BY bidder_id FOR UPDATE LOOP
    IF f.op_id IS NOT NULL THEN
      PERFORM core.credit_refund(f.op_id, p_reason);
      v_n := v_n + 1;
    END IF;
    UPDATE core.bid_fees SET back_at = now() WHERE listing_id = f.listing_id AND bidder_id = f.bidder_id;
  END LOOP;
  RETURN v_n;
END $$;

-- Kazananın kaybedenlere görünen yüzü: kısaltılmış ad; yayında tek işletme sayfası varsa sayfanın adı ve adresi.
CREATE OR REPLACE FUNCTION core.bid_face(x core.bids) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w      text[] := regexp_split_to_array(btrim(coalesce(x.contact ->> 'name', '')), '\s+');
  v_ids  uuid[];
  v_page core.nodes%ROWTYPE;
BEGIN
  SELECT array_agg(n.id) INTO v_ids FROM (
    SELECT n.id FROM core.nodes n WHERE n.owner_id = x.bidder_id AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
       AND n.attributes ->> 'kind' = 'offer_booking' AND NOT n.attributes ? 'moderation' AND (n.attributes ->> 'expires_at')::timestamptz > now() LIMIT 2) n;
  IF cardinality(v_ids) = 1 THEN
    SELECT * INTO v_page FROM core.nodes WHERE id = v_ids[1];
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'name', coalesce(v_page.name, CASE WHEN w[1] <> '' THEN w[1] || CASE WHEN cardinality(w) > 1 THEN ' ' || left(w[cardinality(w)], 1) || '.' ELSE '' END END),
    'page', v_page.id, 'note', x.note, 'at', x.created_at));
END $$;

CREATE OR REPLACE FUNCTION core.bid_place(p_listing uuid, p_amount bigint, p_contact jsonb, p_phone_hash bytea, p_terms text,
                                          p_note text, p_fee_kurus integer) RETURNS uuid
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
  v_fee  jsonb;
  v_op   uuid;
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_me AND kind = 'phone' AND verified_at IS NOT NULL) THEN
    RAISE EXCEPTION 'teklif: numarani dogrula' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.identities WHERE owner_id = v_me AND kind = 'phone' AND verified_at IS NOT NULL AND value_hmac = p_phone_hash) THEN
    RAISE EXCEPTION 'teklif: numara farkli' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object' OR (p_contact - 'name' - 'phone') <> '{}'
     OR length(btrim(coalesce(p_contact ->> 'name', ''))) NOT BETWEEN 2 AND 60 OR core.has_hidden_chars(p_contact::text)
     OR coalesce(p_contact ->> 'phone', '') !~ '^\+[0-9]{8,15}$' OR length(coalesce(p_terms, '')) NOT BETWEEN 1 AND 20
     OR p_note IS NOT NULL AND (length(btrim(p_note)) NOT BETWEEN 1 AND 300 OR core.has_hidden_chars(p_note)) THEN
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
  -- Ücret: ilan başına bir kez. Teklifle aynı işlemde alınır; teklif yazılamazsa ücret de alınmaz.
  PERFORM core.credit_lock(v_me);
  v_fee := core.bid_fee(p_listing);
  IF v_fee ->> 'state' = 'due' THEN
    IF p_fee_kurus IS NULL THEN
      RAISE EXCEPTION 'teklif: ucret' USING ERRCODE = 'N3B02', DETAIL = v_fee ->> 'amount_kurus';
    END IF;
    v_op := core.credit_charge(v_fee ->> 'key', p_fee_kurus, 'listing', p_listing, 'bid:' || p_listing, 'spend', NULL,
                               jsonb_build_object('type_key', v_node.attributes ->> 'type'));
    INSERT INTO core.bid_fees (listing_id, bidder_id, price_key, amount_kurus, op_id) VALUES (p_listing, v_me, v_fee ->> 'key', p_fee_kurus, v_op);
  ELSIF v_fee ->> 'state' = 'free' THEN
    INSERT INTO core.bid_fees (listing_id, bidder_id, price_key, amount_kurus) VALUES (p_listing, v_me, v_fee ->> 'key', 0);
  END IF;
  INSERT INTO core.bids (listing_id, bidder_id, amount_try, contact, terms, note)
  VALUES (p_listing, v_me, p_amount, p_contact, p_terms, btrim(p_note)) RETURNING id INTO v_id;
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
-- Site yeniden başlayana kadar eski kod çalışır: ücret açıksa teklif alınmaz, açık değilse bugünkü gibi
CREATE OR REPLACE FUNCTION core.bid_place(p_listing uuid, p_amount bigint, p_contact jsonb, p_phone_hash bytea, p_terms text) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.bid_place(p_listing, p_amount, p_contact, p_phone_hash, p_terms, NULL::text, NULL::integer)
$$;

-- Bu ilanda ayrılabilecek depozito; işlemde yoksa, kalem kapalıysa ya da bu türde alınmıyorsa NULL.
CREATE OR REPLACE FUNCTION core.bid_deposit_price(p_listing uuid) RETURNS integer
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF 'fee' = ANY (coalesce(core.listing_closed(p_listing), '{}')) THEN
    RETURN NULL;
  END IF;
  RETURN (SELECT c.amount_kurus FROM core.nodes n, core.credit_price_calc(core.bid_rule(p_listing) ->> 'deposit', jsonb_build_object('type_key', n.attributes ->> 'type')) c
           WHERE n.id = p_listing AND n.kind = 'listing');
EXCEPTION WHEN SQLSTATE 'N3K03' THEN
  RETURN NULL;
END $$;

-- İlan sahibi depozito ayırır ya da (teklif gelmeden) vazgeçer. p_kurus: gördüğü tutar.
CREATE OR REPLACE FUNCTION core.bid_deposit_set(p_listing uuid, p_on boolean, p_kurus integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_type text;
  b      core.biddings%ROWTYPE;
  v_op   uuid;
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
  IF p_on IS NULL OR p_on = (b.deposit_op IS NOT NULL) THEN
    RETURN;
  END IF;
  IF p_on THEN
    IF core.bid_deposit_price(p_listing) IS NULL THEN
      RAISE EXCEPTION 'fiyat aktif degil' USING ERRCODE = 'N3K03';
    END IF;
    v_op := core.credit_charge(core.bid_rule(p_listing) ->> 'deposit', p_kurus, 'listing', p_listing, 'deposit:' || uuidv7(), 'hold', NULL,
                               jsonb_build_object('type_key', v_type));
    UPDATE core.biddings SET deposit_op = v_op, deposit_kurus = p_kurus WHERE listing_id = p_listing;
  ELSE
    IF EXISTS (SELECT 1 FROM core.bids WHERE listing_id = p_listing) THEN
      RAISE EXCEPTION 'teklif: depozito kalir' USING ERRCODE = '55000';
    END IF;
    PERFORM core.credit_settle(b.deposit_op, false, 'depozitodan vazgeçildi');
    UPDATE core.biddings SET deposit_op = NULL, deposit_kurus = NULL WHERE listing_id = p_listing;
  END IF;
  -- Rıza kanıtı: neyi, ne zaman kabul etti
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'internal', 'bid_deposit', jsonb_build_object('listing_id', p_listing, 'on', p_on, 'kurus', coalesce(p_kurus, b.deposit_kurus), 'terms', 'd1'));
END $$;

-- Depozitonun sonu. p_share: cevapsız kapandı, teklif verenlere eşit hediye kredi; değilse sahibine döner. Bir kez çalışır.
CREATE OR REPLACE FUNCTION core.bid_deposit_end(p_listing uuid, p_share boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  b       core.biddings%ROWTYPE;
  v_who   uuid[];
  v_each  integer;
  v_key   text := (SELECT l.price_key FROM core.biddings x JOIN core.credit_ledger l ON l.op_id = x.deposit_op AND l.entry_kind = 'hold' WHERE x.listing_id = p_listing LIMIT 1);
  v_lot   uuid;
  v_id    uuid;
BEGIN
  SELECT * INTO b FROM core.biddings WHERE listing_id = p_listing FOR UPDATE;
  IF b.deposit_op IS NULL OR b.deposit_end IS NOT NULL THEN
    RETURN;
  END IF;
  IF p_share THEN
    SELECT array_agg(o ORDER BY o) INTO v_who FROM (SELECT DISTINCT x.bidder_id AS o FROM core.bids x
      JOIN core.nodes n ON n.id = x.bidder_id AND n.status = 'active' WHERE x.listing_id = p_listing) t;
    v_each := b.deposit_kurus / nullif(cardinality(v_who), 0);
  END IF;
  -- Ayrılan kredinin süresi geçmişse harcanamaz: o zaman hediye de verilmez
  IF coalesce(v_each, 0) < 1 OR core.credit_settle(b.deposit_op, true, 'ilan sahibi cevap vermedi') NOT IN ('spent', 'already_spent') THEN
    PERFORM core.credit_settle(b.deposit_op, false, 'depozito geri döndü');
    UPDATE core.biddings SET deposit_end = 'back' WHERE listing_id = p_listing;
    RETURN;
  END IF;
  FOREACH v_id IN ARRAY v_who LOOP
    v_lot := uuidv7();
    PERFORM core.credit_lock(v_id);
    INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, ref_kind, ref_id, lot_expires_at, idem_key, reason)
    VALUES (v_lot, v_id, v_lot, v_lot, 'bonus', v_each, v_key, 'listing', p_listing, now() + interval '1 year', 'bid_share:' || p_listing,
            'cevapsız kalan ilan için hediye');
  END LOOP;
  UPDATE core.biddings SET deposit_end = 'shared', deposit_share = v_each WHERE listing_id = p_listing;
END $$;

-- Teklif toplama bitince: kaldırıldıysa ücretler döner; kazanan varsa görüşme süresi başlar, kaybedenlere de haber gider.
-- İş tamamlanınca, bırakılınca ya da teklif gelmeyince depozito döner; cevapsız kapanışı core.biddings_silence yürütür.
CREATE OR REPLACE FUNCTION core.bidding_over() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ans jsonb;
BEGIN
  IF NEW.status = 'won' THEN
    v_ans := core.bid_rule(NEW.listing_id) -> 'answer';      -- kaydında yoksa süre işlemez
    UPDATE core.biddings SET answer_by = now() + make_interval(days => (v_ans ->> 'days')::int), remind_at = now() + make_interval(days => (v_ans ->> 'remind')::int)
     WHERE listing_id = NEW.listing_id;
    INSERT INTO core.jobs (owner_id, job_type, payload)
    SELECT DISTINCT x.bidder_id, 'notify_owner', jsonb_build_object('bidding', 'lost', 'listing_id', NEW.listing_id) FROM core.bids x
     WHERE x.listing_id = NEW.listing_id AND x.bidder_id <> (SELECT bidder_id FROM core.bids WHERE id = NEW.winner_bid);
    RETURN NULL;
  END IF;
  IF NEW.status = 'dropped' AND NOT NEW.silent THEN
    UPDATE core.biddings b SET left_by = CASE WHEN n.owner_id = core.current_owner() THEN 'owner' ELSE 'bidder' END
      FROM core.nodes n WHERE b.listing_id = NEW.listing_id AND n.id = b.listing_id AND core.current_owner() IS NOT NULL;
  END IF;
  IF NEW.status = 'cancelled' OR NEW.status = 'dropped' AND NEW.denied_at IS NOT NULL THEN
    PERFORM core.bid_fees_back(NEW.listing_id, CASE WHEN NEW.status = 'cancelled' THEN 'ilan kaldırıldı' ELSE 'kazanan aranmadığını bildirdi' END);
  END IF;
  PERFORM core.bid_deposit_end(NEW.listing_id, NEW.silent);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS biddings_over ON core.biddings;
CREATE TRIGGER biddings_over AFTER UPDATE OF status ON core.biddings
  FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status AND NEW.status <> 'open') EXECUTE FUNCTION core.bidding_over();

-- Kazanan "beni aramadı" diyebilir mi: ilan sahibi görüştük dedi ya da işi bıraktı, kazanan henüz bir şey onaylamadı.
CREATE OR REPLACE FUNCTION core.bid_deniable(b core.biddings, p_int uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT b.denied_at IS NULL AND b.talked_by IS DISTINCT FROM 'bidder'
     AND (b.status = 'won' AND b.talked_by = 'owner'
            AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(core.match_state(p_int) -> 'steps') s WHERE (s ->> 'provider')::boolean)
          OR b.status = 'dropped' AND NOT b.silent AND b.left_by = 'owner' AND b.decided_at > now() - interval '3 days')
$$;

-- p_called: görüştük / beni aradı. Kazanan ayrıca false ile "beni aramadı" der: iş kapanmaz, sahibine haber gider, kayda geçer.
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
  v_side := CASE WHEN v_me = v_owner THEN 'owner' WHEN v_me = (SELECT bidder_id FROM core.bids WHERE id = b.winner_bid) THEN 'bidder' END;
  IF v_side IS NULL OR p_called IS NULL OR NOT p_called AND v_side = 'owner' THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF p_called THEN
    UPDATE core.biddings SET talked_at = coalesce(talked_at, now()), talked_by = v_side, denied_at = CASE WHEN v_side = 'owner' THEN denied_at END
     WHERE listing_id = p_listing AND status = 'won' AND (talked_at IS NULL OR v_side = 'bidder' AND talked_by = 'owner');
  ELSE
    SELECT i.id INTO v_int FROM core.intents i WHERE i.owner_id = v_owner AND i.phase = 'fulfil' AND i.constraints #>> '{match,quote,bid_id}' = b.winner_bid::text;
    IF core.bid_deniable(b, v_int) IS NOT TRUE THEN
      RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
    END IF;
    UPDATE core.biddings SET denied_at = now() WHERE listing_id = p_listing;
    IF b.status = 'dropped' THEN
      PERFORM core.bid_fees_back(p_listing, 'kazanan aranmadığını bildirdi');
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

-- Cevapsız kalanlar: önce hatırlatma, süre dolunca sonuç (süreler işlem kaydında). Hatırlatmadan sonra en az bir gün beklenir. Dönüş: kapatılan sayısı.
CREATE OR REPLACE FUNCTION core.biddings_silence(p_limit integer DEFAULT 200) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r     record;
  b     core.biddings%ROWTYPE;
  v_int core.intents%ROWTYPE;
  v_out core.nodes%ROWTYPE;
  v_n   integer := 0;
  v_hid boolean;
BEGIN
  SELECT * INTO v_out FROM core.nodes WHERE owner_id IS NULL AND kind = 'outcome' AND name = 'no_answer' AND status = 'active';
  FOR r IN SELECT w.listing_id, n.owner_id, w.winner_bid, w.nudged_at IS NOT NULL AS over FROM core.biddings w JOIN core.nodes n ON n.id = w.listing_id
            WHERE w.status = 'won' AND w.talked_at IS NULL AND (w.nudged_at IS NULL AND w.remind_at <= now() OR w.nudged_at IS NOT NULL AND w.answer_by <= now())
            ORDER BY w.answer_by LIMIT least(greatest(p_limit, 1), 2000) LOOP
    BEGIN
      -- Kilit sırası her yerde aynı: iş, ilan, teklif toplama
      SELECT * INTO v_int FROM core.intents WHERE owner_id = r.owner_id AND phase = 'fulfil' AND constraints #>> '{match,quote,bid_id}' = r.winner_bid::text
       LIMIT 1 FOR UPDATE;
      SELECT attributes ? 'moderation' INTO v_hid FROM core.nodes WHERE id = r.listing_id FOR UPDATE;
      SELECT * INTO b FROM core.biddings WHERE listing_id = r.listing_id AND status = 'won' AND talked_at IS NULL FOR UPDATE;
      CONTINUE WHEN NOT FOUND;
      -- Taraflardan biri bir adımı onayladıysa zaten görüşmüşlerdir
      IF v_int.id IS NOT NULL AND EXISTS (SELECT 1 FROM jsonb_array_elements(core.match_state(v_int.id) -> 'steps') s
                                           WHERE (s ->> 'requester')::boolean OR (s ->> 'provider')::boolean) THEN
        UPDATE core.biddings SET talked_at = now(), talked_by = 'bidder' WHERE listing_id = r.listing_id;
        CONTINUE;
      END IF;
      IF NOT r.over THEN
        UPDATE core.biddings SET nudged_at = now(), answer_by = greatest(answer_by, now() + interval '1 day') WHERE listing_id = r.listing_id;
        INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
        VALUES (r.owner_id, v_int.id, 'notify_owner', jsonb_build_object('bidding', 'nudge', 'listing_id', r.listing_id));
        CONTINUE;
      END IF;
      UPDATE core.biddings SET status = 'dropped', silent = NOT v_hid, decided_at = now() WHERE listing_id = r.listing_id;
      PERFORM core.bid_fees_back(r.listing_id, 'ilan sahibi cevap vermedi');
      IF v_int.id IS NOT NULL THEN
        UPDATE core.intents SET state = v_out.attributes ->> 'state', phase = 'done',
               result = jsonb_build_object('outcome', v_out.name, 'label', v_out.attributes ->> 'label', 'matched', false, 'on_platform', false,
                                           'declared_by', 'system', 'listing_id', r.listing_id, 'ended_at', b.ends_at, 'at', now())
         WHERE id = v_int.id;
        INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
        VALUES (r.owner_id, v_int.id, 'system', 'app', 'internal', 'intent_closed',
                jsonb_build_object('outcome', v_out.name, 'state', v_out.attributes ->> 'state', 'matched', false, 'on_platform', false,
                                   'declared_by', 'system', 'kind', v_int.kind));
      END IF;
      INSERT INTO core.jobs (owner_id, job_type, payload)
      SELECT o, 'notify_owner', jsonb_build_object('bidding', 'silent', 'listing_id', r.listing_id)
        FROM (SELECT r.owner_id AS o UNION SELECT bidder_id FROM core.bids WHERE listing_id = r.listing_id) t;
      v_n := v_n + 1;
    EXCEPTION WHEN OTHERS THEN
      RAISE WARNING 'cevapsiz ilan kapanamadi (%): %', r.listing_id, SQLERRM;
    END;
  END LOOP;
  RETURN v_n;
END $$;

-- 140'taki işlev; farkı sonundaki cevapsız kalanlar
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
  RETURN v_n + core.biddings_silence();
END $$;

-- 140'taki işlev; farkı kazananın yüzü, görüşme süresi, dönen ücret ve ilan sahibinin sicili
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
    'winner', CASE WHEN v_me = v_owner AND b.status IN ('won', 'sold') THEN nullif(v_win.contact, '{}') || jsonb_strip_nulls(jsonb_build_object('note', v_win.note)) END,
    'winner_face', CASE WHEN v_mine IS NOT NULL AND v_win.bidder_id <> v_me AND v_win.terms >= 'b3' THEN core.bid_face(v_win) END,
    'answer_days', (core.bid_rule(p_listing) #>> '{answer,days}')::int,
    'answer_by', CASE WHEN v_party AND b.status = 'won' AND b.talked_at IS NULL THEN b.answer_by END,
    'nudged', CASE WHEN v_party AND b.status = 'won' AND b.talked_at IS NULL AND b.nudged_at IS NOT NULL THEN true END,
    'silent', CASE WHEN b.silent AND (v_me = v_owner OR v_mine IS NOT NULL) THEN true END,
    'fee_back', CASE WHEN v_mine IS NOT NULL THEN (SELECT CASE WHEN f.amount_kurus > 0 THEN f.back_at IS NOT NULL END FROM core.bid_fees f
                                                    WHERE f.listing_id = p_listing AND f.bidder_id = v_me AND f.back_at IS NOT NULL) END,
    'deposit', CASE WHEN b.deposit_op IS NOT NULL AND (b.status IN ('open', 'won') OR v_me = v_owner OR v_mine IS NOT NULL)
                    THEN jsonb_build_object('kurus', b.deposit_kurus, 'end', b.deposit_end, 'share', CASE WHEN v_mine IS NOT NULL THEN b.deposit_share END) END,
    'deposit_offer', CASE WHEN v_me = v_owner AND b.status = 'open' AND b.deposit_op IS NULL THEN core.bid_deposit_price(p_listing) END,
    'can_deny', CASE WHEN v_win.bidder_id = v_me AND core.bid_deniable(b, v_int) THEN true END,
    'denied', CASE WHEN v_party AND b.denied_at IS NOT NULL THEN true END,
    -- sicil aynı roldeki işlerden (talep açan ya da satan)
    'owner_denied', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id
                             WHERE s.denied_at IS NOT NULL AND s.best = b.best AND s.status <> 'sold' AND s.listing_id <> p_listing AND o.owner_id = v_owner), 0),
    'owner_silent', nullif((SELECT count(*) FROM core.biddings s JOIN core.nodes o ON o.id = s.listing_id WHERE s.silent AND s.best = b.best AND o.owner_id = v_owner), 0),
    'steps', CASE WHEN v_int IS NOT NULL THEN core.match_state(v_int) END));
END $$;

-- 143'teki işlev; farkı teklifin şartı
CREATE OR REPLACE FUNCTION core.bid_list(p_listing uuid, p_limit integer DEFAULT 50) RETURNS SETOF jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH a AS (
    SELECT b.listing_id, b.best, b.winner_bid, n.owner_id = core.current_owner() AS own, b.status <> 'open' AS done,
           EXISTS (SELECT 1 FROM core.bids i WHERE i.listing_id = b.listing_id AND i.bidder_id = core.current_owner()) AS mine
      FROM core.biddings b JOIN core.nodes n ON n.id = b.listing_id
     WHERE b.listing_id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND NOT n.attributes ? 'moderation'
  ), who AS (
    SELECT x.bidder_id, row_number() OVER (ORDER BY min(x.created_at), min(x.id::text)) AS no, max(x.terms) >= 'b2' AS told FROM core.bids x WHERE x.listing_id = p_listing GROUP BY 1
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
           'done', CASE WHEN a.own AND w.told THEN
              (SELECT count(*) FROM core.results r WHERE r.state = 'confirmed' AND x.bidder_id IN (r.provider_id, r.customer_id))
            + (SELECT count(*) FROM core.biddings d JOIN core.bids y ON y.id = d.winner_bid WHERE d.status = 'sold' AND y.bidder_id = x.bidder_id) END))
    FROM top x JOIN a ON true JOIN who w USING (bidder_id)
   ORDER BY CASE a.best WHEN 'low' THEN -x.amount_try ELSE x.amount_try END DESC
$$;

-- 140'taki işlev; farkı kaybedenin şartı da silinir
CREATE OR REPLACE FUNCTION core.bids_forget() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_n integer;
BEGIN
  UPDATE core.bids x SET contact = '{}', note = CASE WHEN x.id = b.winner_bid THEN x.note END FROM core.biddings b
   WHERE b.listing_id = x.listing_id AND b.status NOT IN ('open', 'won') AND b.decided_at < now() - interval '30 days' AND x.contact <> '{}';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- 090'daki işlev; farkı teklif ücretinde de ilk X ücretsiz olabilir
CREATE OR REPLACE FUNCTION core.admin_price_propose(p_key text, p_rule jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.admin_need('finance');
  v_need text := CASE p_rule ->> 'kind' WHEN 'percent' THEN 'value' WHEN 'by_key' THEN p_rule ->> 'field' END;
BEGIN
  IF NOT coalesce(core.credit_rule_valid(p_rule), false)
     OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gecersiz fiyat onerisi' USING ERRCODE = '22023';
  END IF;
  IF v_need IS NOT NULL AND EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = p_key
       AND jsonb_typeof(attributes -> 'basis') = 'array' AND NOT attributes -> 'basis' ? v_need) THEN
    RAISE EXCEPTION 'kalem bu temele gore fiyatlanamaz: %', v_need USING ERRCODE = '22023';
  END IF;
  IF p_rule ? 'free_first' AND NOT EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.status = 'active'
                                                     AND jsonb_path_exists(a.attributes, '$.steps[*].bid ? (@.fee == $k)', jsonb_build_object('k', p_key)))
     AND NOT EXISTS (SELECT 1 FROM core.nodes a WHERE a.owner_id IS NULL AND a.kind = 'action'
       AND a.status = 'active' AND a.attributes -> 'steps' @> jsonb_build_array(jsonb_build_object('price', p_key))) THEN
    RAISE EXCEPTION 'bu kalemde ucretsiz hak yok: %', p_key USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rule', p_rule, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status IN ('proposed', 'active');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiyat kalemi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'price.propose', 'price', NULL, btrim(p_reason),
                               jsonb_build_object('key', p_key, 'rule', p_rule));
END $$;

-- Sonuç türü: kişi seçemez, yalnız sistem yazar (by). İptal türünde olduğundan her işlemde geçerlidir.
SELECT core.outcome_check('no_answer', '{"label":"İlan sahibi cevap vermedi","state":"cancelled","matched":false,"on_platform":false,"by":"system","order":95}');
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'outcome', 'no_answer', 'public', 'active', 'seed',
        '{"label":"İlan sahibi cevap vermedi","state":"cancelled","matched":false,"on_platform":false,"by":"system","order":95}')
ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE SET attributes = EXCLUDED.attributes WHERE core.nodes.status <> 'archived';

REVOKE ALL ON FUNCTION core.bid_fee(uuid), core.bid_fees_back(uuid, text), core.bid_face(core.bids), core.bidding_over(), core.bidding_talked(uuid, boolean),
  core.bid_deposit_price(uuid), core.bid_rule(uuid), core.bid_deposit_set(uuid, boolean, integer), core.bid_deposit_end(uuid, boolean), core.bid_deniable(core.biddings, uuid),
  core.biddings_silence(integer), core.bid_place(uuid, bigint, jsonb, bytea, text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.bid_fee(uuid), core.bidding_talked(uuid, boolean), core.bid_deposit_set(uuid, boolean, integer), core.bid_place(uuid, bigint, jsonb, bytea, text, text, integer) TO n3_app;

RESET ROLE;
COMMIT;
