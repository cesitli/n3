-- =============================================================================
-- 089 — Saklama süresi yalnız konuşmayı siler: üyenin iş kaydı kalır (Anayasa 1.6, 8.6, v1.18).
--
-- 085 "Bu sohbeti sil"i işten ayırmıştı; gece görevi (034) ise kapanmasından 12 ay geçen işin KAYDINI da siliyordu.
-- Artık süre dolunca işin yalnız konuşması gider (core.erase_talk); başlık, cevaplar, ilan, teklif ve yazışma kalır.
-- Kaydı yalnız kullanıcı siler ("Bu işin kaydını sil"). Değişmeyenler: iş doğmamış taslak sohbetiyle birlikte,
-- oturumu bitmiş misafirin verisi ise tümüyle silinir.
--
--   core.erase_talk(iş, sistem) : 085'teki işlevin aynısı; sistem = true ise iz kaydında silen "system" görünür.
--   core.retention_due(...)     : 034'teki işlev; konuşması silinmiş iş, yeni konuşma yoksa bir daha dönmez.
--
-- Bu dosya kurulmadan gece görevi süresi dolan işlere dokunmaz (hata sayar), eski yola düşmez.
--
-- Çalıştırma (depo klasöründen, 085'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/089_retention_keeps_jobs.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.erase_talk(p_intent uuid, p_system boolean) RETURNS integer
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
  VALUES (v_me, p_intent, CASE WHEN p_system THEN 'system' ELSE 'user' END, 'app', 'internal', 'chat_erased', jsonb_build_object('events', v_n, 'scope', 'talk'));
  RETURN v_n;
END $$;

CREATE OR REPLACE FUNCTION core.erase_talk(p_intent uuid) RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.erase_talk(p_intent, false)
$$;

-- Süresi dolanlar: (sahip, iş | NULL, neden). Satır döndürür, silmez; silme sahibin bağlamında yapılır.
--   loose  : işe bağlanmamış sohbet, p_loose'dan eski
--   closed : p_closed'dan önce kapanmış (ya da süresi geçmiş) işin sohbeti
--   guest  : misafir; tüm oturumları p_guest_grace'ten önce sona ermiş ve hesaba taşınmamış (her işi)
CREATE OR REPLACE FUNCTION core.retention_due(p_loose interval, p_closed interval, p_guest_grace interval,
                                              p_limit integer DEFAULT 500)
RETURNS TABLE (owner_id uuid, intent_id uuid, reason text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH guests AS (
    SELECT n.id
      FROM core.nodes n
     WHERE n.kind = 'person' AND n.owner_id = n.id AND coalesce((n.attributes ->> 'guest')::boolean, false)
       AND NOT EXISTS (SELECT 1 FROM core.auth_tokens t
                        WHERE t.owner_id = n.id AND t.token_type = 'session'
                          AND t.revoked_at IS NULL AND t.expires_at > now() - p_guest_grace)
       AND EXISTS (SELECT 1 FROM core.auth_tokens t WHERE t.owner_id = n.id AND t.token_type = 'session')
  ),
  due AS (
    SELECT DISTINCT e.owner_id, NULL::uuid AS intent_id, 'loose' AS reason
      FROM core.events e
     WHERE e.intent_id IS NULL AND e.kind = ANY(core.erase_loose_kinds()) AND e.created_at < now() - p_loose
    UNION ALL
    SELECT i.owner_id, i.id, 'closed'
      FROM core.intents i
     WHERE NOT coalesce((i.constraints ->> 'erased')::boolean, false)
       AND (i.state IN ('closed', 'failed', 'expired', 'cancelled') OR i.ttl_expires_at <= now())
       AND coalesce(i.closed_at, (i.result ->> 'at')::timestamptz, least(i.ttl_expires_at, i.updated_at))
           < now() - p_closed
       -- konuşması zaten silinmiş iş her gece yeniden gelmez (bekleyen soru kartı silinmez, sayılmaz)
       AND (NOT i.constraints ? 'talk_erased_at'
            OR EXISTS (SELECT 1 FROM core.events e
                        WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = ANY(core.erase_talk_kinds())
                          AND e.created_at > (i.constraints ->> 'talk_erased_at')::timestamptz
                          AND (i.constraints ->> 'current_card_id' IS NULL
                               OR e.payload ->> 'card_id' IS DISTINCT FROM i.constraints ->> 'current_card_id')))
    UNION ALL
    SELECT i.owner_id, i.id, 'guest'
      FROM core.intents i JOIN guests g ON g.id = i.owner_id
     WHERE NOT coalesce((i.constraints ->> 'erased')::boolean, false)
    UNION ALL
    SELECT DISTINCT e.owner_id, NULL::uuid, 'guest'
      FROM core.events e JOIN guests g ON g.id = e.owner_id
     WHERE e.intent_id IS NULL AND e.kind = ANY(core.erase_loose_kinds())
  )
  SELECT owner_id, intent_id, reason FROM due ORDER BY owner_id, intent_id NULLS LAST LIMIT p_limit
$$;

REVOKE ALL ON FUNCTION core.erase_talk(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.erase_talk(uuid, boolean) TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
