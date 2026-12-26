-- =============================================================================
-- 115 — İşlemin içinden yazışma: iki hesap arasındaki kaydın (sipariş, randevu, kiralama) konuşması.
--
-- 038'deki oda (iş, karşı tarafın düğümü) içindir ve karşı taraf bağlantıyla girer. Burada iki tarafın da hesabı
-- vardır; oda = (kaydın türü, kaydın kimliği) ve ayrıca açılmaz: kayıt varsa konuşması da vardır. Kaydın tarafları
-- core.work_room'dan okunur; yeni bir kayıt türü yalnız oraya eklenir, gerisi aynı çalışır.
--
-- Yeni tablo yok (Anayasa 13.14): mesaj 'room_msg' olayıdır {ref_kind, room, side, text, flags}. Sahibi işletmedir
-- (kaydın owner_id'si), işe bağlanmaz: satıcı ilanının sohbetini silse de siparişin konuşması durur. Öteki taraf yalnız
-- buradaki fonksiyonlarla okur. 'room_seen' taraf başına tek satırdır (son okuma).
--   side: 'requester' = müşteri, 'provider' = işletme.
-- Ödenmemiş kartlı siparişin (114) konuşması yoktur. Kayıt sonuçlandıktan 30 gün sonra yazılamaz, okunur.
-- Silme: iş sohbetleriyle aynı süre (N3_CLOSED_JOB_RETENTION_DAYS), gece görevi core.work_room_purge çağırır.
--
-- Çalıştırma (depo klasöründen, 114'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/115_work_rooms.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS events_work_room_idx ON core.events ((payload ->> 'room'), created_at)
  WHERE kind IN ('room_msg', 'room_seen', 'room_blocked') AND intent_id IS NULL;
CREATE INDEX IF NOT EXISTS events_work_owner_idx ON core.events (owner_id, created_at DESC)
  WHERE kind = 'room_msg' AND intent_id IS NULL;

-- Kaydın tarafları. Yalnız taraflardan birine döner; side: soranın tarafı. ended_at: boşsa sürüyor.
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
           WHERE p_kind = 'booking' AND b.id = p_ref AND b.customer_id IS NOT NULL) x
    LEFT JOIN core.nodes n ON n.id = x.listing_id
   WHERE core.current_owner() IN (x.owner_id, x.customer_id)
$$;

CREATE OR REPLACE FUNCTION core.work_room_unread(p_owner uuid, p_ref uuid, p_side text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT count(*)::integer FROM core.events m
   WHERE m.intent_id IS NULL AND m.kind = 'room_msg' AND m.payload ->> 'room' = p_ref::text AND m.owner_id = p_owner
     AND m.payload ->> 'side' <> p_side
     AND m.created_at > coalesce((SELECT max((s.payload ->> 'at')::timestamptz) FROM core.events s
                                   WHERE s.intent_id IS NULL AND s.kind = 'room_seen' AND s.payload ->> 'room' = p_ref::text
                                     AND s.owner_id = p_owner AND s.payload ->> 'side' = p_side), '-infinity')
$$;

-- Listeler için: tarafı olduğum kayıtların okunmamış sayısı (0 da döner: konuşması var demektir).
CREATE OR REPLACE FUNCTION core.work_room_counts(p_kind text, p_refs uuid[]) RETURNS TABLE (ref uuid, unread integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT r, core.work_room_unread(w.owner_id, r, w.side) FROM unnest(p_refs) r, LATERAL core.work_room(p_kind, r) w
$$;

-- Okunmamış konuşmalarım (son 30 gün): ana ekran ve Panelim uyarısı.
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

-- Konuşmayı aç: mesajlar ve "gördüm" işareti.
CREATE OR REPLACE FUNCTION core.work_room_view(p_kind text, p_ref uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w       record;
  v_other timestamptz;
  v_block boolean;
  v_items jsonb;
BEGIN
  SELECT * INTO w FROM core.work_room(p_kind, p_ref);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF core.work_room_unread(w.owner_id, p_ref, w.side) > 0 THEN
    UPDATE core.events SET payload = payload || jsonb_build_object('at', clock_timestamp())
     WHERE intent_id IS NULL AND kind = 'room_seen' AND payload ->> 'room' = p_ref::text AND owner_id = w.owner_id AND payload ->> 'side' = w.side;
    IF NOT FOUND THEN
      INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
      VALUES (w.owner_id, 'user', 'app', 'internal', 'room_seen',
              jsonb_build_object('ref_kind', p_kind, 'room', p_ref, 'side', w.side, 'at', clock_timestamp()));
    END IF;
  END IF;
  SELECT max((s.payload ->> 'at')::timestamptz) INTO v_other FROM core.events s
   WHERE s.intent_id IS NULL AND s.kind = 'room_seen' AND s.payload ->> 'room' = p_ref::text AND s.owner_id = w.owner_id AND s.payload ->> 'side' <> w.side;
  v_block := EXISTS (SELECT 1 FROM core.events b WHERE b.intent_id IS NULL AND b.kind = 'room_blocked' AND b.payload ->> 'room' = p_ref::text
                        AND b.owner_id = w.owner_id);
  SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object('id', m.id, 'at', m.created_at, 'type', 'msg',
           'side', m.payload ->> 'side', 'text', m.payload ->> 'text',
           'flags', CASE WHEN m.payload ->> 'side' <> w.side THEN m.payload -> 'flags' END,
           'seen', CASE WHEN m.payload ->> 'side' = w.side THEN coalesce(v_other >= m.created_at, false) END)) ORDER BY m.created_at, m.id), '[]')
    INTO v_items FROM core.events m
   WHERE m.intent_id IS NULL AND m.kind = 'room_msg' AND m.payload ->> 'room' = p_ref::text AND m.owner_id = w.owner_id;
  RETURN jsonb_build_object('side', w.side, 'items', v_items, 'blocked', CASE WHEN v_block THEN 'admin' END,
    'counterpart', CASE w.side WHEN 'provider' THEN w.customer ELSE w.business END,
    'open', NOT v_block AND (w.ended_at IS NULL OR w.ended_at > now() - interval '30 days'));
END $$;

CREATE OR REPLACE FUNCTION core.work_room_post(p_kind text, p_ref uuid, p_text text, p_flags jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w    record;
  v_id uuid;
BEGIN
  p_text := btrim(coalesce(p_text, ''));
  IF length(p_text) NOT BETWEEN 1 AND 1000 THEN
    RAISE EXCEPTION 'oda: mesaj bos ya da uzun' USING ERRCODE = '22023';
  END IF;
  IF p_flags IS NOT NULL AND (jsonb_typeof(p_flags) <> 'array' OR jsonb_array_length(p_flags) > 6) THEN
    RAISE EXCEPTION 'oda: gecersiz isaret' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO w FROM core.work_room(p_kind, p_ref);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF w.ended_at <= now() - interval '30 days' THEN
    RAISE EXCEPTION 'oda: is kapandi' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.events WHERE intent_id IS NULL AND kind = 'room_blocked' AND payload ->> 'room' = p_ref::text AND owner_id = w.owner_id) THEN
    RAISE EXCEPTION 'oda: kapatildi' USING ERRCODE = '55000';
  END IF;
  IF (SELECT count(*) FROM core.events WHERE intent_id IS NULL AND kind = 'room_msg' AND payload ->> 'room' = p_ref::text) >= 300 THEN
    RAISE EXCEPTION 'oda: mesaj siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (w.owner_id, CASE w.side WHEN 'provider' THEN 'provider' ELSE 'user' END, core.current_owner(), 'app',
          CASE w.side WHEN 'provider' THEN 'outbound' ELSE 'inbound' END, 'room_msg',
          jsonb_strip_nulls(jsonb_build_object('ref_kind', p_kind, 'room', p_ref, 'side', w.side, 'text', p_text,
                                               'flags', CASE WHEN jsonb_array_length(coalesce(p_flags, '[]')) > 0 THEN p_flags END)))
  RETURNING id INTO v_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, 'notify_owner', jsonb_build_object('ref_kind', p_kind, 'room', p_ref));
  RETURN v_id;
