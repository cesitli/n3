-- =============================================================================
-- N3 002: Rızayla görünürlük ve "ilgileniyorum" bildirimi (Anayasa 13.11)
--
-- Görünür kayıt yeni tablo değildir: kullanıcıya ait, visibility='public' bir 'listing'
-- düğümüdür (nodes RLS'i herkese açık düğümleri zaten okutur). Düğümde kimlik ve iletişim
-- bilgisi yoktur; yalnız kullanıcının onayladığı alanlar vardır.
--
-- Başka kullanıcının kaydına yazmak RLS ile kapalıdır. "İlgileniyorum" bu yüzden dar kapsamlı
-- bir SECURITY DEFINER fonksiyonla, yalnız kayıt sahibine bir olay olarak düşer.
--
-- Çalıştırma (süper kullanıcıyla, 001'den sonra, bir kez):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/002_listings.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;

CREATE INDEX IF NOT EXISTS nodes_listing_idx ON core.nodes (created_at DESC)
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active';

-- İlgilenen kullanıcı (çağıran) -> kayıt sahibine 'interest_received' olayı.
-- Telefon yalnız ilgilenenin kendi verdiği numaradır ve yalnız kayıt sahibine gider.
-- Aynı kişi aynı kayda bir kez bildirim gönderebilir (idempotency). Dönüş: olay id'si, tekrar ise NULL.
CREATE OR REPLACE FUNCTION core.express_interest(p_listing uuid, p_payload jsonb)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me     uuid := core.current_owner();
  l        core.nodes%ROWTYPE;
  v_intent uuid;
  v_event  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 8192
     OR coalesce(p_payload ->> 'phone', '') !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_payload ->> 'note', '')) > 280 THEN
    RAISE EXCEPTION 'gecersiz yuk' USING ERRCODE = '22023';
  END IF;

  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND (attributes ->> 'expires_at')::timestamptz > now();
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind,
                           payload, verified, external_ref_id)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'interest_received',
          jsonb_build_object('listing_id', l.id, 'listing_title', l.name,
                             'phone', p_payload ->> 'phone', 'note', coalesce(p_payload ->> 'note', ''),
                             'from', coalesce(p_payload -> 'from', '{}'::jsonb)),
          false, 'interest:' || v_me::text || ':' || l.id::text)
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_event;

  IF v_event IS NOT NULL THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('event_id', v_event));
  END IF;
  RETURN v_event;
END $$;

REVOKE ALL ON FUNCTION core.express_interest(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.express_interest(uuid, jsonb) TO n3_app;

RESET ROLE;
COMMIT;
