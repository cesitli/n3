-- =============================================================================
-- 048 — Kurumun vekili sayfada kendisi cevaplar (tüzel kişilik 6. aşamanın devamı; Anayasa 13.14(e) istisnası,
-- v1.7).
--
-- Yönetme yetkili üye vekile "Sayfada soruları kendisi cevaplar" işini (sözlükte `sayfada_cevap`, L2) verirse,
-- kurumun herkese açık işletme sayfasında "Vekile sor" kutusu görünür. Ziyaretçi bir konu seçer (fiyatlar,
-- saatler, yer, randevu, sipariş) ya da kısa bir soru yazar; vekil yalnız sayfada zaten yayımlı bilgiyle
-- (işletmenin yazdığı hizmet ve fiyat, saatler, il/ilçe, sayfadaki randevu/sipariş yolu) cevap verir. Cevabı
-- kural yazar, model çağrılmaz (Anayasa 16.1, 17.1). Para, hukuk, sağlık ya da pazarlık geçerse vekil konuşmaz,
-- mesaj bırakmaya yönlendirir. Söz vermez, onaylamaz, numara istemez; ziyaretçi yapay zekâyla konuştuğunu görür.
--
-- Kayıt: her cevap kurumun olaylarına vekilin kimliğiyle düşer (`agent_page_answer`, actor_kind 'agent'):
-- hangi sayfa, hangi konu, cevaplandı mı yönlendirildi mi. Ziyaretçinin kimliği ve yazdığı soru saklanmaz.
-- Kurum başına günlük cevap sınırı vardır (kötüye kullanım; aşılınca kutu "mesaj bırakın" der).
--
-- 046'yı yeniden çalıştırır (sözlükteki yeni iş ve konu kelimeleri yüklenir); 047'den sonra. Tekrar
-- çalıştırılabilir.
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/048_agent_page.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 046_org_agent.sql

-- Sayfanın vekili: yayındaki herkese açık kaydın sahibinin vekili açık ve sayfada cevap işi varsa bir satır.
-- Ziyaretçi bağlamında çağrılır (sahip bağlamı yok); yalnız vekilin adı ve sözlük döner.
CREATE OR REPLACE FUNCTION core.agent_page(p_listing uuid)
RETURNS TABLE (agent_id uuid, name text, risks jsonb, signals jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
  v_ag    core.nodes;
BEGIN
  SELECT n.owner_id INTO v_owner FROM core.nodes n
   WHERE n.id = p_listing AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
     AND (n.attributes ->> 'expires_at')::timestamptz > now();
  IF v_owner IS NULL THEN
    RETURN;
  END IF;
  v_ag := core.agent_get(v_owner);
  IF v_ag.id IS NULL OR coalesce((v_ag.attributes ->> 'paused')::boolean, false)
     OR NOT 'sayfada_cevap' = ANY (core.agent_skills_of(v_ag)) THEN
    RETURN;
  END IF;
  RETURN QUERY SELECT v_ag.id, v_ag.name,
    coalesce((SELECT jsonb_object_agg(r.name, jsonb_build_object('label', r.attributes ->> 'label', 'words', r.attributes -> 'words'))
                FROM core.nodes r WHERE r.owner_id IS NULL AND r.kind = 'agent_risk' AND r.status = 'active'), '{}'::jsonb),
    coalesce((SELECT jsonb_object_agg(r.name, jsonb_build_object('label', r.attributes ->> 'label', 'words', r.attributes -> 'words'))
                FROM core.nodes r WHERE r.owner_id IS NULL AND r.kind = 'agent_signal' AND r.status = 'active'), '{}'::jsonb);
END $$;

-- Sayfadaki cevabın kaydı (vekilin işi). Ziyaretçinin sorusu ve kimliği yazılmaz. Günlük sınır aşıldıysa false.
CREATE OR REPLACE FUNCTION core.agent_page_log(p_listing uuid, p_topic text, p_outcome text, p_cap int DEFAULT 2000)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ag    record;
  v_owner uuid;
  v_n     int;
BEGIN
  IF p_topic NOT IN ('price', 'hours', 'where', 'booking', 'order', 'item', 'other')
     OR p_outcome NOT IN ('answered', 'redirect', 'unknown') OR p_cap NOT BETWEEN 1 AND 100000 THEN
    RAISE EXCEPTION 'sayfa cevabi gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_ag FROM core.agent_page(p_listing);
  IF v_ag.agent_id IS NULL THEN
    RAISE EXCEPTION 'bu sayfada vekil yok' USING ERRCODE = 'P0002';
  END IF;
  SELECT owner_id INTO v_owner FROM core.nodes WHERE id = v_ag.agent_id;
  PERFORM pg_advisory_xact_lock(hashtext('agent_page:' || v_owner::text));
  SELECT count(*) INTO v_n FROM core.events
   WHERE owner_id = v_owner AND created_at >= date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'
     AND kind = 'agent_page_answer';
  IF v_n >= p_cap THEN
    RETURN false;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_owner, 'agent', v_ag.agent_id, 'agent', 'outbound', 'agent_page_answer',
          jsonb_build_object('listing', p_listing, 'topic', p_topic, 'outcome', p_outcome,
                             'mandate', (SELECT attributes ->> 'mandate_id' FROM core.nodes WHERE id = v_ag.agent_id)));
  RETURN true;
END $$;

-- Kurum üyesine son 7 günün özeti: konu ve sonuç başına sayı.
CREATE OR REPLACE FUNCTION core.agent_page_stats() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.agent_org(false);
BEGIN
  RETURN coalesce((
    SELECT jsonb_agg(jsonb_build_object('topic', topic, 'outcome', outcome, 'n', n) ORDER BY n DESC)
      FROM (SELECT payload ->> 'topic' AS topic, payload ->> 'outcome' AS outcome, count(*) AS n
              FROM core.events
             WHERE owner_id = v_org AND kind = 'agent_page_answer' AND created_at > now() - interval '7 days'
             GROUP BY 1, 2) s), '[]'::jsonb);
END $$;

REVOKE ALL ON FUNCTION core.agent_page(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_page_log(uuid, text, text, int) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_page_stats() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.agent_page(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_page_log(uuid, text, text, int) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_page_stats() TO n3_app;