END $$;

-- Şikâyet: 017 kuyruğu, 038'deki gibi yalnız karşı tarafın son 10 mesajının kopyasıyla.
CREATE OR REPLACE FUNCTION core.work_room_report(p_kind text, p_ref uuid, p_reason text, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  w    record;
  v_ev jsonb;
  v_id uuid;
  v_me uuid := core.current_owner();
BEGIN
  IF p_reason NOT IN ('inappropriate', 'fraud', 'misleading', 'fake', 'other') THEN
    RAISE EXCEPTION 'oda: gecersiz sebep' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO w FROM core.work_room(p_kind, p_ref);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'oda bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF (SELECT count(*) FROM core.reports WHERE reporter_id = v_me AND created_at > now() - interval '1 day') >= 10 THEN
    RAISE EXCEPTION 'gunluk sikayet siniri' USING ERRCODE = '54000';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('at', x.created_at, 'text', x.payload ->> 'text') ORDER BY x.created_at), '[]') INTO v_ev
    FROM (SELECT e.created_at, e.payload FROM core.events e
           WHERE e.intent_id IS NULL AND e.kind = 'room_msg' AND e.payload ->> 'room' = p_ref::text AND e.owner_id = w.owner_id
             AND e.payload ->> 'side' <> w.side ORDER BY e.created_at DESC LIMIT 10) x;
  IF jsonb_array_length(v_ev) = 0 THEN
    RAISE EXCEPTION 'oda: sikayet edilecek mesaj yok' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.reports (reporter_id, target_kind, target_id, target_owner, reason, note, evidence)
  VALUES (v_me, 'message', p_ref, CASE w.side WHEN 'provider' THEN w.customer_id ELSE w.owner_id END, p_reason, p_note,
          jsonb_build_object('ref_kind', p_kind, 'room', p_ref, 'owner', w.owner_id, 'by', w.side, 'messages', v_ev))
  ON CONFLICT (reporter_id, target_id) WHERE status = 'open'
  DO UPDATE SET evidence = EXCLUDED.evidence, note = coalesce(EXCLUDED.note, core.reports.note)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Yönetici "kaldır" derse konuşma kapanır. 038'deki işin odası aynı; kaydın odası eklendi (sipariş ve iadesi sürer).
