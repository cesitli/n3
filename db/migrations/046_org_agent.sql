-- =============================================================================
-- 046 — Kurumun AI vekili (tüzel kişilik 6. aşama; çekirdek denklemin "Aktör: AI" kısmı).
--
-- Tasarım: "Aktör türü ve tüzel kişilik: tasarım" belgesi, "AI aktör". Özet:
--   * Vekil, kurumun kendi aktörüdür: türü 'ai' olan bir `agent` düğümü (owner_id = kurum, attributes.delegate).
--     Kişi ve kurum gibi aynı çekirdek modelle çalışır: işi olaylara kendi kimliğiyle düşer
--     (actor_kind 'agent', actor_node_id = vekil). "Kim yaptı" izinde "vekil hazırladı, Ayşe gönderdi" görünür.
--   * Ne yapabileceğini yetki belgesi (`mandate`, 003) sınırlar: açık işlerin listesi (skills). Belge
--     değişmez; her değişiklik yeni sürümdür (supersedes_id), eskisi arşivlenir. Yetkiyi yalnız kurumun
--     yönetme yetkili üyesi verir; model yetki veremez.
--   * İşler veridedir: sahipsiz `agent_skill` düğümleri (gelenleri toplar, karar önerir, taslak yazar,
--     modelle yazar). Hassas konular (para, hukuk, sağlık) da veridedir: sahipsiz `agent_risk` düğümleri.
--     Tohum: db/seed/agent_skills.json. Kodda sektör yok: vekil üç ilkelin (tutma, ilerletme ve onay)
--     bekleyen işlerine ve "mesaj bırak" kayıtlarına bakar; hangi hizmet olduğu sayfanın verisidir.
--   * Vekil L0-L2 içinde kalır: okur, önerir, taslak yazar. Karşı tarafa giden her mesaj ve her onay/ret
--     (L3) kurum üyesinin dokunuşudur (Anayasa 3, 14e). Mesajı platform göndermez; üye kendi WhatsApp'ından
--     iletir. Gönderilen metin ve kimin gönderdiği kayda geçer (Anayasa 4.4).
--   * Pazarlık (047): kurum yetki belgesine her kalem için en düşük fiyatını yazar (floors). Pazarlık isteyen
--     mesajda (ifadeler sözlükte: `agent_signal` 'bargain') vekil çekirdek kuralıyla, sınırın altına inmeden cevap
--     taslağı yazar; fiyatı model yazmaz. Sınır yoksa işi üyeye bırakır.
--   * Taslak bir kez yazılır (iş başına tek taslak, `events` tekilleştirme anahtarıyla); model bir işe en
--     çok bir kez çağrılır.
--
-- Çalıştırma (depo klasöründen, 045'ten sonra; tekrar çalıştırılabilir, sözlük değişince yeniden çalıştırılır):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/046_org_agent.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set agent `cat db/seed/agent_skills.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Sözlük: vekilin işleri ve hassas konular
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.agent_seed(p_doc jsonb, OUT added integer, OUT updated integer, OUT archived integer)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ver  text := p_doc #>> '{source,version}';
  v_rows jsonb;
BEGIN
  IF coalesce(v_ver, '') = '' THEN
    RAISE EXCEPTION 'vekil sozlugu: kaynak surumu zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT jsonb_agg(r) INTO v_rows FROM (
    SELECT jsonb_build_object('kind', 'agent_skill', 'key', t.key, 'attrs', t.value || jsonb_build_object('source_version', v_ver)) AS r
      FROM jsonb_each(coalesce(p_doc -> 'skills', '{}')) t
    UNION ALL
    SELECT jsonb_build_object('kind', 'agent_risk', 'key', t.key, 'attrs', t.value || jsonb_build_object('source_version', v_ver))
      FROM jsonb_each(coalesce(p_doc -> 'risks', '{}')) t
    UNION ALL
    SELECT jsonb_build_object('kind', 'agent_signal', 'key', t.key, 'attrs', t.value || jsonb_build_object('source_version', v_ver))
      FROM jsonb_each(coalesce(p_doc -> 'signals', '{}')) t) q;
  IF v_rows IS NULL OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r WHERE r ->> 'kind' = 'agent_skill') THEN
    RAISE EXCEPTION 'vekil sozlugu: is listesi bos' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'key' !~ '^[a-z][a-z0-9_]{1,39}$'
                 OR length(btrim(coalesce(r #>> '{attrs,label}', ''))) NOT BETWEEN 1 AND 60
                 OR core.has_hidden_chars(r ->> 'attrs')
                 OR EXISTS (SELECT 1 FROM jsonb_each(r -> 'attrs') f
                             WHERE f.key IN ('default', 'model') AND jsonb_typeof(f.value) <> 'boolean')) THEN
    RAISE EXCEPTION 'vekil sozlugu: anahtar, ad ya da bayrak gecersiz' USING ERRCODE = '22023';
  END IF;
  -- İş seviyesi yalnız L0-L2: geri alınamaz eylem (L3) ve yasak (L4) vekile verilemez.
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' = 'agent_skill' AND coalesce(r #>> '{attrs,level}', '') NOT IN ('L0', 'L1', 'L2')) THEN
    RAISE EXCEPTION 'vekil sozlugu: is seviyesi L0, L1 ya da L2 olmali' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r, jsonb_array_elements_text(coalesce(r #> '{attrs,requires}', '[]')) p
              WHERE r ->> 'kind' = 'agent_skill'
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) s
                                 WHERE s ->> 'kind' = 'agent_skill' AND s ->> 'key' = p AND s ->> 'key' <> r ->> 'key')) THEN
    RAISE EXCEPTION 'vekil sozlugu: on kosul is belgede yok' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' IN ('agent_risk', 'agent_signal')
                AND (jsonb_typeof(r #> '{attrs,words}') IS DISTINCT FROM 'array'
                     OR jsonb_array_length(r #> '{attrs,words}') NOT BETWEEN 1 AND 200
                     OR EXISTS (SELECT 1 FROM jsonb_array_elements(r #> '{attrs,words}') w
                                 WHERE jsonb_typeof(w) <> 'string' OR length(w #>> '{}') NOT BETWEEN 2 AND 40
                                    OR (w #>> '{}') <> lower(w #>> '{}')))) THEN
    RAISE EXCEPTION 'vekil sozlugu: hassas kelimeler gecersiz' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.nodes n, jsonb_array_elements(v_rows) r
              WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key'
                AND n.source IS DISTINCT FROM 'seed') THEN
    RAISE EXCEPTION 'vekil sozlugu: anahtar baska bir kayitta kullaniliyor' USING ERRCODE = '23505';
  END IF;

  WITH ins AS (
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    SELECT NULL, r ->> 'kind', r ->> 'key', 'public', 'active', 'seed', r -> 'attrs'
      FROM jsonb_array_elements(v_rows) r
    ON CONFLICT (kind, name) WHERE owner_id IS NULL DO NOTHING
    RETURNING 1)
  SELECT count(*) INTO added FROM ins;
  WITH upd AS (
    UPDATE core.nodes n
       SET attributes = r -> 'attrs',
           status = CASE WHEN n.attributes ? 'dropped_in' THEN 'active' ELSE n.status END
      FROM jsonb_array_elements(v_rows) r
     WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key' AND n.source = 'seed'
       AND n.attributes IS DISTINCT FROM r -> 'attrs'
    RETURNING 1)
  SELECT count(*) INTO updated FROM upd;
  -- Listeden düşen arşivlenir; açık yetki belgelerindeki eski iş artık yetki vermez (agent_skills_of).
  WITH arc AS (
    UPDATE core.nodes n
       SET status = 'archived', attributes = n.attributes || jsonb_build_object('dropped_in', v_ver)
     WHERE n.owner_id IS NULL AND n.kind IN ('agent_skill', 'agent_risk', 'agent_signal') AND n.source = 'seed'
       AND NOT n.attributes ? 'dropped_in'
       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
                        WHERE r ->> 'kind' = n.kind AND r ->> 'key' = n.name)
    RETURNING 1)
  SELECT count(*) INTO archived FROM arc;
END $$;

-- ---------------------------------------------------------------------------
-- 2. Yetki belgesi: vekilin açık işleri (skills) ve hangi vekile ait olduğu (agent_id) eklenir.
--    003'teki kural aynen kalır: özel, değişmez, otomatik kabul yok, bilinmeyen alan yok.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.guard_node() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_card jsonb;
  v_keys text[];
BEGIN
  -- Doğrulama işaretini yalnız platform koyar/kaldırır.
  IF current_user <> 'n3_admin' AND (
       (TG_OP = 'INSERT' AND NEW.is_verified)
    OR (TG_OP = 'UPDATE' AND NEW.is_verified IS DISTINCT FROM OLD.is_verified)) THEN
    RAISE EXCEPTION 'is_verified yalniz platform tarafindan degistirilir'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.kind = 'agent' THEN
    -- Agent Card: attributes.card. A2A alanlarının küçük bir alt kümesi zorunlu.
    v_card := NEW.attributes -> 'card';
    IF NEW.owner_id IS NULL
       OR jsonb_typeof(v_card) IS DISTINCT FROM 'object'
       OR length(coalesce(v_card ->> 'name', '')) NOT BETWEEN 1 AND 100
       OR length(coalesce(v_card ->> 'description', '')) > 1000
       OR jsonb_typeof(v_card -> 'skills') IS DISTINCT FROM 'array'
       OR jsonb_array_length(v_card -> 'skills') NOT BETWEEN 1 AND 20
       OR pg_column_size(v_card) > 16384 THEN
      RAISE EXCEPTION 'gecersiz ajan karti' USING ERRCODE = '22023';
    END IF;
    IF core.has_hidden_chars(NEW.name) OR core.has_hidden_chars(v_card::text) THEN
      RAISE EXCEPTION 'ajan kartinda gorunmez karakter var' USING ERRCODE = '22023';
    END IF;
    IF coalesce(NEW.attributes ->> 'mode', 'native') NOT IN ('native', 'proxy') THEN
      RAISE EXCEPTION 'gecersiz ajan modu' USING ERRCODE = '22023';
    END IF;
  END IF;

  IF NEW.kind = 'mandate' THEN
    -- Yetki belgesi: özeldir, değişmez; yenisi `supersedes_id` ile eskisinin yerini alır.
    IF NEW.owner_id IS NULL OR NEW.visibility <> 'private' THEN
      RAISE EXCEPTION 'yetki belgesi ozel olmali' USING ERRCODE = '22023';
    END IF;
    IF NEW.attributes ? 'auto_accept' THEN
      RAISE EXCEPTION 'otomatik kabul yok: son karar her zaman insanda' USING ERRCODE = '22023';
    END IF;
    SELECT array_agg(k) INTO v_keys FROM jsonb_object_keys(NEW.attributes) k;
    IF NOT coalesce(v_keys, '{}') <@ ARRAY['price_min_try','price_max_try','max_rounds',
                                         'valid_until','share_fields','region','note',
                                         'skills','agent_id','floors'] THEN
      RAISE EXCEPTION 'yetki belgesinde bilinmeyen alan' USING ERRCODE = '22023';
    END IF;
    IF (NEW.attributes ? 'max_rounds' AND (jsonb_typeof(NEW.attributes -> 'max_rounds') <> 'number'
          OR (NEW.attributes ->> 'max_rounds')::numeric NOT BETWEEN 1 AND 10))
       OR (NEW.attributes ? 'share_fields' AND jsonb_typeof(NEW.attributes -> 'share_fields') <> 'array')
       OR (NEW.attributes ? 'price_min_try' AND jsonb_typeof(NEW.attributes -> 'price_min_try') <> 'number')
       OR (NEW.attributes ? 'price_max_try' AND jsonb_typeof(NEW.attributes -> 'price_max_try') <> 'number')
       OR (NEW.attributes ? 'skills' AND (jsonb_typeof(NEW.attributes -> 'skills') <> 'array'
             OR jsonb_array_length(NEW.attributes -> 'skills') > 20
             OR EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.attributes -> 'skills') s
                         WHERE jsonb_typeof(s) <> 'string' OR (s #>> '{}') !~ '^[a-z][a-z0-9_]{1,39}$')))
       OR (NEW.attributes ? 'floors' AND (jsonb_typeof(NEW.attributes -> 'floors') <> 'array'
             OR jsonb_array_length(NEW.attributes -> 'floors') > 200
             OR EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.attributes -> 'floors') f
                         WHERE jsonb_typeof(f) <> 'object'
                            OR NOT (SELECT array_agg(k) FROM jsonb_object_keys(f) k) <@ ARRAY['listing', 'item', 'min_try']
                            OR coalesce(f ->> 'listing', '') !~ '^[0-9a-f-]{36}$'
                            OR length(coalesce(f ->> 'item', '')) NOT BETWEEN 1 AND 80
                            OR jsonb_typeof(f -> 'min_try') IS DISTINCT FROM 'number'
                            OR (f ->> 'min_try')::numeric NOT BETWEEN 0 AND 1000000
                            OR (f ->> 'min_try')::numeric <> trunc((f ->> 'min_try')::numeric))))
       OR (NEW.attributes ? 'agent_id' AND (jsonb_typeof(NEW.attributes -> 'agent_id') <> 'string'
             OR (NEW.attributes ->> 'agent_id') !~ '^[0-9a-f-]{36}$')) THEN
      RAISE EXCEPTION 'gecersiz yetki belgesi' USING ERRCODE = '22023';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.attributes, NEW.name, NEW.visibility, NEW.supersedes_id, NEW.kind)
         IS DISTINCT FROM (OLD.attributes, OLD.name, OLD.visibility, OLD.supersedes_id, OLD.kind) THEN
      RAISE EXCEPTION 'yetki belgesi degistirilemez; yeni surum olusturun' USING ERRCODE = '22023';
    END IF;
  END IF;
  RETURN NEW;
END $$;

-- ---------------------------------------------------------------------------
-- 3. İç yardımcılar
-- ---------------------------------------------------------------------------
-- Kurum adına çalışan üye; p_manage ise yönetme yetkisi de gerekir. Döner: kurum kimliği.
CREATE OR REPLACE FUNCTION core.agent_org(p_manage boolean) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  IF p_manage AND NOT coalesce((v_a.def ->> 'manage')::boolean, false) THEN
    RAISE EXCEPTION 'vekili yonetme yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN v_a.org_id;
END $$;

-- Sahibin vekili (kurumun kendi AI aktörü). Yoksa boş satır.
CREATE OR REPLACE FUNCTION core.agent_get(p_owner uuid) RETURNS core.nodes
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT * FROM core.nodes
   WHERE owner_id = p_owner AND kind = 'agent' AND status = 'active'
     AND coalesce((attributes ->> 'delegate')::boolean, false)
     AND core.actor_type_of(kind, attributes) = 'ai'
   ORDER BY created_at LIMIT 1
$$;

-- Vekilin geçerli yetki belgesindeki işler (yalnız sözlükte hâlâ etkin olanlar).
CREATE OR REPLACE FUNCTION core.agent_skills_of(p_agent core.nodes) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(array_agg(s ORDER BY s), '{}')
    FROM core.nodes m, jsonb_array_elements_text(m.attributes -> 'skills') s
   WHERE m.id = (p_agent.attributes ->> 'mandate_id')::uuid AND m.owner_id = p_agent.owner_id
     AND m.kind = 'mandate' AND m.status = 'active'
     AND m.attributes ->> 'agent_id' = p_agent.id::text
     AND EXISTS (SELECT 1 FROM core.nodes k WHERE k.owner_id IS NULL AND k.kind = 'agent_skill'
                                              AND k.name = s AND k.status = 'active')
$$;

-- Vekilin geçerli yetki belgesindeki pazarlık sınırları ([{listing, item, min_try}]).
CREATE OR REPLACE FUNCTION core.agent_floors_of(p_agent core.nodes) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT m.attributes -> 'floors' FROM core.nodes m
                    WHERE m.id = (p_agent.attributes ->> 'mandate_id')::uuid AND m.owner_id = p_agent.owner_id
                      AND m.kind = 'mandate' AND m.status = 'active' AND m.attributes ->> 'agent_id' = p_agent.id::text),
                  '[]'::jsonb)
$$;

-- ---------------------------------------------------------------------------
-- 4. Vekili kur, değiştir, durdur (yalnız yönetme yetkili üyenin dokunuşu)
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS core.agent_save(text, text[], boolean);   -- 047 öncesi imza
CREATE OR REPLACE FUNCTION core.agent_save(p_name text, p_skills text[], p_active boolean,
                                           p_floors jsonb DEFAULT '[]'::jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org    uuid := core.agent_org(true);
  v_name   text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g'));
  v_skills text[];
  v_ag     core.nodes;
  v_old    uuid;
  v_man    uuid;
  v_card   jsonb;
  v_org_nm text;
  v_floors jsonb;
BEGIN
  IF length(v_name) NOT BETWEEN 2 AND 40 OR core.has_hidden_chars(v_name) THEN
    RAISE EXCEPTION 'vekil adi 2-40 karakter olmali' USING ERRCODE = '22023';
  END IF;
  SELECT coalesce(array_agg(DISTINCT s ORDER BY s), '{}') INTO v_skills FROM unnest(coalesce(p_skills, '{}')) s;
  IF cardinality(v_skills) = 0 THEN
    RAISE EXCEPTION 'vekile en az bir is ver' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(v_skills) s
              WHERE NOT EXISTS (SELECT 1 FROM core.nodes k WHERE k.owner_id IS NULL AND k.kind = 'agent_skill'
                                                         AND k.name = s AND k.status = 'active')) THEN
    RAISE EXCEPTION 'vekil isi gecersiz' USING ERRCODE = '22023';
  END IF;
  -- Ön koşul: "taslağı modelle yaz" ancak "taslak yaz" açıkken verilebilir.
  IF EXISTS (SELECT 1 FROM core.nodes k, jsonb_array_elements_text(coalesce(k.attributes -> 'requires', '[]')) r
              WHERE k.owner_id IS NULL AND k.kind = 'agent_skill' AND k.name = ANY (v_skills) AND NOT r = ANY (v_skills)) THEN
    RAISE EXCEPTION 'vekil isinin on kosulu acik degil' USING ERRCODE = '22023';
  END IF;

  -- Pazarlık sınırları: kurumun kendi sayfalarındaki kalemler; aynı kalem bir kez (sonuncusu). Kalemin adı ve
  -- sınırın liste fiyatını aşmaması uygulamada sayfanın kaydına karşı denetlenir.
  IF jsonb_typeof(coalesce(p_floors, '[]'::jsonb)) <> 'array' OR jsonb_array_length(coalesce(p_floors, '[]'::jsonb)) > 200
     OR core.has_hidden_chars(coalesce(p_floors, '[]'::jsonb)::text) THEN
    RAISE EXCEPTION 'pazarlik siniri gecersiz' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(p_floors, '[]'::jsonb)) f
              WHERE coalesce(f ->> 'listing', '') !~ '^[0-9a-f-]{36}$'
                 OR NOT EXISTS (SELECT 1 FROM core.nodes l WHERE l.id = (f ->> 'listing')::uuid AND l.owner_id = v_org
                                                             AND l.kind = 'listing')) THEN
    RAISE EXCEPTION 'pazarlik siniri gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('listing', x.listing, 'item', x.item, 'min_try', x.min_try)
                            ORDER BY x.listing, x.item), '[]'::jsonb)
    INTO v_floors
    FROM (SELECT DISTINCT ON (f ->> 'listing', f ->> 'item') f ->> 'listing' AS listing, f ->> 'item' AS item, f -> 'min_try' AS min_try
            FROM jsonb_array_elements(coalesce(p_floors, '[]'::jsonb)) WITH ORDINALITY AS a(f, n)
           ORDER BY f ->> 'listing', f ->> 'item', n DESC) x;

  SELECT name INTO v_org_nm FROM core.nodes WHERE id = v_org FOR UPDATE;   -- aynı anda iki kayıt: tek vekil
  v_ag := core.agent_get(v_org);
  SELECT jsonb_build_object(
           'name', v_name,
           'description', left(v_org_nm || ' adına çalışan yapay zekâ vekili. Taslak ve öneri hazırlar; gönderen ve onaylayan kurumun üyeleridir.', 1000),
           'skills', jsonb_agg(jsonb_build_object('id', k.name, 'name', k.attributes ->> 'label')
                               ORDER BY coalesce((k.attributes ->> 'order')::int, 99), k.name))
    INTO v_card
    FROM core.nodes k WHERE k.owner_id IS NULL AND k.kind = 'agent_skill' AND k.name = ANY (v_skills);

  IF v_ag.id IS NULL THEN
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (v_org, 'agent', v_name, 'private', 'active', 'user',
            jsonb_build_object('actor_type', 'ai', 'delegate', true, 'mode', 'native', 'card', v_card,
                               'paused', NOT coalesce(p_active, true)))
    RETURNING * INTO v_ag;
  END IF;
  v_old := (v_ag.attributes ->> 'mandate_id')::uuid;

  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, supersedes_id, attributes)
  VALUES (v_org, 'mandate', 'Vekil yetkisi', 'private', 'active', 'user', v_old,
          jsonb_build_object('skills', to_jsonb(v_skills), 'agent_id', v_ag.id::text, 'floors', v_floors))
  RETURNING id INTO v_man;
  IF v_old IS NOT NULL THEN
    UPDATE core.nodes SET status = 'archived' WHERE id = v_old AND owner_id = v_org AND kind = 'mandate';
  END IF;
  UPDATE core.nodes
     SET name = v_name,
         attributes = attributes || jsonb_build_object('card', v_card, 'mandate_id', v_man::text,
                                                       'paused', NOT coalesce(p_active, true))
   WHERE id = v_ag.id;

  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'agent_mandate_set',
          jsonb_build_object('agent', v_ag.id, 'mandate', v_man, 'skills', to_jsonb(v_skills),
                             'active', coalesce(p_active, true), 'floors', jsonb_array_length(v_floors)));
  RETURN v_ag.id;
