-- =============================================================================
-- 036 — İş sohbeti (oda): talep eden ile karşı taraf arasında işe bağlı mesajlaşma.
--
-- Her işte, teklif istenen her karşı taraf için bir oda vardır: oda = (iş, karşı tarafın düğümü).
-- Oda ayrıca açılmaz; karşı tarafa bir bağlantı (teklif 'submit_quote', adım 'match_step' ya da bu
-- dosyadaki 'room') gönderildiği anda vardır. Karşı taraflar birbirini görmez.
--
-- Odada akanlar (hepsi işin olaylarından türetilir, ayrı mesaj tablosu yok):
--   - 'room_msg'      : yazı mesajı {room, side, text, flags}. Bayraklar (numara, IBAN, bağlantı, kapora)
--                       uygulamadaki kural katmanından gelir; yalnız uyarı içindir, mesajı engellemez.
--   - 'quote_submitted': bu karşı tarafın teklifi (kart olarak; tutar çekirdekteki teklif kaydından).
--   - 'match_selected' / 'step_confirmed' / 'match_declined' / 'match_released': adımlar (035), bu odanın
--                       eşleşmesiyse. Sıradaki adımın onay düğmesi o anki durumdan kurulur.
--   - 'room_contact'  : "Numaramı paylaş". Numara karşı tarafa yalnız iki taraf da paylaşınca görünür.
--   - 'room_blocked'  : engelleme (taraflardan biri ya da şikâyet üzerine yönetici). Oda kapanır.
--   - 'intent_closed' : iş Sonuç'la kapandı; oda salt okunur olur.
-- İş kapanınca oda 7 gün daha okunur, sonra karşı tarafın bağlantısı açılmaz. Silme 034 ile aynıdır:
-- core.erase_chat işin bütün olaylarını ve bağlantılarını siler, oda da gider.
--
-- Karşı taraf hesapsız olabilir: odaya bağlantısıyla girer (token'ın yalnız SHA-256 özeti saklanır,
-- sayfayı açmak hiçbir şey tüketmez). Talep eden "Haber ver" ile yeni bir oda bağlantısı üretip kendi
-- WhatsApp'ından iletir; eski oda bağlantısı geçersiz olur, teklif ve adım bağlantıları kalır.
--
-- Şikâyet: 017'deki kuyruğa 'message' türüyle düşer; yönetici yalnız şikâyet edilen mesajların
-- kopyasını görür (evidence). "Kaldır" kararı odayı kapatır.
--
-- Çalıştırma (depo klasöründen, 035'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/036_rooms.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS events_room_idx ON core.events (intent_id, (payload ->> 'room'), created_at)
  WHERE kind IN ('room_msg', 'room_contact', 'room_blocked', 'room_nudged');
CREATE INDEX IF NOT EXISTS auth_tokens_room_idx ON core.auth_tokens (intent_id, (meta ->> 'provider_node_id'))
  WHERE token_type = 'magic_link';

-- Şikâyet kuyruğu: mesaj şikâyeti ve kanıt (şikâyet edilen mesajların kopyası).
ALTER TABLE core.reports DROP CONSTRAINT IF EXISTS reports_target_kind_check;
ALTER TABLE core.reports ADD CONSTRAINT reports_target_kind_check
  CHECK (target_kind IN ('listing', 'review', 'message'));
ALTER TABLE core.reports ADD COLUMN IF NOT EXISTS evidence jsonb
  CHECK (evidence IS NULL OR (jsonb_typeof(evidence) = 'object' AND pg_column_size(evidence) < 16384));

-- ---------------------------------------------------------------------------
-- İç yardımcılar (uygulamaya açılmaz)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.room_exists(p_owner uuid, p_intent uuid, p_room uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM core.auth_tokens
                  WHERE owner_id = p_owner AND intent_id = p_intent AND token_type = 'magic_link'
                    AND scopes && ARRAY['submit_quote', 'match_step', 'room']
                    AND meta ->> 'provider_node_id' = p_room::text)
$$;

-- Karşı tarafın bağlantısı: odaya girer mi? Süre: bağlantının kendi süresi, iş açık kaldıkça, kapanınca 7 gün.
CREATE OR REPLACE FUNCTION core.room_token(p_token text) RETURNS core.auth_tokens
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens;
BEGIN
  SELECT tk.* INTO t
    FROM core.auth_tokens tk JOIN core.intents i ON i.id = tk.intent_id
   WHERE tk.token_hash = sha256(convert_to(p_token, 'UTF8')) AND tk.token_type = 'magic_link'
     AND tk.revoked_at IS NULL AND tk.scopes && ARRAY['submit_quote', 'match_step', 'room']
     AND tk.meta ? 'provider_node_id'
     AND NOT coalesce((i.constraints ->> 'erased')::boolean, false)
     AND (tk.expires_at > now()
          OR (i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') AND i.ttl_expires_at > now())
          OR i.closed_at > now() - interval '7 days');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
  END IF;
  RETURN t;
END $$;

-- Odanın eşleşmeleri: bu karşı tarafın teklifinden doğan eşleşme kimlikleri (035).
CREATE OR REPLACE FUNCTION core.room_match_ids(p_owner uuid, p_intent uuid, p_room uuid) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(array_agg(m.payload ->> 'match_id'), '{}')
    FROM core.events m
   WHERE m.owner_id = p_owner AND m.intent_id = p_intent AND m.kind = 'match_selected'
     AND m.payload ->> 'quote_event_id' IN (
       SELECT q.id::text FROM core.events q
        WHERE q.owner_id = p_owner AND q.intent_id = p_intent AND q.kind = 'quote_submitted'
          AND q.external_ref_id IN (SELECT t.id::text FROM core.auth_tokens t
                                     WHERE t.owner_id = p_owner AND t.intent_id = p_intent
                                       AND t.meta ->> 'provider_node_id' = p_room::text))
$$;

-- Oda: akış + durum. p_side: kimin gözünden ('requester' | 'provider'). Karşı tarafın numarası yalnız iki
-- taraf da paylaştıysa görünür; kişinin kendi paylaştığı numara kendisine görünür.
CREATE OR REPLACE FUNCTION core.room_feed(p_owner uuid, p_intent uuid, p_room uuid, p_side text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int     core.intents;
  v_mids    text[] := core.room_match_ids(p_owner, p_intent, p_room);
  v_labels  jsonb;
  v_items   jsonb;
  v_blocked text;
  v_req     text;
  v_prv     text;
  v_mine    boolean;
  v_closed  boolean;
  v_match   jsonb;
  v_prov    core.nodes;
  v_seen_p  timestamptz;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = p_owner;
  SELECT * INTO v_prov FROM core.nodes WHERE id = p_room AND owner_id = p_owner;
  -- Adım adları işlem sözlüğünden (eşleşme bırakılınca işte kalmaz).
  SELECT coalesce(jsonb_object_agg(s ->> 'id', s ->> 'label'), '{}') INTO v_labels
    FROM core.nodes a, jsonb_array_elements(coalesce(a.attributes -> 'after', '[]')) s
   WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = coalesce(v_int.constraints ->> 'route', v_int.kind);

  SELECT e.payload ->> 'side' INTO v_blocked FROM core.events e
   WHERE e.owner_id = p_owner AND e.intent_id = p_intent AND e.kind = 'room_blocked' AND e.payload ->> 'room' = p_room::text
   ORDER BY e.created_at LIMIT 1;
  SELECT (array_agg(e.payload ->> 'phone' ORDER BY e.created_at DESC) FILTER (WHERE e.payload ->> 'side' = 'requester'))[1],
         (array_agg(e.payload ->> 'phone' ORDER BY e.created_at DESC) FILTER (WHERE e.payload ->> 'side' = 'provider'))[1]
    INTO v_req, v_prv
    FROM core.events e
   WHERE e.owner_id = p_owner AND e.intent_id = p_intent AND e.kind = 'room_contact' AND e.payload ->> 'room' = p_room::text;
  SELECT max(t.last_seen_at) INTO v_seen_p FROM core.auth_tokens t
   WHERE t.owner_id = p_owner AND t.intent_id = p_intent AND t.meta ->> 'provider_node_id' = p_room::text;

  SELECT coalesce(jsonb_agg(x.item ORDER BY x.at, x.id), '[]') INTO v_items FROM (
    SELECT e.id, e.created_at AS at, jsonb_strip_nulls(jsonb_build_object(
             'id', e.id, 'at', e.created_at,
             'type', CASE e.kind WHEN 'room_msg' THEN 'msg' WHEN 'quote_submitted' THEN 'quote'
                                 WHEN 'room_contact' THEN 'contact' ELSE 'event' END,
             'kind', e.kind,
             'side', CASE WHEN e.kind IN ('room_msg', 'room_contact', 'room_blocked', 'room_nudged')
                          THEN e.payload ->> 'side'
                          WHEN e.kind IN ('quote_submitted', 'match_declined') THEN 'provider'
                          WHEN e.kind IN ('match_selected', 'match_released') THEN 'requester'
                          WHEN e.kind = 'step_confirmed' THEN e.payload ->> 'side' END,
             'text', CASE WHEN e.kind = 'room_msg' THEN e.payload ->> 'text' END,
             'flags', CASE WHEN e.kind = 'room_msg' AND p_side <> e.payload ->> 'side' THEN e.payload -> 'flags' END,
             'answers', CASE WHEN e.kind = 'quote_submitted' THEN (
                          SELECT jsonb_object_agg(k, v -> 'value') FROM jsonb_each(e.payload -> 'answers') AS a(k, v)) END,
             'verified', CASE WHEN e.kind = 'quote_submitted' THEN e.verified END,
             'step', CASE WHEN e.kind = 'step_confirmed' THEN e.payload ->> 'step' END,
             'label', CASE WHEN e.kind = 'step_confirmed' THEN v_labels ->> (e.payload ->> 'step') END,
             'outcome', CASE WHEN e.kind = 'intent_closed' THEN e.payload ->> 'outcome' END,
             'matched', CASE WHEN e.kind = 'intent_closed' THEN
                          (e.payload ->> 'matched')::boolean
                          AND e.payload ->> 'quote_event_id' IN (
                            SELECT q.id::text FROM core.events q
                             WHERE q.owner_id = p_owner AND q.intent_id = p_intent AND q.kind = 'quote_submitted'
                               AND q.external_ref_id IN (SELECT t.id::text FROM core.auth_tokens t
                                                          WHERE t.owner_id = p_owner AND t.intent_id = p_intent
                                                            AND t.meta ->> 'provider_node_id' = p_room::text)) END,
             'seen', CASE WHEN e.kind = 'room_msg' AND e.payload ->> 'side' = 'requester' AND p_side = 'requester'
                          THEN v_seen_p IS NOT NULL AND v_seen_p >= e.created_at END
           )) AS item
      FROM core.events e
     WHERE e.owner_id = p_owner AND e.intent_id = p_intent
       AND ((e.kind IN ('room_msg', 'room_blocked') AND e.payload ->> 'room' = p_room::text)
            OR (e.kind = 'room_contact' AND e.payload ->> 'room' = p_room::text AND e.payload ->> 'side' = p_side)
            OR (e.kind = 'quote_submitted' AND e.external_ref_id IN (
                  SELECT t.id::text FROM core.auth_tokens t
                   WHERE t.owner_id = p_owner AND t.intent_id = p_intent AND t.meta ->> 'provider_node_id' = p_room::text))
            OR (e.kind IN ('match_selected', 'step_confirmed', 'match_declined', 'match_released')
                AND e.payload ->> 'match_id' = ANY (v_mids))
            OR e.kind = 'intent_closed')
     ORDER BY e.created_at DESC, e.id DESC
     LIMIT 300) x;
  -- Bağlantıyla kapanmış iş: sadece bu tarafın kendi sırasını gösteririz (kimin onayladığını değil)
  v_closed := v_int.state IN ('closed', 'failed', 'expired', 'cancelled');
  IF NOT v_closed AND v_int.phase = 'fulfil' AND v_int.constraints #>> '{match,quote,provider_node_id}' = p_room::text THEN
    v_match := core.match_state(p_intent) || jsonb_build_object('quote', v_int.constraints #> '{match,quote}');
  END IF;
  v_mine := v_req IS NOT NULL AND v_prv IS NOT NULL;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'room', p_room,
    'intent_id', p_intent,
    'title', v_int.goal_summary,
    'counterpart', CASE WHEN p_side = 'requester' THEN coalesce(v_prov.name, 'Karşı taraf') END,
    'items', v_items,
    'open', NOT v_closed AND v_blocked IS NULL,
    'closed', v_closed,
    'blocked', v_blocked,
    'phase', v_int.phase,
    'match', v_match,
    'contact', jsonb_strip_nulls(jsonb_build_object(
       'mine', CASE p_side WHEN 'requester' THEN v_req ELSE v_prv END,
       'theirs', CASE WHEN v_mine THEN CASE p_side WHEN 'requester' THEN v_prv ELSE v_req END END,
       'waiting', CASE WHEN (CASE p_side WHEN 'requester' THEN v_req ELSE v_prv END) IS NOT NULL AND NOT v_mine
                       THEN true END)),
    'opened', CASE WHEN p_side = 'requester' THEN v_seen_p IS NOT NULL END));
END $$;

-- Mesaj yazımı: tek kural (iki taraf için). Sıra kuralı: karşı taraf cevap vermeden en çok 5 mesaj.
CREATE OR REPLACE FUNCTION core.room_write(p_owner uuid, p_intent uuid, p_room uuid, p_side text,
                                           p_text text, p_flags jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int  core.intents;
  v_run  integer;
  v_id   uuid;
BEGIN
  IF p_side NOT IN ('requester', 'provider') THEN
    RAISE EXCEPTION 'oda: gecersiz taraf' USING ERRCODE = '22023';
  END IF;
  p_text := btrim(coalesce(p_text, ''));
  IF length(p_text) NOT BETWEEN 1 AND 1000 THEN
    RAISE EXCEPTION 'oda: mesaj bos ya da uzun' USING ERRCODE = '22023';
  END IF;
  IF p_flags IS NOT NULL AND (jsonb_typeof(p_flags) <> 'array' OR jsonb_array_length(p_flags) > 6) THEN
    RAISE EXCEPTION 'oda: gecersiz isaret' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = p_owner FOR UPDATE;
  IF NOT FOUND OR NOT core.room_exists(p_owner, p_intent, p_room) THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'oda: is kapandi' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = p_owner AND intent_id = p_intent AND kind = 'room_blocked'
                AND payload ->> 'room' = p_room::text) THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  -- Son 5 mesajın hepsi bu taraftansa karşı tarafın cevabı beklenir.
  SELECT count(*) FILTER (WHERE r.s = p_side) INTO v_run FROM (
    SELECT payload ->> 'side' AS s FROM core.events
     WHERE owner_id = p_owner AND intent_id = p_intent AND kind = 'room_msg' AND payload ->> 'room' = p_room::text
     ORDER BY created_at DESC, id DESC LIMIT 5) r;
  IF v_run >= 5 THEN
    RAISE EXCEPTION 'oda: cevap bekleniyor' USING ERRCODE = '54000';
  END IF;
  IF (SELECT count(*) FROM core.events WHERE owner_id = p_owner AND intent_id = p_intent AND kind = 'room_msg'
         AND payload ->> 'room' = p_room::text) >= 300 THEN
    RAISE EXCEPTION 'oda: mesaj siniri' USING ERRCODE = '54000';
  END IF;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_owner, p_intent, CASE p_side WHEN 'provider' THEN 'provider' ELSE 'user' END,
          CASE p_side WHEN 'provider' THEN p_room ELSE p_owner END,
          CASE p_side WHEN 'provider' THEN 'magic_link' ELSE 'app' END,
          CASE p_side WHEN 'provider' THEN 'inbound' ELSE 'outbound' END, 'room_msg',
          jsonb_strip_nulls(jsonb_build_object('room', p_room, 'side', p_side, 'text', p_text,
                                               'flags', CASE WHEN jsonb_array_length(coalesce(p_flags, '[]')) > 0
                                                             THEN p_flags END)))
  RETURNING id INTO v_id;
  IF p_side = 'provider' THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (p_owner, p_intent, 'notify_owner', jsonb_build_object('room', p_room, 'event_id', v_id));
  END IF;
  RETURN v_id;
END $$;

-- Numara paylaşımı: bu tarafın numarası kaydedilir; karşı taraf ancak o da paylaşınca görür.
CREATE OR REPLACE FUNCTION core.room_contact_put(p_owner uuid, p_intent uuid, p_room uuid, p_side text, p_phone text)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int core.intents;
BEGIN
  IF p_phone !~ '^\+905\d{9}$' THEN
    RAISE EXCEPTION 'oda: gecersiz numara' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = p_owner FOR UPDATE;
  IF NOT FOUND OR NOT core.room_exists(p_owner, p_intent, p_room) THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'oda: is kapandi' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = p_owner AND intent_id = p_intent AND kind = 'room_blocked'
                AND payload ->> 'room' = p_room::text) THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_owner, p_intent, CASE p_side WHEN 'provider' THEN 'provider' ELSE 'user' END,
          CASE p_side WHEN 'provider' THEN p_room ELSE p_owner END,
          CASE p_side WHEN 'provider' THEN 'magic_link' ELSE 'app' END,
          CASE p_side WHEN 'provider' THEN 'inbound' ELSE 'outbound' END, 'room_contact',
          jsonb_build_object('room', p_room, 'side', p_side, 'phone', p_phone));
