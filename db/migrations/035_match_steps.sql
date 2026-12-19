-- =============================================================================
-- 035 — Eşleşme sonrası adımlar: tek yorumlayıcının ilk parçası (ilerletme ve onay ilkeli).
--
-- Bugüne kadar teklif seçilince iş hemen kapanıyordu ve sonuç tek tarafın beyanıydı (030,
-- declared_by = requester). İşlem sözlüğünde `after` adımları olan işlerde (031, yalnız teklif akışı)
-- artık:
--   1. Talep eden bir teklifi seçer: core.match_select. İş kapanmaz; 'fulfil' aşamasına geçer.
--      Seçim, ilk adımın talep eden tarafındaki onayıdır. Seçilen esnafa yeni bir bağlantı açılır
--      (kapsam 'match_step'); bağlantıyı esnafa talep eden kendi eliyle iletir (L3 kullanıcı eylemi).
--   2. Adımlar sözlükteki sırayla ilerler. Her adımın `confirm` alanı kimin onaylayacağını söyler:
--      self (talep eden), counterpart (esnaf), both (ikisi). Bir adım tamamlanmadan sonrakine geçilmez.
--      Talep eden core.step_confirm ile, esnaf bağlantısından core.step_link_confirm ile onaylar.
--   3. Son adım tamamlanınca iş 'quote_selected' sonucuyla kapanır; sonuç bu kez iki tarafın
--      onayıdır (declared_by = both) ve onaylanan adımları taşır (Anayasa 7.10 başarılı eşleşme).
--   Esnaf ilk adımı onaylamadan önce reddedebilir; talep eden de eşleşmeyi bırakabilir. İkisinde de iş
--   teklif aşamasına döner, diğer teklifler yerinde durur.
--
-- Adım kaydı yalnız eklenen olaylardır ('step_confirmed'); durum olaylardan türetilir. Adımların listesi
-- seçim anında işe kopyalanır (constraints.match.steps): sözlük sonradan değişse de süren iş değişmez.
-- Kod sektör ya da işlem bilmez: halı yıkama (teslim al → yıka → geri getir) yalnız `after` kaydıdır.
--
-- Çalıştırma (depo klasöründen, 031'den sonra; tekrar çalıştırılabilir). 031 de `after` alanını tanımak
-- için güncellendi; sunucuda önce 031, sonra 035 çalıştırılır:
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/031_actions.sql
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/035_match_steps.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Adımların durumu: her adım için kimin onayladığı ve adımın tamam olup olmadığı (sırayla).
CREATE OR REPLACE FUNCTION core.match_state(p_intent uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int   core.intents;
  v_steps jsonb;
  v_s     jsonb;
  v_out   jsonb := '[]'::jsonb;
  v_req   boolean;
  v_prv   boolean;
  v_need  text;
  v_done  boolean;
  v_cur   text;
  v_open  boolean := true;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent;
  v_steps := v_int.constraints #> '{match,steps}';
  IF v_steps IS NULL THEN
    RETURN NULL;
  END IF;
  FOR v_s IN SELECT s FROM jsonb_array_elements(v_steps) s LOOP
    SELECT bool_or(e.payload ->> 'side' = 'requester'), bool_or(e.payload ->> 'side' = 'provider')
      INTO v_req, v_prv
      FROM core.events e
     WHERE e.owner_id = v_int.owner_id AND e.intent_id = p_intent AND e.kind = 'step_confirmed'
       AND e.payload ->> 'match_id' = v_int.constraints #>> '{match,id}'
       AND e.payload ->> 'step' = v_s ->> 'id';
    v_req := coalesce(v_req, false);
    v_prv := coalesce(v_prv, false);
    v_need := v_s ->> 'confirm';
    v_done := CASE v_need WHEN 'self' THEN v_req WHEN 'counterpart' THEN v_prv ELSE v_req AND v_prv END;
    IF NOT v_done AND v_open THEN
      v_cur := v_s ->> 'id';
      v_open := false;
    END IF;
    v_out := v_out || jsonb_build_object('id', v_s ->> 'id', 'label', v_s ->> 'label', 'confirm', v_need,
                                         'requester', v_req, 'provider', v_prv, 'done', v_done);
  END LOOP;
  RETURN jsonb_build_object('steps', v_out, 'current', v_cur, 'complete', v_cur IS NULL);
END $$;

-- İç yardımcı (yalnız bu dosyadaki fonksiyonlar çağırır): bir tarafın onayını yazar, son adımsa işi kapatır.
CREATE OR REPLACE FUNCTION core.step_apply(p_intent uuid, p_step text, p_side text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int    core.intents;
  v_st     jsonb;
  v_cur    jsonb;
  v_need   text;
  v_out    core.nodes;
  v_result jsonb;
BEGIN
  IF p_side NOT IN ('requester', 'provider') THEN
    RAISE EXCEPTION 'adim: gecersiz taraf' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent FOR UPDATE;
  IF NOT FOUND OR v_int.phase IS DISTINCT FROM 'fulfil'
     OR v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  v_st := core.match_state(p_intent);
  IF v_st ->> 'current' IS DISTINCT FROM p_step THEN
    RAISE EXCEPTION 'adim: sirasi degil' USING ERRCODE = '55000';
  END IF;
  SELECT s INTO v_cur FROM jsonb_array_elements(v_st -> 'steps') s WHERE s ->> 'id' = p_step;
  v_need := v_cur ->> 'confirm';
  IF (p_side = 'requester' AND v_need = 'counterpart') OR (p_side = 'provider' AND v_need = 'self') THEN
    RAISE EXCEPTION 'adim: bu taraf onaylamaz' USING ERRCODE = '42501';
  END IF;
  IF (v_cur ->> p_side)::boolean THEN
    RETURN v_st;  -- zaten onaylamış; tekrar yazılmaz
  END IF;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_int.owner_id, p_intent, CASE p_side WHEN 'provider' THEN 'provider' ELSE 'user' END,
          CASE p_side WHEN 'provider' THEN 'magic_link' ELSE 'app' END,
          CASE p_side WHEN 'provider' THEN 'inbound' ELSE 'internal' END, 'step_confirmed',
          jsonb_build_object('match_id', v_int.constraints #>> '{match,id}', 'step', p_step, 'side', p_side));
  IF p_side = 'provider' THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (v_int.owner_id, p_intent, 'notify_owner', jsonb_build_object('step', p_step));
  END IF;

  v_st := core.match_state(p_intent);
  IF NOT (v_st ->> 'complete')::boolean THEN
    RETURN v_st;
  END IF;

  -- Son adım: iş iki tarafın onayıyla sonuçlanır.
  SELECT * INTO v_out FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'outcome' AND name = 'quote_selected' AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sonuc turu bilinmiyor: quote_selected' USING ERRCODE = '22023';
  END IF;
  v_result := jsonb_strip_nulls(jsonb_build_object(
    'outcome', v_out.name,
    'label', v_out.attributes ->> 'label',
    'matched', (v_out.attributes ->> 'matched')::boolean,
    'on_platform', (v_out.attributes ->> 'on_platform')::boolean,
    'declared_by', CASE WHEN EXISTS (SELECT 1 FROM jsonb_array_elements(v_st -> 'steps') s
                                      WHERE s ->> 'confirm' IN ('counterpart', 'both'))
                        THEN 'both' ELSE 'requester' END,
    'quote', v_int.constraints #> '{match,quote}',
    'steps', (SELECT jsonb_agg(s ->> 'id') FROM jsonb_array_elements(v_st -> 'steps') s),
    'at', now()));
  UPDATE core.intents
     SET state = v_out.attributes ->> 'state', phase = 'done', result = v_result
   WHERE id = p_intent;
  -- Açık teklif bağlantıları kapanır; eşleşme bağlantısı yalnız "tamamlandı" bilgisini gösterir.
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_int.owner_id AND intent_id = p_intent AND token_type = 'magic_link'
     AND used_at IS NULL AND revoked_at IS NULL AND NOT ('match_step' = ANY (scopes));
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_int.owner_id, p_intent, 'system', 'app', 'internal', 'intent_closed',
          jsonb_strip_nulls(jsonb_build_object(
            'outcome', v_out.name, 'state', v_out.attributes ->> 'state', 'matched', true,
            'on_platform', (v_out.attributes ->> 'on_platform')::boolean, 'declared_by', v_result ->> 'declared_by',
            'quote_event_id', v_int.constraints #>> '{match,quote,event_id}', 'kind', v_int.kind)));
  RETURN v_st || jsonb_build_object('closed', true, 'result', v_result);
END $$;

-- Talep eden: teklifi seçer. İş kapanmaz, 'fulfil' aşamasına geçer; esnafa yeni bağlantı açılır.
-- p_token_hash: uygulamanın ürettiği bağlantı token'ının SHA-256 özeti (token yalnız bir kez kullanıcıya döner).
CREATE OR REPLACE FUNCTION core.match_select(p_intent uuid, p_quote_event uuid, p_ack boolean,
                                             p_token_hash bytea, p_ttl interval DEFAULT interval '30 days')
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_int   core.intents;
  v_act   core.nodes;
  v_ev    core.events;
  v_tok   core.auth_tokens;
  v_quote jsonb;
  v_price numeric;
  v_first jsonb;
  v_mid   uuid := uuidv7();
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF octet_length(p_token_hash) IS DISTINCT FROM 32 OR p_ttl NOT BETWEEN interval '1 day' AND interval '90 days' THEN
    RAISE EXCEPTION 'eslesme: gecersiz baglanti' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = v_me FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'is zaten kapanmis' USING ERRCODE = '55000';
  END IF;
  IF v_int.phase = 'fulfil' THEN
    RAISE EXCEPTION 'eslesme: zaten var' USING ERRCODE = '55000';
  END IF;
  SELECT * INTO v_act FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'action' AND status = 'active'
     AND name = coalesce(v_int.constraints ->> 'route', v_int.kind);
  IF NOT FOUND OR v_act.attributes -> 'after' IS NULL THEN
    RAISE EXCEPTION 'eslesme: bu islemde adim yok' USING ERRCODE = '55000';
  END IF;
  SELECT * INTO v_ev FROM core.events
   WHERE id = p_quote_event AND owner_id = v_me AND intent_id = p_intent AND kind = 'quote_submitted';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sonuc: teklif bu ise ait degil' USING ERRCODE = '22023';
  END IF;
  -- Doğrulanmamış teklif: kullanıcı uyarıyı açıkça onaylamadan seçilemez (Anayasa 14.4).
  IF NOT v_ev.verified AND p_ack IS NOT TRUE THEN
    RAISE EXCEPTION 'sonuc: dogrulanmamis teklif icin uyari onayi gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_tok FROM core.auth_tokens WHERE owner_id = v_me AND id::text = v_ev.external_ref_id;
  v_price := CASE WHEN jsonb_typeof(v_ev.payload #> '{answers,price,value}') = 'number'
                  THEN (v_ev.payload #>> '{answers,price,value}')::numeric END;
  SELECT jsonb_strip_nulls(jsonb_build_object(
           'event_id', v_ev.id, 'provider_node_id', n.id, 'provider', n.name, 'price', v_price,
           'currency', 'TRY', 'price_source', 'provider_quote', 'verified', v_ev.verified,
           'when', v_ev.payload #>> '{answers,when,value}', 'received_at', v_ev.created_at))
    INTO v_quote
    FROM (SELECT 1) one
    LEFT JOIN core.nodes n ON n.owner_id = v_me AND n.id = (v_tok.meta ->> 'provider_node_id')::uuid;

  UPDATE core.intents
     SET phase = 'fulfil', state = 'awaiting_external',
         constraints = constraints || jsonb_build_object('match', jsonb_build_object(
           'id', v_mid, 'quote', v_quote, 'steps', v_act.attributes -> 'after', 'at', now()))
   WHERE id = p_intent;

  -- Esnafın adım bağlantısı: ilk teklif bağlantısı tek kullanımlıktı; bu yenisi yalnız adım onayı içindir.
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_me AND intent_id = p_intent AND 'match_step' = ANY (scopes) AND revoked_at IS NULL;
  INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
  VALUES (v_me, p_intent, p_token_hash, 'magic_link', ARRAY['match_step'],
          jsonb_build_object('match_id', v_mid, 'provider_node_id', v_quote ->> 'provider_node_id',
                             'shared_text', v_tok.meta #>> '{card,subtitle}',
                             'title', v_tok.meta #>> '{card,title}'),
          now() + p_ttl);

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, p_intent, 'user', 'app', 'internal', 'match_selected',
          jsonb_build_object('match_id', v_mid, 'quote_event_id', v_ev.id, 'kind', v_int.kind));

  -- Seçim, ilk adımın talep eden tarafındaki onayıdır.
  v_first := v_act.attributes #> '{after,0}';
  IF v_first ->> 'confirm' IN ('self', 'both') THEN
    RETURN core.step_apply(p_intent, v_first ->> 'id', 'requester');
  END IF;
  RETURN core.match_state(p_intent);
END $$;

-- Talep eden: süren eşleşmenin adımları (yalnız kendi işi).
CREATE OR REPLACE FUNCTION core.match_view(p_intent uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF core.current_owner() IS NULL OR NOT EXISTS (
       SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = core.current_owner()) THEN
    RETURN NULL;
  END IF;
  RETURN core.match_state(p_intent);
END $$;

-- Talep eden: kendi sırası gelen adımı onaylar.
CREATE OR REPLACE FUNCTION core.step_confirm(p_intent uuid, p_step text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF core.current_owner() IS NULL OR NOT EXISTS (
       SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = core.current_owner()) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  RETURN core.step_apply(p_intent, p_step, 'requester');
END $$;

-- Eşleşmeyi bırak (talep eden) ya da reddet (esnaf, ilk adımı onaylamadan önce): iş teklif aşamasına döner.
CREATE OR REPLACE FUNCTION core.match_release(p_intent uuid, p_side text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int core.intents;
  v_st  jsonb;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent FOR UPDATE;
  IF NOT FOUND OR v_int.phase IS DISTINCT FROM 'fulfil'
     OR v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  v_st := core.match_state(p_intent);
  IF p_side = 'provider' AND (v_st #>> '{steps,0,provider}')::boolean THEN
    RAISE EXCEPTION 'adim: onaylanan eslesme reddedilemez' USING ERRCODE = '55000';
  END IF;
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_int.owner_id AND intent_id = p_intent AND 'match_step' = ANY (scopes) AND revoked_at IS NULL;
  UPDATE core.intents
     SET phase = 'awaiting_quotes', state = 'awaiting_external', constraints = constraints - 'match'
   WHERE id = p_intent;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_int.owner_id, p_intent, CASE p_side WHEN 'provider' THEN 'provider' ELSE 'user' END,
          CASE p_side WHEN 'provider' THEN 'magic_link' ELSE 'app' END,
          CASE p_side WHEN 'provider' THEN 'inbound' ELSE 'internal' END,
          CASE p_side WHEN 'provider' THEN 'match_declined' ELSE 'match_released' END,
          jsonb_build_object('match_id', v_int.constraints #>> '{match,id}'));
  IF p_side = 'provider' THEN
    INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
    VALUES (v_int.owner_id, p_intent, 'notify_owner', jsonb_build_object('declined', true));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION core.match_leave(p_intent uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF core.current_owner() IS NULL OR NOT EXISTS (
       SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = core.current_owner()) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.match_release(p_intent, 'requester');
END $$;

-- Talep eden: esnafın adım bağlantısını yeniler (bağlantı yalnız özetiyle saklandığından eskisi gösterilemez).
CREATE OR REPLACE FUNCTION core.match_relink(p_intent uuid, p_token_hash bytea, p_ttl interval DEFAULT interval '30 days')
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_int core.intents;
  v_old core.auth_tokens;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND OR v_int.phase IS DISTINCT FROM 'fulfil'
     OR v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'adim: is bu asamada degil' USING ERRCODE = '55000';
  END IF;
  IF octet_length(p_token_hash) IS DISTINCT FROM 32 OR p_ttl NOT BETWEEN interval '1 day' AND interval '90 days' THEN
    RAISE EXCEPTION 'eslesme: gecersiz baglanti' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_old FROM core.auth_tokens
   WHERE owner_id = v_int.owner_id AND intent_id = p_intent AND 'match_step' = ANY (scopes)
     AND meta ->> 'match_id' = v_int.constraints #>> '{match,id}'
   ORDER BY created_at DESC LIMIT 1;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'eslesme: baglanti yok' USING ERRCODE = 'P0002';
  END IF;
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_int.owner_id AND intent_id = p_intent AND 'match_step' = ANY (scopes) AND revoked_at IS NULL;
  INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
  VALUES (v_int.owner_id, p_intent, p_token_hash, 'magic_link', ARRAY['match_step'], v_old.meta, now() + p_ttl);
END $$;

-- Esnaf bağlantısı: token geçerli ve bu işin süren eşleşmesine aitse işin kimliği döner.
CREATE OR REPLACE FUNCTION core.match_token(p_token text) RETURNS core.auth_tokens
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t core.auth_tokens;
BEGIN
  SELECT * INTO t FROM core.auth_tokens
   WHERE token_hash = sha256(convert_to(p_token, 'UTF8')) AND token_type = 'magic_link'
     AND 'match_step' = ANY (scopes) AND revoked_at IS NULL AND expires_at > now();
  IF NOT FOUND THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
  END IF;
  RETURN t;
END $$;

-- Esnafın gördüğü: paylaşılan metin, kendi teklifi ve adımlar. Talep edenin kimliği yok.
CREATE OR REPLACE FUNCTION core.step_link_peek(p_token text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t     core.auth_tokens := core.match_token(p_token);
  v_int core.intents;
  v_st  jsonb;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = t.intent_id;
  IF v_int.state = 'closed' AND v_int.result ->> 'outcome' = 'quote_selected'
     AND v_int.result #>> '{quote,provider_node_id}' = t.meta ->> 'provider_node_id' THEN
    RETURN jsonb_build_object('title', t.meta ->> 'title', 'shared_text', t.meta ->> 'shared_text',
                              'quote', v_int.result -> 'quote', 'closed', true);
  END IF;
  IF v_int.phase IS DISTINCT FROM 'fulfil' OR v_int.constraints #>> '{match,id}' IS DISTINCT FROM t.meta ->> 'match_id'
     OR v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
  END IF;
  v_st := core.match_state(t.intent_id);
  RETURN v_st || jsonb_build_object('title', t.meta ->> 'title', 'shared_text', t.meta ->> 'shared_text',
                                    'quote', v_int.constraints #> '{match,quote}', 'closed', false,
                                    'can_decline', NOT coalesce((v_st #>> '{steps,0,provider}')::boolean, false));
END $$;

-- Esnaf: adımı onaylar ya da (ilk adım onaylanmadan) eşleşmeyi reddeder.
CREATE OR REPLACE FUNCTION core.step_link_confirm(p_token text, p_step text, p_decision text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  t     core.auth_tokens := core.match_token(p_token);
  v_int core.intents;
BEGIN
  SELECT * INTO v_int FROM core.intents WHERE id = t.intent_id;
  IF v_int.phase IS DISTINCT FROM 'fulfil' OR v_int.constraints #>> '{match,id}' IS DISTINCT FROM t.meta ->> 'match_id' THEN
    RAISE EXCEPTION 'gecersiz baglanti' USING ERRCODE = '28000';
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

REVOKE ALL ON FUNCTION core.match_state(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.step_apply(uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_select(uuid, uuid, boolean, bytea, interval) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.step_confirm(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_release(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_leave(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_relink(uuid, bytea, interval) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_token(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.match_view(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.step_link_peek(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.step_link_confirm(text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.match_select(uuid, uuid, boolean, bytea, interval) TO n3_app;
GRANT EXECUTE ON FUNCTION core.step_confirm(uuid, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.match_view(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.match_leave(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.match_relink(uuid, bytea, interval) TO n3_app;
GRANT EXECUTE ON FUNCTION core.step_link_peek(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.step_link_confirm(text, text, text) TO n3_app;

COMMIT;