END $$;

-- Kurum adına: vekil, açık işleri, yetki geçmişi ve son kullanımlar (kim neyi gönderdi).
CREATE OR REPLACE FUNCTION core.agent_view() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.agent_org(false);
  v_ag  core.nodes := core.agent_get(v_org);
BEGIN
  RETURN jsonb_build_object(
    'agent', CASE WHEN v_ag.id IS NOT NULL THEN jsonb_build_object(
               'id', v_ag.id, 'name', v_ag.name, 'type', core.actor_type_of(v_ag.kind, v_ag.attributes),
               'active', NOT coalesce((v_ag.attributes ->> 'paused')::boolean, false),
               'skills', to_jsonb(core.agent_skills_of(v_ag)), 'since', v_ag.created_at,
               'floors', core.agent_floors_of(v_ag)) END,
    'history', coalesce((
       SELECT jsonb_agg(jsonb_build_object('at', e.created_at, 'skills', e.payload -> 'skills',
                                           'active', e.payload -> 'active', 'by', core.agent_person_name(e.actor_node_id))
                        ORDER BY e.created_at DESC)
         FROM (SELECT * FROM core.events WHERE owner_id = v_org AND kind = 'agent_mandate_set'
                ORDER BY created_at DESC LIMIT 5) e), '[]'::jsonb),
    'log', coalesce((
       SELECT jsonb_agg(jsonb_build_object('at', e.created_at, 'action', e.payload ->> 'action',
                                           'item', e.payload -> 'item', 'edited', e.payload -> 'edited',
                                           'by', core.agent_person_name(e.actor_node_id))
                        ORDER BY e.created_at DESC)
         FROM (SELECT * FROM core.events WHERE owner_id = v_org AND kind = 'agent_draft_used'
                ORDER BY created_at DESC LIMIT 15) e), '[]'::jsonb));