CREATE OR REPLACE FUNCTION core.room_report_decided() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.target_kind = 'message' AND NEW.status = 'actioned' AND OLD.status = 'open' AND NEW.evidence IS NOT NULL THEN
    IF NEW.evidence ? 'ref_kind' THEN
      INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
      SELECT n.id, 'system', 'platform', 'internal', 'room_blocked',
             jsonb_build_object('ref_kind', NEW.evidence -> 'ref_kind', 'room', NEW.evidence -> 'room', 'side', 'admin')
        FROM core.nodes n WHERE n.id = (NEW.evidence ->> 'owner')::uuid;
    ELSE
      PERFORM core.room_block_put((NEW.evidence ->> 'owner')::uuid, (NEW.evidence ->> 'intent')::uuid,
                                  (NEW.evidence ->> 'room')::uuid, 'admin');
    END IF;
  END IF;
  RETURN NEW;
END $$;

-- Gece görevi: sonuçlanalı p_days gün geçen (ya da kaydı kalmayan) konuşmalar silinir; kaydın kendisi durur.
CREATE OR REPLACE FUNCTION core.work_room_purge(p_days integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  DELETE FROM core.events e
   WHERE e.intent_id IS NULL AND e.kind IN ('room_msg', 'room_seen', 'room_blocked') AND e.payload ? 'ref_kind'
     AND NOT EXISTS (SELECT 1 FROM core.shop_orders o WHERE o.id::text = e.payload ->> 'room'
                        AND (o.status IN ('pending', 'accepted') OR o.updated_at > now() - make_interval(days => greatest(p_days, 30))))
     AND NOT EXISTS (SELECT 1 FROM core.bookings b WHERE b.id::text = e.payload ->> 'room'
                        AND b.ends_at > now() - make_interval(days => greatest(p_days, 30)));
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.work_room(text, uuid), core.work_room_unread(uuid, uuid, text), core.work_room_counts(text, uuid[]),
  core.work_room_inbox(integer), core.work_room_view(text, uuid), core.work_room_post(text, uuid, text, jsonb),
  core.work_room_report(text, uuid, text, text), core.work_room_purge(integer), core.room_report_decided() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.work_room_counts(text, uuid[]), core.work_room_inbox(integer), core.work_room_view(text, uuid),
  core.work_room_post(text, uuid, text, jsonb), core.work_room_report(text, uuid, text, text), core.work_room_purge(integer) TO n3_app;
COMMIT;