END $$;

-- Eşleşmeyi engelleme ya da yönetici kararıyla bırakma (035'in bırakma kuralının "zorla" hali).
CREATE OR REPLACE FUNCTION core.room_release_match(p_owner uuid, p_intent uuid, p_room uuid, p_side text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int core.intents;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = p_owner FOR UPDATE;
  IF v_int.phase IS DISTINCT FROM 'fulfil' OR v_int.state IN ('closed', 'failed', 'expired', 'cancelled')
     OR v_int.constraints #>> '{match,quote,provider_node_id}' IS DISTINCT FROM p_room::text THEN
    RETURN;
  END IF;
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = p_owner AND intent_id = p_intent AND 'match_step' = ANY (scopes) AND revoked_at IS NULL;
  UPDATE core.intents
     SET phase = 'awaiting_quotes', state = 'awaiting_external', constraints = constraints - 'match'
   WHERE id = p_intent;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (p_owner, p_intent, CASE p_side WHEN 'provider' THEN 'provider' WHEN 'admin' THEN 'system' ELSE 'user' END,
          'app', 'internal', CASE p_side WHEN 'provider' THEN 'match_declined' ELSE 'match_released' END,
          jsonb_build_object('match_id', v_int.constraints #>> '{match,id}', 'reason', 'blocked'));
END $$;

CREATE OR REPLACE FUNCTION core.room_block_put(p_owner uuid, p_intent uuid, p_room uuid, p_side text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NOT core.room_exists(p_owner, p_intent, p_room) THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = p_owner AND intent_id = p_intent AND kind = 'room_blocked'
                AND payload ->> 'room' = p_room::text) THEN
    RETURN;
  END IF;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_owner, p_intent, CASE p_side WHEN 'provider' THEN 'provider' WHEN 'admin' THEN 'system' ELSE 'user' END,
          CASE p_side WHEN 'provider' THEN p_room WHEN 'requester' THEN p_owner END,
          CASE p_side WHEN 'provider' THEN 'magic_link' WHEN 'admin' THEN 'platform' ELSE 'app' END,
          'internal', 'room_blocked', jsonb_build_object('room', p_room, 'side', p_side));
  -- Açık teklif bağlantısı kapanır (engellenen taraf artık teklif veremez); süren eşleşme bırakılır.
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = p_owner AND intent_id = p_intent AND meta ->> 'provider_node_id' = p_room::text
     AND 'submit_quote' = ANY (scopes) AND used_at IS NULL AND revoked_at IS NULL;
  PERFORM core.room_release_match(p_owner, p_intent, p_room, p_side);
  -- Talep eden engellediyse kişi kaydına da yazılır: sonraki işlerde bu kişiye bağlantı önerilmez.
  IF p_side = 'requester' THEN
    UPDATE core.nodes SET attributes = attributes || jsonb_build_object('blocked_at', now())
     WHERE id = p_room AND owner_id = p_owner;
  END IF;
END $$;

-- Şikâyet: karşı tarafın mesajlarının kopyası kanıt olarak kuyruğa (seçilenler ya da son 10).
CREATE OR REPLACE FUNCTION core.room_report_put(p_owner uuid, p_intent uuid, p_room uuid, p_side text,
                                                p_msgs uuid[], p_reason text, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_reporter uuid := CASE p_side WHEN 'provider' THEN p_room ELSE p_owner END;
  v_ev       jsonb;
  v_id       uuid;
BEGIN
  IF p_reason NOT IN ('inappropriate', 'fraud', 'misleading', 'fake', 'other') THEN
    RAISE EXCEPTION 'oda: gecersiz sebep' USING ERRCODE = '22023';
  END IF;
  IF NOT core.room_exists(p_owner, p_intent, p_room) THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF (SELECT count(*) FROM core.reports WHERE reporter_id = v_reporter AND created_at > now() - interval '1 day') >= 10 THEN
    RAISE EXCEPTION 'gunluk sikayet siniri' USING ERRCODE = '54000';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('at', x.created_at, 'text', x.payload ->> 'text') ORDER BY x.created_at), '[]')
    INTO v_ev
    FROM (SELECT e.created_at, e.payload FROM core.events e
           WHERE e.owner_id = p_owner AND e.intent_id = p_intent AND e.kind = 'room_msg'
             AND e.payload ->> 'room' = p_room::text AND e.payload ->> 'side' <> p_side
             AND (p_msgs IS NULL OR cardinality(p_msgs) = 0 OR e.id = ANY (p_msgs))
           ORDER BY e.created_at DESC LIMIT 10) x;
  IF jsonb_array_length(v_ev) = 0 THEN
    RAISE EXCEPTION 'oda: sikayet edilecek mesaj yok' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.reports (reporter_id, target_kind, target_id, target_owner, reason, note, evidence)
  VALUES (v_reporter, 'message', p_room, CASE p_side WHEN 'provider' THEN p_owner END, p_reason, p_note,
          jsonb_build_object('intent', p_intent, 'room', p_room, 'owner', p_owner, 'by', p_side, 'messages', v_ev))
  ON CONFLICT (reporter_id, target_id) WHERE status = 'open'
  DO UPDATE SET evidence = EXCLUDED.evidence, note = coalesce(EXCLUDED.note, core.reports.note)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Yönetici "kaldır" kararı mesaj şikâyetinde odayı kapatır.
CREATE OR REPLACE FUNCTION core.room_report_decided() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.target_kind = 'message' AND NEW.status = 'actioned' AND OLD.status = 'open' AND NEW.evidence IS NOT NULL THEN
    PERFORM core.room_block_put((NEW.evidence ->> 'owner')::uuid, (NEW.evidence ->> 'intent')::uuid,
                                (NEW.evidence ->> 'room')::uuid, 'admin');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS reports_room_decided ON core.reports;
CREATE TRIGGER reports_room_decided AFTER UPDATE OF status ON core.reports
  FOR EACH ROW EXECUTE FUNCTION core.room_report_decided();

-- Yönetici kuyruğu (017): mesaj şikâyeti başlık ve kanıtla görünür. Gövde 017 ile aynı, 'message' eklendi.
DROP FUNCTION IF EXISTS core.admin_reports(integer);
CREATE OR REPLACE FUNCTION core.admin_reports(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, target_kind text, target_id uuid, target_owner uuid, reason text, note text,
               created_at timestamptz, same_target bigint, title text, summary text, hidden boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT r.id, r.target_kind, r.target_id, r.target_owner, r.reason, r.note, r.created_at,
         count(*) OVER (PARTITION BY r.target_id),
         CASE r.target_kind WHEN 'listing' THEN n.name
                            WHEN 'message' THEN 'Mesaj şikâyeti · ' ||
                                 CASE r.evidence ->> 'by' WHEN 'provider' THEN 'karşı taraftan' ELSE 'talep edenden' END
                            ELSE 'Yorum · ' || v.rating || '/5' END,
         CASE r.target_kind WHEN 'listing' THEN left(coalesce(n.attributes ->> 'intro', n.attributes ->> 'topic', ''), 200)
                            WHEN 'message' THEN left((SELECT string_agg(m ->> 'text', ' · ')
                                                        FROM jsonb_array_elements(r.evidence -> 'messages') m), 600)
                            ELSE left(coalesce(v.note, ''), 200) END,
         CASE r.target_kind WHEN 'listing' THEN n.attributes ? 'moderation'
                            WHEN 'message' THEN EXISTS (
                              SELECT 1 FROM core.events e WHERE e.owner_id = (r.evidence ->> 'owner')::uuid
                                 AND e.intent_id = (r.evidence ->> 'intent')::uuid AND e.kind = 'room_blocked'
                                 AND e.payload ->> 'room' = r.evidence ->> 'room')
                            ELSE v.status = 'removed' END
    FROM core.reports r
    LEFT JOIN core.nodes n ON r.target_kind = 'listing' AND n.id = r.target_id
    LEFT JOIN core.reviews v ON r.target_kind = 'review' AND v.id = r.target_id
   WHERE r.status = 'open'
   ORDER BY r.reason = 'appeal' DESC, count(*) OVER (PARTITION BY r.target_id) DESC, r.created_at
   LIMIT greatest(1, least(p_limit, 200));
END $$;

-- ---------------------------------------------------------------------------
-- Talep eden (oturumlu): kendi işinin odaları
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.room_mine(p_intent uuid, p_room uuid) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me)
     OR (p_room IS NOT NULL AND NOT core.room_exists(v_me, p_intent, p_room)) THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  RETURN v_me;
END $$;

-- Odalar: karşı taraf, son mesaj, okunmamış sayısı, teklif ve bağlantının açılıp açılmadığı.
CREATE OR REPLACE FUNCTION core.room_list(p_intent uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.room_mine(p_intent, NULL);
  v_int core.intents;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent;
  RETURN (
    SELECT coalesce(jsonb_agg(r ORDER BY r ->> 'last_at' DESC NULLS LAST, r ->> 'name'), '[]') FROM (
      SELECT jsonb_strip_nulls(jsonb_build_object(
               'room', p.room, 'name', coalesce(n.name, 'Bir kişi'),
               'opened', p.opened IS NOT NULL,
               'quoted', EXISTS (SELECT 1 FROM core.events q
                                  WHERE q.owner_id = v_me AND q.intent_id = p_intent AND q.kind = 'quote_submitted'
                                    AND q.external_ref_id = ANY (p.tids)),
               'matched', v_int.constraints #>> '{match,quote,provider_node_id}' = p.room::text,
               'blocked', EXISTS (SELECT 1 FROM core.events b
                                   WHERE b.owner_id = v_me AND b.intent_id = p_intent AND b.kind = 'room_blocked'
                                     AND b.payload ->> 'room' = p.room::text),
               'last', (SELECT jsonb_build_object('side', m.payload ->> 'side', 'text', left(m.payload ->> 'text', 80))
                          FROM core.events m
                         WHERE m.owner_id = v_me AND m.intent_id = p_intent AND m.kind = 'room_msg'
                           AND m.payload ->> 'room' = p.room::text
                         ORDER BY m.created_at DESC LIMIT 1),
               'last_at', (SELECT max(m.created_at) FROM core.events m
                            WHERE m.owner_id = v_me AND m.intent_id = p_intent AND m.kind = 'room_msg'
                              AND m.payload ->> 'room' = p.room::text),
               'unread', (SELECT count(*) FROM core.events m
                           WHERE m.owner_id = v_me AND m.intent_id = p_intent AND m.kind = 'room_msg'
                             AND m.payload ->> 'room' = p.room::text AND m.payload ->> 'side' = 'provider'
                             AND m.created_at > coalesce((v_int.constraints #>> ARRAY['rooms', p.room::text, 'seen'])::timestamptz,
                                                         '-infinity'))
             )) AS r
        FROM (SELECT (t.meta ->> 'provider_node_id')::uuid AS room, max(t.last_seen_at) AS opened,
                     array_agg(t.id::text) AS tids
                FROM core.auth_tokens t
               WHERE t.owner_id = v_me AND t.intent_id = p_intent AND t.token_type = 'magic_link'
                 AND t.scopes && ARRAY['submit_quote', 'match_step', 'room'] AND t.meta ? 'provider_node_id'
               GROUP BY 1) p
        LEFT JOIN core.nodes n ON n.id = p.room AND n.owner_id = v_me) s);
END $$;

-- Odayı aç: akış + "gördüm" işareti (okunmamış sayısı sıfırlanır).
CREATE OR REPLACE FUNCTION core.room_view(p_intent uuid, p_room uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  UPDATE core.intents
     SET constraints = jsonb_set(constraints || jsonb_build_object('rooms', coalesce(constraints -> 'rooms', '{}')),
                                 ARRAY['rooms', p_room::text], jsonb_build_object('seen', now()))
   WHERE id = p_intent AND owner_id = v_me AND NOT coalesce((constraints ->> 'erased')::boolean, false);
  RETURN core.room_feed(v_me, p_intent, p_room, 'requester');
END $$;

-- Akış (okuma; "gördüm" işareti yazılmaz): vekil özeti için.
CREATE OR REPLACE FUNCTION core.room_feed_owner(p_intent uuid, p_room uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  RETURN core.room_feed(v_me, p_intent, p_room, 'requester');
END $$;

CREATE OR REPLACE FUNCTION core.room_post(p_intent uuid, p_room uuid, p_text text, p_flags jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  RETURN core.room_write(v_me, p_intent, p_room, 'requester', p_text, p_flags);
END $$;

CREATE OR REPLACE FUNCTION core.room_contact(p_intent uuid, p_room uuid, p_phone text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  PERFORM core.room_contact_put(v_me, p_intent, p_room, 'requester', p_phone);
END $$;

CREATE OR REPLACE FUNCTION core.room_block(p_intent uuid, p_room uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  PERFORM core.room_block_put(v_me, p_intent, p_room, 'requester');
END $$;

CREATE OR REPLACE FUNCTION core.room_report(p_intent uuid, p_room uuid, p_msgs uuid[], p_reason text, p_note text)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.room_mine(p_intent, p_room);
BEGIN
  RETURN core.room_report_put(v_me, p_intent, p_room, 'requester', p_msgs, p_reason, p_note);
END $$;

-- "Haber ver": karşı tarafa yeni oda bağlantısı (eski oda bağlantısı geçersiz olur; teklif ve adım
-- bağlantıları yerinde kalır). Token'ı uygulama üretir, burada yalnız özeti durur; gönderen kullanıcıdır.
CREATE OR REPLACE FUNCTION core.room_relink(p_intent uuid, p_room uuid, p_token_hash bytea,
                                            p_ttl interval DEFAULT interval '30 days') RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.room_mine(p_intent, p_room);
  v_int core.intents;
  v_old core.auth_tokens;
BEGIN
  IF octet_length(p_token_hash) IS DISTINCT FROM 32 OR p_ttl NOT BETWEEN interval '1 day' AND interval '90 days' THEN
    RAISE EXCEPTION 'oda: gecersiz baglanti' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent FOR UPDATE;
  IF v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'oda: is kapandi' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = v_me AND intent_id = p_intent AND kind = 'room_blocked'
                AND payload ->> 'room' = p_room::text) THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  -- Saatte en çok 3 yeni bağlantı (karşı tarafı rahatsız etmesin)
  IF (SELECT count(*) FROM core.events WHERE owner_id = v_me AND intent_id = p_intent AND kind = 'room_nudged'
         AND payload ->> 'room' = p_room::text AND created_at > now() - interval '1 hour') >= 3 THEN
    RAISE EXCEPTION 'oda: cok sik' USING ERRCODE = '54000';
  END IF;
  SELECT * INTO v_old FROM core.auth_tokens
   WHERE owner_id = v_me AND intent_id = p_intent AND meta ->> 'provider_node_id' = p_room::text
   ORDER BY created_at LIMIT 1;
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_me AND intent_id = p_intent AND meta ->> 'provider_node_id' = p_room::text
     AND scopes = ARRAY['room'] AND revoked_at IS NULL;
  INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
  VALUES (v_me, p_intent, p_token_hash, 'magic_link', ARRAY['room'],
          jsonb_build_object('provider_node_id', p_room, 'title', v_old.meta #>> '{card,title}',
                             'shared_text', coalesce(v_old.meta ->> 'shared_text',
                                                     (SELECT c ->> 'text' FROM jsonb_array_elements(v_old.meta #> '{card,components}') c
                                                       WHERE c ->> 'id' = 'job'))),
          now() + p_ttl);
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, p_intent, 'user', 'app', 'internal', 'room_nudged', jsonb_build_object('room', p_room, 'side', 'requester'));
END $$;

-- ---------------------------------------------------------------------------
-- Karşı taraf (bağlantıyla, hesapsız)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.room_link_view(p_token text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t      core.auth_tokens := core.room_token(p_token);
  v_room uuid := (t.meta ->> 'provider_node_id')::uuid;
  v_text text;
BEGIN
  UPDATE core.auth_tokens SET last_seen_at = now() WHERE id = t.id;
  -- İşin paylaşılan metni: teklif kartındaki "İş" satırı (talep edenin kimliği yok).
  SELECT coalesce(t.meta ->> 'shared_text', (SELECT c ->> 'text' FROM jsonb_array_elements(t.meta #> '{card,components}') c
                                              WHERE c ->> 'id' = 'job')) INTO v_text;
  IF v_text IS NULL THEN
    SELECT coalesce(x.meta ->> 'shared_text', (SELECT c ->> 'text' FROM jsonb_array_elements(x.meta #> '{card,components}') c
                                                WHERE c ->> 'id' = 'job'))
      INTO v_text FROM core.auth_tokens x
     WHERE x.owner_id = t.owner_id AND x.intent_id = t.intent_id AND x.meta ->> 'provider_node_id' = v_room::text
     ORDER BY x.created_at LIMIT 1;
  END IF;
  RETURN core.room_feed(t.owner_id, t.intent_id, v_room, 'provider') - 'title' - 'intent_id' - 'room'
         || jsonb_strip_nulls(jsonb_build_object('shared_text', v_text,
                                                 'can_quote', EXISTS (
                                                   SELECT 1 FROM core.auth_tokens q JOIN core.intents i ON i.id = q.intent_id
                                                    WHERE q.owner_id = t.owner_id AND q.intent_id = t.intent_id
                                                      AND q.meta ->> 'provider_node_id' = v_room::text
                                                      AND 'submit_quote' = ANY (q.scopes) AND q.used_at IS NULL
                                                      AND q.revoked_at IS NULL AND q.expires_at > now()
                                                      AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled'))));
END $$;

-- Teklif kartı (oda bağlantısından): bu karşı tarafın kullanılmamış teklif bağlantısının kartı.
CREATE OR REPLACE FUNCTION core.room_link_card(p_token text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens := core.room_token(p_token);
BEGIN
  RETURN (SELECT q.meta -> 'card' FROM core.auth_tokens q JOIN core.intents i ON i.id = q.intent_id
           WHERE q.owner_id = t.owner_id AND q.intent_id = t.intent_id
             AND q.meta ->> 'provider_node_id' = t.meta ->> 'provider_node_id'
             AND 'submit_quote' = ANY (q.scopes) AND q.used_at IS NULL AND q.revoked_at IS NULL AND q.expires_at > now()
             AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled')
           ORDER BY q.created_at DESC LIMIT 1);
END $$;

-- Teklif (oda bağlantısından): 001'deki core.submit_quote ile aynı kural, teklif bağlantısı üzerinden.
CREATE OR REPLACE FUNCTION core.room_link_quote(p_token text, p_payload jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t       core.auth_tokens := core.room_token(p_token);
  q       core.auth_tokens;
  v_event uuid;
BEGIN
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 16384 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO q FROM core.auth_tokens
   WHERE owner_id = t.owner_id AND intent_id = t.intent_id AND meta ->> 'provider_node_id' = t.meta ->> 'provider_node_id'
     AND 'submit_quote' = ANY (scopes) AND used_at IS NULL AND revoked_at IS NULL AND expires_at > now()
   ORDER BY created_at DESC LIMIT 1 FOR UPDATE;
  IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM core.intents WHERE id = t.intent_id
                                 AND state NOT IN ('closed', 'failed', 'expired', 'cancelled')) THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
  END IF;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id)
  VALUES (q.owner_id, q.intent_id, 'provider', 'magic_link', 'inbound', 'quote_submitted', p_payload, false, q.id::text)
  RETURNING id INTO v_event;
  UPDATE core.auth_tokens SET used_at = now() WHERE id = q.id;
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (q.owner_id, q.intent_id, 'notify_owner', jsonb_build_object('event_id', v_event));
  RETURN v_event;
END $$;

CREATE OR REPLACE FUNCTION core.room_link_post(p_token text, p_text text, p_flags jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens := core.room_token(p_token);
BEGIN
  UPDATE core.auth_tokens SET last_seen_at = now() WHERE id = t.id;
  RETURN core.room_write(t.owner_id, t.intent_id, (t.meta ->> 'provider_node_id')::uuid, 'provider', p_text, p_flags);
END $$;

-- Adım (oda bağlantısından): bu karşı taraf süren eşleşmenin tarafıysa onaylar ya da (ilk adımdan önce) reddeder.
CREATE OR REPLACE FUNCTION core.room_link_step(p_token text, p_step text, p_decision text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t     core.auth_tokens := core.room_token(p_token);
  v_int core.intents;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = t.intent_id;
  IF v_int.phase IS DISTINCT FROM 'fulfil'
     OR v_int.constraints #>> '{match,quote,provider_node_id}' IS DISTINCT FROM t.meta ->> 'provider_node_id' THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = t.owner_id AND intent_id = t.intent_id AND kind = 'room_blocked'
                AND payload ->> 'room' = t.meta ->> 'provider_node_id') THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  UPDATE core.auth_tokens SET last_seen_at = now() WHERE id = t.id;
  IF p_decision = 'decline' THEN
    PERFORM core.match_release(t.intent_id, 'provider');
    RETURN jsonb_build_object('declined', true);
  ELSIF p_decision = 'confirm' THEN
    RETURN core.step_apply(t.intent_id, p_step, 'provider');
  END IF;
  RAISE EXCEPTION 'adim: gecersiz karar' USING ERRCODE = '22023';
END $$;

CREATE OR REPLACE FUNCTION core.room_link_contact(p_token text, p_phone text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens := core.room_token(p_token);
BEGIN
  PERFORM core.room_contact_put(t.owner_id, t.intent_id, (t.meta ->> 'provider_node_id')::uuid, 'provider', p_phone);
END $$;

CREATE OR REPLACE FUNCTION core.room_link_block(p_token text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens := core.room_token(p_token);
BEGIN
  PERFORM core.room_block_put(t.owner_id, t.intent_id, (t.meta ->> 'provider_node_id')::uuid, 'provider');
END $$;

CREATE OR REPLACE FUNCTION core.room_link_report(p_token text, p_msgs uuid[], p_reason text, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens := core.room_token(p_token);
BEGIN
  RETURN core.room_report_put(t.owner_id, t.intent_id, (t.meta ->> 'provider_node_id')::uuid, 'provider',
                              p_msgs, p_reason, p_note);
END $$;

-- ---------------------------------------------------------------------------
-- Yetkiler: iç yardımcılar uygulamaya kapalı
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.room_exists(uuid, uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_token(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_match_ids(uuid, uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_feed(uuid, uuid, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_write(uuid, uuid, uuid, text, text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_contact_put(uuid, uuid, uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_release_match(uuid, uuid, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_block_put(uuid, uuid, uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_report_put(uuid, uuid, uuid, text, uuid[], text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_report_decided() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.room_mine(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_reports(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.admin_reports(integer) TO n3_app;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY[
    'core.room_list(uuid)', 'core.room_view(uuid, uuid)', 'core.room_feed_owner(uuid, uuid)', 'core.room_post(uuid, uuid, text, jsonb)',
    'core.room_contact(uuid, uuid, text)', 'core.room_block(uuid, uuid)',
    'core.room_report(uuid, uuid, uuid[], text, text)', 'core.room_relink(uuid, uuid, bytea, interval)',
    'core.room_link_view(text)', 'core.room_link_card(text)', 'core.room_link_quote(text, jsonb)',
    'core.room_link_post(text, text, jsonb)', 'core.room_link_step(text, text, text)',
    'core.room_link_contact(text, text)', 'core.room_link_block(text)',
    'core.room_link_report(text, uuid[], text, text)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;

COMMIT;
