-- =============================================================================
-- 033 — Plan akışında katılım / oylama bağlantısı ("Katılımcılara sor").
--
-- Plan işinin özeti onaylanınca kullanıcı katılımcılara bir bağlantı gönderir (WhatsApp'ı kendisi açar).
-- Bağlantıyı açan kişi oturumsuz olarak "Katılıyorum / Katılamıyorum" der ve seçenek varsa birini oylar.
-- Sonucu yalnız işin sahibi kesinleştirir (iş 'plan_made' sonucuyla kapanır, 032).
--
-- Yeni tablo yok (dört ilkel):
--   - Bağlantı: intents.constraints.poll = {h: token özetinin hex'i, title, lines, options, at}.
--     Token yalnız üretildiği yanıtta döner; veritabanında özeti durur. Yeni bağlantı eskisini geçersiz kılar.
--   - Oy: core.events (kind 'plan_vote', actor 'provider' = karşı taraf, kanal 'link'). Her katılımcının
--     tarayıcı kimliği (voter) için son oy geçerlidir. İş başına en çok 300 oy.
-- Bağlantıyı açan kişi yalnız başlığı, kullanıcının paylaştığı satırları ve oy sayılarını görür;
-- kimin oy verdiğini (ad) yalnız işin sahibi görür.
--
-- Çalıştırma (depo klasöründen, 032'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/033_plan_poll.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS intents_plan_poll_idx ON core.intents ((constraints #>> '{poll,h}'))
  WHERE constraints ? 'poll';

-- Oy sayıları: her katılımcının son oyu.
CREATE OR REPLACE FUNCTION core.plan_poll_tally(p_intent uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH last AS (
    SELECT DISTINCT ON (e.payload ->> 'voter') e.payload AS p
      FROM core.events e
     WHERE e.intent_id = p_intent AND e.kind = 'plan_vote'
     ORDER BY e.payload ->> 'voter', e.created_at DESC
  )
  SELECT jsonb_build_object(
    'yes', count(*) FILTER (WHERE (p ->> 'attend')::boolean),
    'no',  count(*) FILTER (WHERE NOT (p ->> 'attend')::boolean),
    'options', coalesce((SELECT jsonb_object_agg(o, n) FROM (
        SELECT p ->> 'option' AS o, count(*) AS n FROM last
         WHERE p ->> 'option' IS NOT NULL AND (p ->> 'attend')::boolean GROUP BY 1) x), '{}'::jsonb))
    FROM last
$$;

-- Bağlantıyı açan (oturumsuz) görür: başlık, paylaşılan satırlar, seçenekler, açık mı, oy sayıları.
CREATE OR REPLACE FUNCTION core.plan_poll_peek(p_hash bytea)
RETURNS TABLE (title text, lines jsonb, options jsonb, open boolean, tally jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT i.constraints #>> '{poll,title}', coalesce(i.constraints #> '{poll,lines}', '[]'::jsonb),
         coalesce(i.constraints #> '{poll,options}', '[]'::jsonb),
         i.state NOT IN ('closed', 'failed', 'expired', 'cancelled'), core.plan_poll_tally(i.id)
    FROM core.intents i
   WHERE p_hash IS NOT NULL AND octet_length(p_hash) = 32
     AND i.constraints ? 'poll' AND i.constraints #>> '{poll,h}' = encode(p_hash, 'hex')
     AND (i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') OR i.updated_at > now() - interval '30 days')
$$;

-- Katılımcının yanıtı. voter: tarayıcının rastgele kimliği; aynı kişi yeniden oy verirse son oyu geçer.
CREATE OR REPLACE FUNCTION core.plan_poll_vote(p_hash bytea, p_voter text, p_name text, p_attend boolean,
                                               p_option text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_i  core.intents%ROWTYPE;
  v_n  integer;
  v_nm text := nullif(btrim(coalesce(p_name, '')), '');
BEGIN
  SELECT * INTO v_i FROM core.intents i
   WHERE p_hash IS NOT NULL AND octet_length(p_hash) = 32
     AND i.constraints ? 'poll' AND i.constraints #>> '{poll,h}' = encode(p_hash, 'hex')
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'baglanti bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_i.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'plan kesinlesti' USING ERRCODE = '55000';
  END IF;
  IF coalesce(p_voter, '') !~ '^[A-Za-z0-9_-]{8,40}$' OR p_attend IS NULL
     OR (v_nm IS NOT NULL AND (length(v_nm) > 40 OR core.has_hidden_chars(v_nm) OR v_nm ~ '[<>]'))
     OR (p_option IS NOT NULL AND NOT (v_i.constraints #> '{poll,options}') ? p_option) THEN
    RAISE EXCEPTION 'oy gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT count(*) INTO v_n FROM core.events WHERE intent_id = v_i.id AND kind = 'plan_vote';
  IF v_n >= 300 THEN
    RAISE EXCEPTION 'oy siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_i.owner_id, v_i.id, 'provider', 'link', 'inbound', 'plan_vote',
          jsonb_build_object('voter', p_voter, 'name', v_nm, 'attend', p_attend,
                             'option', CASE WHEN p_attend THEN p_option END));
  RETURN core.plan_poll_tally(v_i.id);
END $$;

REVOKE ALL ON FUNCTION core.plan_poll_tally(uuid), core.plan_poll_peek(bytea),
  core.plan_poll_vote(bytea, text, text, boolean, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.plan_poll_tally(uuid), core.plan_poll_peek(bytea),
  core.plan_poll_vote(bytea, text, text, boolean, text) TO n3_app;

COMMIT;
