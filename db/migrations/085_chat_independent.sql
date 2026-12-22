-- =============================================================================
-- 085 — İşlem sohbetten bağımsızdır: sohbeti silmek işi ve kayıtlarını silmez (Anayasa 8.6, v1.13).
--
-- 034'te bir işin sohbetini silmek işi "Vazgeçtim" ile kapatıyor, ilanını yayından kaldırıyor, teklif
-- bağlantılarını ve gelen teklifleri siliyordu. İşlem sohbetin İÇİNDEN ilerler ama ona bağlı değildir:
--
--   core.intent_has_work(iş) : bu sohbetten bir iş doğdu mu? Özeti onaylanmış (toplama / onay aşamasını
--                              geçmiş) ya da kayıt üretmiş (ilan, sayfa, teklif bağlantısı, teklif, ilgi, randevu,
--                              sipariş, belge, kredi hareketi, alt iş) ya da anlaşmayla kapanmış iş için true.
--                              Sektör ya da işlem adı içermez; yalnız aşama ve kayıtlara bakar.
--   core.erase_talk(iş)      : yalnız KONUŞMAYI siler (mesaj, yanıt, sorulan kartlar ve cevap olayları, ekran
--                              metinleri, konuşmadan biriken ham cümleler). İşin durumu, aşaması, cevapları, başlığı,
--                              ilanı, teklifleri, bağlantıları, karşı tarafla yazışması, hafızası ve adım izleri kalır.
--                              Bekleyen soru kartı da kalır: iş kaldığı yerden sürer. Açık işte de çalışır; işi KAPATMAZ.
--
-- core.erase_chat (034) değişmedi: işin KAYDINI siler. Artık yalnız kullanıcı kapanmış bir işin kaydını ayrıca
-- silmek istediğinde, hiç işe dönüşmemiş taslakta ve saklama süresi dolunca (gece görevi) çağrılır.
--
-- Çalıştırma (depo klasöründen, 084'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/085_chat_independent.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- İşin içindeki konuşma olayları. 'tool_called' yok: içerik taşımaz, işlemin adım izidir ("Teklif isteğini hazırladım").
CREATE OR REPLACE FUNCTION core.erase_talk_kinds() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT array_remove(core.erase_loose_kinds(), 'tool_called')
$$;

CREATE OR REPLACE FUNCTION core.intent_has_work(p_intent uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  i    core.intents%ROWTYPE;
BEGIN
  SELECT * INTO i FROM core.intents WHERE id = p_intent AND owner_id = v_me;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  RETURN i.state = 'closed'                                                    -- bir sonuçla bitti ("Vazgeçtim" değil)
      OR coalesce(i.phase, 'collect') NOT IN ('collect', 'confirm', 'setup', 'done')
      OR i.constraints ?| ARRAY['listing_id', 'booking', 'booking_draft', 'on_payment', 'match', 'poll', 'document_id']
      OR EXISTS (SELECT 1 FROM core.auth_tokens t
                  WHERE t.owner_id = v_me AND t.intent_id = i.id AND t.token_type = 'magic_link')
      OR EXISTS (SELECT 1 FROM core.events e
                  WHERE e.owner_id = v_me AND e.intent_id = i.id
                    AND e.kind IN ('quote_submitted', 'interest_received', 'booking_requested', 'plan_vote', 'room_msg'))
      OR EXISTS (SELECT 1 FROM core.bookings b    WHERE b.customer_id = v_me AND b.customer_intent_id = i.id)
      OR EXISTS (SELECT 1 FROM core.shop_orders s WHERE s.customer_id = v_me AND s.customer_intent_id = i.id)
      OR EXISTS (SELECT 1 FROM core.orders o      WHERE o.owner_id = v_me AND o.intent_id = i.id)
      OR EXISTS (SELECT 1 FROM core.documents d   WHERE d.owner_id = v_me AND d.intent_id = i.id)
      OR EXISTS (SELECT 1 FROM core.credit_ledger l WHERE l.owner_id = v_me AND l.intent_id = i.id)
      OR EXISTS (SELECT 1 FROM core.intents k     WHERE k.owner_id = v_me AND k.parent_intent_id = i.id);
END $$;

CREATE OR REPLACE FUNCTION core.erase_talk(p_intent uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  i    core.intents%ROWTYPE;
  v_n  integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT * INTO i FROM core.intents WHERE id = p_intent AND owner_id = v_me FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  DELETE FROM core.events e
   WHERE e.owner_id = v_me AND e.intent_id = p_intent AND e.kind = ANY(core.erase_talk_kinds())
     -- bekleyen soru işin parçasıdır; silinirse iş ilerleyemez
     AND (i.constraints ->> 'current_card_id' IS NULL
          OR e.payload ->> 'card_id' IS DISTINCT FROM i.constraints ->> 'current_card_id');
  GET DIAGNOSTICS v_n = ROW_COUNT;

  IF v_n = 0 AND NOT (i.constraints ? 'said') AND i.constraints ? 'talk_erased_at' THEN
    RETURN 0;                                                                  -- ikinci kez: yeni konuşma yok
  END IF;

  -- Konuşmadan biriken ham cümleler gider; işin tanımı (başlık, ilk cümle, seçilen cevaplar) kalır.
  UPDATE core.intents
     SET constraints = (constraints - 'said' - 'source_text')
                       || CASE WHEN constraints ? 'source_text' THEN '{"source_text": true}'::jsonb ELSE '{}'::jsonb END
                       || jsonb_build_object('talk_erased_at', now())
   WHERE id = p_intent;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, p_intent, 'user', 'app', 'internal', 'chat_erased', jsonb_build_object('events', v_n, 'scope', 'talk'));
  RETURN v_n;
END $$;

REVOKE ALL ON FUNCTION core.intent_has_work(uuid), core.erase_talk(uuid), core.erase_talk_kinds() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.intent_has_work(uuid), core.erase_talk(uuid), core.erase_talk_kinds() TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
