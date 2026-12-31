-- =============================================================================
-- 030 — Sonuç: her iş bir sonuçla kapanır (çekirdek denklem: ... × İşlem = Sonuç).
--
-- Bugüne kadar işler yalnız "kapat" (cancelled) ile bitiyordu; intents.result hiç yazılmıyordu.
-- Bu migration iki şey ekler:
--
--   1. Sonuç türleri sözlüğü, veride (Anayasa 1.2): sahipsiz `outcome` düğümleri.
--        attributes = {label, state ('closed' | 'cancelled'), matched, on_platform, needs (null | 'quote'), order}
--      matched    : kullanıcının beyanına göre bir eşleşme / anlaşma oldu mu (ücret DOĞURMAZ; Anayasa 7.10
--                   çift taraflı doğrulama ister, bu yalnız tek tarafın beyanıdır).
--      on_platform: anlaşma platformdaki bir kayıt (teklif, ilan) üzerinden mi oldu.
--      needs      : 'quote' ise sonuç, bu işe gelmiş bir teklifi göstermek zorundadır.
--      Yeni sonuç türü kod değişikliği istemez: düğüm eklenir (tohum aşağıda, tekrar çalıştırılabilir).
--
--   2. core.close_intent(intent, outcome, detail): işi sonuçla kapatan TEK yol.
--      - Sonuç türü sözlükte etkin olmalı; iş kapanmamış olmalı.
--      - 'quote' isteyen sonuçta teklifin kendisini çekirdek okur (detail.quote_event_id): esnaf, tutar,
--        doğrulanmış mı. Tutar esnafın beyanıdır (Anayasa 17.1 a); istemciden gelen tutar kullanılmaz.
--      - Doğrulanmamış teklif ancak kullanıcı uyarıyı açıkça onaylarsa seçilir (detail.ack_unverified,
--        Anayasa 14.4).
--      - intents.state + result + phase yazılır, açık teklif bağlantıları iptal edilir, olay günlüğüne
--        `intent_closed` düşer. Model bu fonksiyonu çağıramaz; yalnız kullanıcının kart cevabı çağırır.
--
-- SECURITY INVOKER: RLS geçerlidir, kullanıcı yalnız kendi işini kapatır.
--
-- Çalıştırma (depo klasöründen, 001'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/030_outcomes.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Sözlük kaydının biçimi.
CREATE OR REPLACE FUNCTION core.outcome_check(p_key text, p_attrs jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF coalesce(p_key, '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN
    RAISE EXCEPTION 'sonuc: anahtar a-z0-9_ olmali: %', p_key USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_attrs) IS DISTINCT FROM 'object' OR pg_column_size(p_attrs) > 4096
     OR length(btrim(coalesce(p_attrs ->> 'label', ''))) NOT BETWEEN 1 AND 60
     OR coalesce(p_attrs ->> 'state', '') NOT IN ('closed', 'cancelled')
     OR jsonb_typeof(p_attrs -> 'matched') IS DISTINCT FROM 'boolean'
     OR jsonb_typeof(p_attrs -> 'on_platform') IS DISTINCT FROM 'boolean'
     OR (p_attrs ? 'needs' AND jsonb_typeof(p_attrs -> 'needs') <> 'null' AND p_attrs ->> 'needs' <> 'quote')
     OR jsonb_typeof(p_attrs -> 'order') IS DISTINCT FROM 'number'
     OR (p_attrs ->> 'state' = 'cancelled' AND (p_attrs ->> 'matched')::boolean)
     OR core.has_hidden_chars(p_attrs::text) THEN
    RAISE EXCEPTION 'sonuc: % nitelikleri gecersiz (label, state, matched, on_platform, needs, order)', p_key
      USING ERRCODE = '22023';
  END IF;
END $$;

-- Işi sonuçla kapatır. Dönüş: yazılan sonuç (intents.result).
CREATE OR REPLACE FUNCTION core.close_intent(p_intent uuid, p_outcome text, p_detail jsonb DEFAULT '{}'::jsonb)
RETURNS jsonb
LANGUAGE plpgsql SECURITY INVOKER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_int    core.intents;
  v_out    core.nodes;
  v_quote  jsonb;
  v_ev     core.events;
  v_result jsonb;
  v_price  numeric;
  v_detail jsonb := coalesce(p_detail, '{}'::jsonb);
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF jsonb_typeof(v_detail) <> 'object' THEN
    RAISE EXCEPTION 'sonuc: detay nesne olmali' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_int FROM core.intents WHERE id = p_intent AND owner_id = v_me FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_int.state IN ('closed', 'failed', 'expired', 'cancelled') THEN
    RAISE EXCEPTION 'is zaten kapanmis' USING ERRCODE = '55000';
  END IF;
  SELECT * INTO v_out FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'outcome' AND name = p_outcome AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sonuc turu bilinmiyor: %', p_outcome USING ERRCODE = '22023';
  END IF;

  IF v_out.attributes ->> 'needs' = 'quote' THEN
    IF coalesce(v_detail ->> 'quote_event_id', '') !~ '^[0-9a-fA-F-]{36}$' THEN
      RAISE EXCEPTION 'sonuc: teklif secilmeli' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_ev FROM core.events
     WHERE id = (v_detail ->> 'quote_event_id')::uuid AND owner_id = v_me
       AND intent_id = p_intent AND kind = 'quote_submitted';
    IF NOT FOUND THEN
      RAISE EXCEPTION 'sonuc: teklif bu ise ait degil' USING ERRCODE = '22023';
    END IF;
    -- Doğrulanmamış teklif: kullanıcı uyarıyı açıkça onaylamadan seçilemez (Anayasa 14.4).
    IF NOT v_ev.verified AND coalesce((v_detail ->> 'ack_unverified')::boolean, false) IS NOT TRUE THEN
      RAISE EXCEPTION 'sonuc: dogrulanmamis teklif icin uyari onayi gerekli' USING ERRCODE = '22023';
    END IF;
    v_price := CASE WHEN jsonb_typeof(v_ev.payload #> '{answers,price,value}') = 'number'
                    THEN (v_ev.payload #>> '{answers,price,value}')::numeric END;
    SELECT jsonb_build_object(
             'event_id', v_ev.id,
             'provider_node_id', n.id,
             'provider', n.name,
             'price', v_price,
             'currency', 'TRY',
             'price_source', 'provider_quote',
             'verified', v_ev.verified,
             'received_at', v_ev.created_at)
      INTO v_quote
      FROM (SELECT 1) one
      LEFT JOIN core.auth_tokens t ON t.owner_id = v_me AND t.id::text = v_ev.external_ref_id
      LEFT JOIN core.nodes n ON n.owner_id = v_me AND n.id = (t.meta ->> 'provider_node_id')::uuid;
  END IF;

  v_result := jsonb_strip_nulls(jsonb_build_object(
    'outcome', v_out.name,
    'label', v_out.attributes ->> 'label',
    'matched', (v_out.attributes ->> 'matched')::boolean,
    'on_platform', (v_out.attributes ->> 'on_platform')::boolean,
    'declared_by', 'requester',          -- tek tarafın beyanı; çift taraflı doğrulama değildir (7.10)
    'quote', v_quote,
    'at', now()));

  UPDATE core.intents
     SET state = v_out.attributes ->> 'state', phase = 'done', result = v_result
   WHERE id = p_intent;

  -- Açık teklif bağlantıları artık kullanılamaz.
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_me AND intent_id = p_intent AND token_type = 'magic_link'
     AND used_at IS NULL AND revoked_at IS NULL;

  INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, p_intent, 'user', 'app', 'internal', 'intent_closed',
          jsonb_strip_nulls(jsonb_build_object(
            'outcome', v_out.name, 'state', v_out.attributes ->> 'state',
            'matched', (v_out.attributes ->> 'matched')::boolean,
            'on_platform', (v_out.attributes ->> 'on_platform')::boolean,
            'quote_event_id', v_quote ->> 'event_id', 'kind', v_int.kind)));
  RETURN v_result;
END $$;

REVOKE ALL ON FUNCTION core.outcome_check(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.close_intent(uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.close_intent(uuid, text, jsonb) TO n3_app;

-- Tohum: platformun sonuç sözlüğü. Değişen tanım güncellenir; yöneticinin arşivlediği yeniden açılmaz.
WITH seed(key, attrs) AS (VALUES
  ('quote_selected', '{"label":"Gelen bir teklifi seçtim","state":"closed","matched":true,"on_platform":true,"needs":"quote","order":10}'::jsonb),
  ('agreed_platform','{"label":"Platformdan biriyle anlaştım","state":"closed","matched":true,"on_platform":true,"order":20}'::jsonb),
  ('agreed_offline', '{"label":"Platform dışında hallettim","state":"closed","matched":true,"on_platform":false,"order":30}'::jsonb),
  ('plan_made',      '{"label":"Plan yapıldı","state":"closed","matched":false,"on_platform":true,"order":35}'::jsonb),
  ('prepared',       '{"label":"Hazırlandı","state":"closed","matched":false,"on_platform":true,"order":36}'::jsonb),
  ('need_met',       '{"label":"İhtiyaç karşılandı","state":"closed","matched":true,"on_platform":true,"order":37}'::jsonb),
  ('not_found',      '{"label":"Uygun kimse çıkmadı","state":"closed","matched":false,"on_platform":false,"order":40}'::jsonb),
  ('unsold',         '{"label":"Satılmadı","state":"closed","matched":false,"on_platform":false,"order":45}'::jsonb),
  ('no_bids',        '{"label":"Teklif gelmedi","state":"closed","matched":false,"on_platform":false,"order":46}'::jsonb),
  ('gave_up',        '{"label":"Vazgeçtim","state":"cancelled","matched":false,"on_platform":false,"order":90}'::jsonb)
), checked AS (
  SELECT key, attrs, core.outcome_check(key, attrs) FROM seed
), ins AS (
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  SELECT NULL, 'outcome', key, 'public', 'active', 'seed', attrs FROM checked
  ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE
     SET attributes = EXCLUDED.attributes
   WHERE core.nodes.status <> 'archived' AND core.nodes.attributes IS DISTINCT FROM EXCLUDED.attributes
  RETURNING 1)
SELECT count(*) AS sonuc_turu_yazildi FROM ins;

COMMIT;