END $$;

-- İşi yapan kişinin görünen adı (misafir adı gösterilmez).
CREATE OR REPLACE FUNCTION core.agent_person_name(p_person uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN name <> 'Misafir' THEN name END FROM core.nodes WHERE id = p_person AND kind = 'person'
$$;

-- Sahibin vekilinin durumu (gelenler ekranı için; kurum adına çalışan her üye).
DROP FUNCTION IF EXISTS core.agent_status();   -- dönüş sütunları değişti (047)
CREATE OR REPLACE FUNCTION core.agent_status()
RETURNS TABLE (agent_id uuid, name text, active boolean, skills text[], model boolean, risks jsonb, signals jsonb,
               floors jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.agent_org(false);
  v_ag  core.nodes := core.agent_get(v_org);
  v_sk  text[];
BEGIN
  IF v_ag.id IS NULL THEN
    RETURN;
  END IF;
  v_sk := core.agent_skills_of(v_ag);
  RETURN QUERY SELECT v_ag.id, v_ag.name, NOT coalesce((v_ag.attributes ->> 'paused')::boolean, false), v_sk,
    EXISTS (SELECT 1 FROM core.nodes k WHERE k.owner_id IS NULL AND k.kind = 'agent_skill' AND k.status = 'active'
                                         AND k.name = ANY (v_sk) AND coalesce((k.attributes ->> 'model')::boolean, false)),
    coalesce((SELECT jsonb_object_agg(r.name, jsonb_build_object('label', r.attributes ->> 'label', 'words', r.attributes -> 'words'))
                FROM core.nodes r WHERE r.owner_id IS NULL AND r.kind = 'agent_risk' AND r.status = 'active'), '{}'::jsonb),
    coalesce((SELECT jsonb_object_agg(r.name, jsonb_build_object('label', r.attributes ->> 'label', 'words', r.attributes -> 'words'))
                FROM core.nodes r WHERE r.owner_id IS NULL AND r.kind = 'agent_signal' AND r.status = 'active'), '{}'::jsonb),
    core.agent_floors_of(v_ag);
END $$;

-- ---------------------------------------------------------------------------
-- 5. Taslak: vekilin işi (iş başına bir kez). Vekil kapalıysa ya da iş yetki belgesinde yoksa yazılamaz.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.agent_draft_put(p_kind text, p_item uuid, p_payload jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org  uuid := core.agent_org(false);
  v_ag   core.nodes := core.agent_get(v_org);
  v_sk   text[];
  v_keys text[];
  v_ref  text := 'draft:' || coalesce(p_kind, '') || ':' || coalesce(p_item::text, '');
  v_id   uuid;
BEGIN
  IF v_ag.id IS NULL OR coalesce((v_ag.attributes ->> 'paused')::boolean, false) THEN
    RAISE EXCEPTION 'vekil kapali' USING ERRCODE = '42501';
  END IF;
  v_sk := core.agent_skills_of(v_ag);
  IF NOT 'gelenler' = ANY (v_sk) THEN
    RAISE EXCEPTION 'vekilin bu ise yetkisi yok' USING ERRCODE = '42501';
  END IF;
  IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_column_size(p_payload) > 8192
     OR core.has_hidden_chars(p_payload::text) THEN
    RAISE EXCEPTION 'taslak gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT array_agg(k) INTO v_keys FROM jsonb_object_keys(p_payload) k;
  IF NOT coalesce(v_keys, '{}') <@ ARRAY['suggest', 'reason', 'texts', 'risk', 'by', 'title', 'bargain'] THEN
    RAISE EXCEPTION 'taslak gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_payload ? 'suggest' AND (NOT 'karar_onerisi' = ANY (v_sk)
       OR p_payload ->> 'suggest' NOT IN ('approve', 'decline', 'reply', 'look')) THEN
    RAISE EXCEPTION 'vekilin bu ise yetkisi yok' USING ERRCODE = '42501';
  END IF;
  IF p_payload ? 'texts' AND (NOT 'taslak' = ANY (v_sk)
       OR jsonb_typeof(p_payload -> 'texts') <> 'object'
       OR EXISTS (SELECT 1 FROM jsonb_each(p_payload -> 'texts') t
                   WHERE t.key NOT IN ('reply', 'approve', 'decline') OR jsonb_typeof(t.value) <> 'string'
                      OR length(t.value #>> '{}') NOT BETWEEN 1 AND 600)) THEN
    RAISE EXCEPTION 'vekilin bu ise yetkisi yok' USING ERRCODE = '42501';
  END IF;
  -- Pazarlık: yalnız pazarlık işi açıksa, kural taslağıyla ve teklif kurumun yazdığı en düşük fiyatın altında değilse.
  IF p_payload ? 'bargain' AND (NOT 'pazarlik' = ANY (v_sk)
       OR coalesce(p_payload ->> 'by', 'rules') <> 'rules'
       OR jsonb_typeof(p_payload -> 'bargain') <> 'object'
       OR jsonb_typeof(p_payload #> '{bargain,offer}') IS DISTINCT FROM 'number'
       OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(core.agent_floors_of(v_ag)) f
                       WHERE f ->> 'listing' = p_payload #>> '{bargain,listing}' AND f ->> 'item' = p_payload #>> '{bargain,item}'
                         AND (p_payload #>> '{bargain,offer}')::numeric >= (f ->> 'min_try')::numeric)) THEN
    RAISE EXCEPTION 'pazarlik teklifi sinirin altinda' USING ERRCODE = '42501';
  END IF;
  -- Modelle yazılan taslak yalnız model işi açıksa.
  IF coalesce(p_payload ->> 'by', 'rules') NOT IN ('rules', 'model')
     OR (p_payload ->> 'by' = 'model' AND NOT EXISTS (
           SELECT 1 FROM core.nodes k WHERE k.owner_id IS NULL AND k.kind = 'agent_skill' AND k.status = 'active'
                                        AND k.name = ANY (v_sk) AND coalesce((k.attributes ->> 'model')::boolean, false))) THEN
    RAISE EXCEPTION 'vekilin bu ise yetkisi yok' USING ERRCODE = '42501';
  END IF;
  -- Gelen kayıt kurumun olmalı.
  IF p_kind = 'interest' THEN
    PERFORM 1 FROM core.events WHERE id = p_item AND owner_id = v_org AND kind = 'interest_received';
  ELSIF p_kind = 'booking' THEN
    PERFORM 1 FROM core.bookings WHERE id = p_item AND owner_id = v_org;
  ELSIF p_kind = 'order' THEN
    PERFORM 1 FROM core.shop_orders WHERE id = p_item AND owner_id = v_org;
  ELSE
    RAISE EXCEPTION 'taslak gecersiz' USING ERRCODE = '22023';
  END IF;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'gelen kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload, external_ref_id)
  VALUES (v_org, 'agent', v_ag.id, 'agent', 'internal', 'agent_draft',
          p_payload || jsonb_build_object('item', jsonb_build_object('kind', p_kind, 'id', p_item),
                                          'mandate', v_ag.attributes ->> 'mandate_id'),
          v_ref)
  ON CONFLICT (owner_id, channel, external_ref_id) WHERE external_ref_id IS NOT NULL DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NULL THEN
    SELECT id INTO v_id FROM core.events
     WHERE owner_id = v_org AND channel = 'agent' AND external_ref_id = v_ref;
  END IF;
  RETURN v_id;
END $$;

-- Taslağın kullanımı: kurum üyesinin dokunuşu. approve/decline işin kendi aracıyla aynı işlemde yapılır
-- (uygulama); burada kim, ne, hangi metinle kaydedilir. Gönderilen metin kayda geçer (Anayasa 4.4).
CREATE OR REPLACE FUNCTION core.agent_draft_use(p_draft uuid, p_action text, p_text text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org  uuid := core.agent_org(false);
  v_d    core.events;
  v_text text := btrim(coalesce(p_text, ''));
  v_used text[];
BEGIN
  IF p_action NOT IN ('approve', 'decline', 'send', 'dismiss') THEN
    RAISE EXCEPTION 'taslak gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM pg_advisory_xact_lock(hashtext('agent_draft:' || p_draft::text));
  SELECT * INTO v_d FROM core.events WHERE id = p_draft AND owner_id = v_org AND kind = 'agent_draft';
  IF v_d.id IS NULL THEN
    RAISE EXCEPTION 'taslak bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT coalesce(array_agg(payload ->> 'action'), '{}') INTO v_used FROM core.events
   WHERE owner_id = v_org AND kind = 'agent_draft_used' AND payload ->> 'draft' = p_draft::text;
  IF v_used && ARRAY['send', 'dismiss']
     OR (p_action IN ('approve', 'decline') AND v_used && ARRAY['approve', 'decline']) THEN
    RAISE EXCEPTION 'bu taslak zaten kullanildi' USING ERRCODE = '23505';
  END IF;
  IF p_action = 'send' AND (length(v_text) NOT BETWEEN 1 AND 600 OR core.has_hidden_chars(v_text)) THEN
    RAISE EXCEPTION 'mesaj 1-600 karakter olmali' USING ERRCODE = '22023';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', CASE WHEN p_action = 'send' THEN 'outbound' ELSE 'inbound' END, 'agent_draft_used',
          jsonb_strip_nulls(jsonb_build_object(
            'draft', p_draft, 'agent', v_d.actor_node_id, 'item', v_d.payload -> 'item', 'action', p_action,
            'text', CASE WHEN p_action = 'send' THEN v_text END,
            'edited', CASE WHEN p_action = 'send' THEN NOT EXISTS (
                        SELECT 1 FROM jsonb_each_text(coalesce(v_d.payload -> 'texts', '{}')) t WHERE t.value = v_text) END)));
  RETURN v_d.payload;
END $$;

-- Taslakların kullanım durumu (gelenler ekranı): taslak -> yapılan eylemler.
CREATE OR REPLACE FUNCTION core.agent_drafts(p_refs text[])
RETURNS TABLE (ref text, draft_id uuid, payload jsonb, used text[])
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.agent_org(false);
BEGIN
  RETURN QUERY
  SELECT d.external_ref_id, d.id, d.payload,
         coalesce((SELECT array_agg(u.payload ->> 'action' ORDER BY u.created_at) FROM core.events u
                    WHERE u.owner_id = v_org AND u.kind = 'agent_draft_used' AND u.payload ->> 'draft' = d.id::text), '{}')
    FROM core.events d
   WHERE d.owner_id = v_org AND d.channel = 'agent' AND d.kind = 'agent_draft'
     AND d.external_ref_id = ANY (coalesce(p_refs, '{}'));
END $$;

CREATE INDEX IF NOT EXISTS events_agent_use_idx ON core.events (owner_id, (payload ->> 'draft'))
  WHERE kind = 'agent_draft_used';

REVOKE ALL ON FUNCTION core.agent_seed(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_org(boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_get(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_skills_of(core.nodes) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_floors_of(core.nodes) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_save(text, text[], boolean, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_view() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_person_name(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_status() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_draft_put(text, uuid, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_draft_use(uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.agent_drafts(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.agent_save(text, text[], boolean, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_view() TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_status() TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_draft_put(text, uuid, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_draft_use(uuid, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.agent_drafts(text[]) TO n3_app;

SELECT * FROM core.agent_seed(:'agent'::jsonb);

COMMIT;
