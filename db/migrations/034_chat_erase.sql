-- =============================================================================
-- 034 — Sohbet silme, anonim öğrenme veri seti ve saklama süreleri (Anayasa 8.4, 8.6, 10.1, 16.3).
--
-- Silme (kullanıcının hakkı):
--   core.erase_chat(p_intent)  : bir işin sohbetini siler. İş önce kapanmış olmalıdır (uygulama
--                                "Vazgeçtim" sonucuyla kapatır; silme de bir Sonuç'tur). Silinenler:
--                                işin içerik taşıyan olayları (mesaj, cevap, kart, araç izi, teklif),
--                                işin başlığı / ilk cümlesi / cevapları / gömme vektörü, sonucun teklif
--                                ayrıntısı, o işten doğan hafıza, işin bağlantı token'ları, görünür kaydı.
--                                Kalanlar (içeriksiz): iş satırının iskeleti (tür, durum, tarih), sonuç türü,
--                                rıza ve şart onayı kanıtları ve yeni 'chat_erased' makbuzu.
--   core.erase_chat(NULL, t)   : işe bağlanmamış sohbeti (t'den eskiyse; t NULL ise tamamını) siler.
--   Olay günlüğü yalnız eklenir; bu fonksiyonlar Anayasa 10.1'deki "ayrı kontrollü süreç"tir:
--   n3_admin sahiplidir (core.forbid_mutation yalnız ona izin verir) ve yalnız çağıranın kendi
--   verisine (app.owner_id) dokunur.
--
-- Anonim öğrenme veri seti:
--   core.learning_inbox    : uygulama, silmeden hemen önce işin anonim örneğini buraya EKLER (okuyamaz).
--   core.learning_flush(k) : bekleyen örnek k'yı geçince örnekler rastgele sırayla core.learning_samples'a
--                            taşınır ve kutudan silinir. Böylece örnek, eklendiği işlem veya sıra üzerinden
--                            de silme makbuzuyla eşleştirilemez.
--   core.learning_samples  : kullanıcı, iş, olay kimliği yok; kimlik zaman içermez (uuid v4); zaman yalnız ay.
--                            Uygulama rolleri bu tabloyu göremez.
--
-- Saklama süreleri (gece görevi, python -m app.privacy.retention):
--   core.retention_due(...) : süresi dolanları sahip ve iş olarak listeler; silme her sahip için o sahibin
--                             bağlamında (owner_tx) aynı erase_chat yoluyla yapılır.
--
-- Çalıştırma (depo klasöründen, 030'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/034_chat_erase.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- 1. Veri seti -----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.learning_inbox (
  sample jsonb NOT NULL CHECK (jsonb_typeof(sample) = 'object' AND pg_column_size(sample) < 65536)
);
ALTER TABLE core.learning_inbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.learning_inbox FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS learning_inbox_insert ON core.learning_inbox;
CREATE POLICY learning_inbox_insert ON core.learning_inbox FOR INSERT TO n3_app, n3_worker WITH CHECK (true);
GRANT INSERT ON core.learning_inbox TO n3_app, n3_worker;   -- yalnız ekleme: okuma ve silme yok

CREATE TABLE IF NOT EXISTS core.learning_samples (
  id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),   -- v4: zaman bilgisi taşımaz (uuidv7 taşır)
  month   date NOT NULL CHECK (extract(day FROM month) = 1),
  sample  jsonb NOT NULL CHECK (jsonb_typeof(sample) = 'object')
);
ALTER TABLE core.learning_samples ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.learning_samples FORCE ROW LEVEL SECURITY;   -- politika yok: uygulama rolleri göremez
CREATE INDEX IF NOT EXISTS learning_samples_month_idx ON core.learning_samples (month);

CREATE OR REPLACE FUNCTION core.learning_flush(p_min integer DEFAULT 20) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer;
BEGIN
  LOCK TABLE core.learning_inbox IN EXCLUSIVE MODE;
  SELECT count(*) INTO v_n FROM core.learning_inbox;
  IF v_n = 0 OR v_n < greatest(p_min, 1) THEN
    RETURN 0;
  END IF;
  INSERT INTO core.learning_samples (month, sample)
  SELECT date_trunc('month', now())::date, sample - 'month'
    FROM core.learning_inbox ORDER BY random();
  DELETE FROM core.learning_inbox;
  RETURN v_n;
END $$;

-- 2. Silme -----------------------------------------------------------------------
-- Silinse de kalan olaylar: içerik taşımayan sonuç ve rıza / şart onayı kanıtları.
CREATE OR REPLACE FUNCTION core.erase_keep_kinds() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT ARRAY['intent_closed', 'intent_cancelled', 'chat_erased', 'consent_given', 'search_consent',
               'booking_terms_accepted', 'visibility_terms_accepted', 'privacy_notice_ack']
$$;

-- İşe bağlanmamış sohbetin içerik taşıyan olayları (giriş / güvenlik kayıtları bunlardan değildir).
CREATE OR REPLACE FUNCTION core.erase_loose_kinds() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT ARRAY['chat_message', 'chat_reply', 'message_split', 'job_split', 'card_rendered', 'card_answered',
               'card_invalid', 'tool_called', 'assistant_plan', 'screen_composed', 'role_proposed']
$$;

CREATE OR REPLACE FUNCTION core.erase_chat(p_intent uuid, p_before timestamptz DEFAULT NULL) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_int core.intents%ROWTYPE;
  v_n   integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF p_intent IS NULL THEN
    DELETE FROM core.events
     WHERE owner_id = v_me AND intent_id IS NULL AND kind = ANY(core.erase_loose_kinds())
       AND (p_before IS NULL OR created_at < p_before);
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n > 0 THEN
      INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
      VALUES (v_me, CASE WHEN p_before IS NULL THEN 'user' ELSE 'system' END, 'app', 'internal', 'chat_erased',
              jsonb_build_object('events', v_n, 'scope', 'loose'));
    END IF;
    RETURN v_n;
  END IF;

  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = v_me FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_int.state NOT IN ('closed', 'failed', 'expired', 'cancelled') AND v_int.ttl_expires_at > now() THEN
    RAISE EXCEPTION 'is acik: once kapatilmali' USING ERRCODE = '55000';
  END IF;
  IF coalesce((v_int.constraints ->> 'erased')::boolean, false) THEN
    RETURN 0;
  END IF;

  IF to_regclass('core.orders') IS NOT NULL THEN
    -- A2A siparişinin dayandığı kabul olayı işlem kaydıdır (003): silinmez (silinirse sipariş de düşerdi).
    EXECUTE 'DELETE FROM core.events e
              WHERE e.owner_id = $1 AND e.intent_id = $2 AND e.kind <> ALL(core.erase_keep_kinds())
                AND NOT EXISTS (SELECT 1 FROM core.orders o WHERE o.accepted_event_id = e.id)'
      USING v_me, p_intent;
  ELSE
    DELETE FROM core.events
     WHERE owner_id = v_me AND intent_id = p_intent AND kind <> ALL(core.erase_keep_kinds());
  END IF;
  GET DIAGNOSTICS v_n = ROW_COUNT;

  -- Görünür kayıt (ilan): başlık ve önizleme silinir, kayıt kapanır.
  UPDATE core.nodes
     SET name = 'Silinmiş kayıt', status = 'archived', visibility = 'private',
         attributes = jsonb_build_object('erased', true, 'expires_at', now())
   WHERE owner_id = v_me AND kind = 'listing' AND id::text = v_int.constraints ->> 'listing_id';

  DELETE FROM core.memories WHERE owner_id = v_me AND source_intent_id = p_intent;
  DELETE FROM core.auth_tokens WHERE owner_id = v_me AND intent_id = p_intent AND token_type <> 'session';
  DELETE FROM core.jobs WHERE owner_id = v_me AND intent_id = p_intent;

  -- İskelet kalır (sayımlar, sonuç türü, tarih); kişisel içerik kalmaz.
  UPDATE core.intents
     SET goal_summary = 'Silinmiş sohbet',
         constraints = jsonb_strip_nulls(jsonb_build_object(
           'erased', true, 'erased_at', now(),
           'route', v_int.constraints -> 'route', 'type', v_int.constraints -> 'type',
           'sensitive_flag', v_int.constraints -> 'sensitive_flag')),
         missing = '[]'::jsonb,
         result = CASE WHEN v_int.result IS NULL THEN NULL ELSE v_int.result - 'quote' - 'note' END,
         embedding = NULL, embedding_model = NULL
   WHERE id = p_intent;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, p_intent, CASE WHEN p_before IS NULL THEN 'user' ELSE 'system' END, 'app', 'internal',
          'chat_erased', jsonb_build_object('events', v_n, 'scope', 'job'));
  RETURN v_n;
END $$;

-- 3. Saklama süreleri ------------------------------------------------------------
-- Süresi dolanlar: (sahip, iş | NULL, neden). Satır döndürür, silmez; silme sahibin bağlamında yapılır.
--   loose  : işe bağlanmamış sohbet, p_loose'dan eski
--   closed : kapanmış (ya da süresi geçmiş) iş, p_closed'dan önce kapanmış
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

CREATE INDEX IF NOT EXISTS events_loose_idx ON core.events (created_at) WHERE intent_id IS NULL;

REVOKE ALL ON FUNCTION core.learning_flush(integer), core.erase_chat(uuid, timestamptz),
  core.retention_due(interval, interval, interval, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.erase_chat(uuid, timestamptz) TO n3_app, n3_worker;
-- Gece görevi uygulamanın bağlantısıyla da çalışabilsin diye n3_app'e de açıktır (yalnız kimlik listesi döner).
GRANT EXECUTE ON FUNCTION core.learning_flush(integer),
  core.retention_due(interval, interval, interval, integer) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.erase_keep_kinds(), core.erase_loose_kinds() TO n3_app, n3_worker;

COMMIT;
