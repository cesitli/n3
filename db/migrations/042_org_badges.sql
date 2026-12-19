-- =============================================================================
-- 042 — Aktör türü ve tüzel kişilik, 3. aşama: kurum doğrulama rozetleri ve kurum onayı.
--
-- Kurum (039) kendini bir kanıtla doğrular; doğrulanan kanıt rozet olur ve işletme sayfasında görünür
-- (Anayasa 15.7, seviye 2). Hangi kanıtın hangi kurum türüne açık olduğu sözlüktedir (db/seed/org_badges.json),
-- kodda değildir. İki yol var:
--   * registry: kurum sicil numarasını yazar (vergi no, MERSİS, esnaf sicili, KOOPBİS, dernek/vakıf kütüğü,
--     DETSİS). Biçim burada denetlenir; yönetici (güven alanı) resmî kayda bakar, gerekçeyle onaylar ya da reddeder.
--   * domain: kurum kendi web sitesine bir doğrulama dosyası koyar; uygulama dosyayı görünce işaretler.
--     Sözlükte review=false ise rozet hemen etkin olur; true ise yönetici onaylar.
-- Onay isteyen kurum türü (belediye, kamu kurumu) 039'da "onay bekliyor" açılır; sözlükte activates=true olan
-- bir rozet onaylanınca kurum etkinleşir. Yani kamu kurumu ancak bir kanıtla ve yönetici kararıyla açılır.
--
-- Kurallar:
--   * Rozet isteğini kurumun yönetme yetkili üyesi (sahip, ortak, yönetici) kendi adına yapar.
--   * Bir değer (ör. bir MERSİS numarası, bir alan adı) aynı rozette yalnız bir kurumda etkin olabilir.
--   * Şahıs işletmesinin vergi numarası TC kimlik numarası olabileceği için istenmez (kasa açılınca).
--   * Model rozet veremez; bu dosyada model çağrısı yok. Her yönetici kararı denetim izine yazılır,
--     gerekçe zorunludur ve kuruma olay olarak düşer.
--
-- Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/042_org_badges.sql (depo kökünden)
-- =============================================================================
\set ON_ERROR_STOP on
\set badges `cat db/seed/org_badges.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Sözlük: rozet türleri (sahipsiz 'badge_type' düğümleri)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.badge_seed(p_doc jsonb, OUT added integer, OUT updated integer, OUT archived integer)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ver  text := p_doc #>> '{source,version}';
  v_rows jsonb;
BEGIN
  IF coalesce(v_ver, '') = '' THEN
    RAISE EXCEPTION 'rozetler: kaynak surumu zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT jsonb_agg(jsonb_build_object('key', b.key, 'attrs', b.value || jsonb_build_object('source_version', v_ver)))
    INTO v_rows FROM jsonb_each(coalesce(p_doc -> 'badges', '{}')) b;
  IF v_rows IS NULL THEN
    RAISE EXCEPTION 'rozetler: belge bos' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'key' !~ '^[a-z][a-z0-9_]{1,39}$'
                 OR length(btrim(coalesce(r #>> '{attrs,label}', ''))) NOT BETWEEN 1 AND 60
                 OR core.has_hidden_chars(r ->> 'attrs')
                 OR r #>> '{attrs,method}' NOT IN ('registry', 'domain')
                 OR r #>> '{attrs,method}' IS NULL
                 OR jsonb_typeof(r #> '{attrs,applies}') IS DISTINCT FROM 'array'
                 OR jsonb_array_length(r #> '{attrs,applies}') = 0
                 OR (r #>> '{attrs,method}' = 'registry' AND coalesce(r #>> '{attrs,pattern}', '') = '')
                 OR coalesce(r #>> '{attrs,check}', 'vkn') <> 'vkn'
                 OR EXISTS (SELECT 1 FROM jsonb_each(r -> 'attrs') f
                             WHERE f.key IN ('review', 'activates') AND jsonb_typeof(f.value) <> 'boolean')) THEN
    RAISE EXCEPTION 'rozetler: anahtar, ad, yontem ya da bayrak gecersiz' USING ERRCODE = '22023';
  END IF;
  -- Biçim deseni derlenebilmeli; uygulanan tür sözlükte olmalı.
  PERFORM '' ~ (r #>> '{attrs,pattern}') FROM jsonb_array_elements(v_rows) r WHERE r #> '{attrs,pattern}' IS NOT NULL;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r, jsonb_array_elements_text(r #> '{attrs,applies}') t
              WHERE NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'actor_type'
                                   AND n.name = t AND n.status = 'active')) THEN
    RAISE EXCEPTION 'rozetler: uygulanan aktor turu sozlukte yok (once 039)' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.nodes n, jsonb_array_elements(v_rows) r
              WHERE n.owner_id IS NULL AND n.kind = 'badge_type' AND n.name = r ->> 'key'
                AND n.source IS DISTINCT FROM 'seed') THEN
    RAISE EXCEPTION 'rozetler: anahtar baska bir kayitta kullaniliyor' USING ERRCODE = '23505';
  END IF;

  WITH ins AS (
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    SELECT NULL, 'badge_type', r ->> 'key', 'public', 'active', 'seed', r -> 'attrs'
      FROM jsonb_array_elements(v_rows) r
    ON CONFLICT (kind, name) WHERE owner_id IS NULL DO NOTHING
    RETURNING 1)
  SELECT count(*) INTO added FROM ins;
  WITH upd AS (
    UPDATE core.nodes n
       SET attributes = r -> 'attrs',
           status = CASE WHEN n.attributes ? 'dropped_in' THEN 'active' ELSE n.status END
      FROM jsonb_array_elements(v_rows) r
     WHERE n.owner_id IS NULL AND n.kind = 'badge_type' AND n.name = r ->> 'key' AND n.source = 'seed'
       AND n.attributes IS DISTINCT FROM r -> 'attrs'
    RETURNING 1)
  SELECT count(*) INTO updated FROM upd;
  -- Listeden düşen arşivlenir; verilmiş rozetler kalır ama yeni istek açılmaz.
  WITH arc AS (
    UPDATE core.nodes n
       SET status = 'archived', attributes = n.attributes || jsonb_build_object('dropped_in', v_ver)
     WHERE n.owner_id IS NULL AND n.kind = 'badge_type' AND n.source = 'seed' AND NOT n.attributes ? 'dropped_in'
       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r WHERE r ->> 'key' = n.name)
    RETURNING 1)
  SELECT count(*) INTO archived FROM arc;
END $$;

-- Vergi kimlik numarası hane denetimi (10 hane; son hane denetim hanesi).
CREATE OR REPLACE FUNCTION core.vkn_ok(p text) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
  v_sum int := 0;
  v_t   int;
  v_v   int;
BEGIN
  IF p IS NULL OR p !~ '^[0-9]{10}$' THEN
    RETURN false;
  END IF;
  FOR i IN 1..9 LOOP
    v_t := (substr(p, i, 1)::int + 10 - i) % 10;
    v_v := (v_t * (2 ^ (10 - i))::int) % 9;
    IF v_t <> 0 AND v_v = 0 THEN
      v_v := 9;
    END IF;
    v_sum := v_sum + v_v;
  END LOOP;
  RETURN (10 - v_sum % 10) % 10 = substr(p, 10, 1)::int;
END $$;

-- Rozet tanımı (yalnız etkin).
CREATE OR REPLACE FUNCTION core.badge_def(p_key text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'badge_type' AND name = p_key AND status = 'active'
$$;

-- Rozet bu aktör türüne açık mı: türün kendisi ya da üst türü sözlükteki 'applies' listesinde.
CREATE OR REPLACE FUNCTION core.badge_applies(p_def jsonb, p_type text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p_def IS NOT NULL AND p_type IS NOT NULL AND (
         (p_def -> 'applies') ? p_type
      OR EXISTS (SELECT 1 FROM core.nodes t, jsonb_array_elements_text(coalesce(t.attributes -> 'parents', '[]')) k
                  WHERE t.owner_id IS NULL AND t.kind = 'actor_type' AND t.name = p_type AND (p_def -> 'applies') ? k))
$$;

-- ---------------------------------------------------------------------------
-- 2. Kurumun rozet istekleri
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.org_badges (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  org_id       uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  badge        text NOT NULL CHECK (badge ~ '^[a-z][a-z0-9_]{1,39}$'),          -- badge_type sözlüğünden
  value        text NOT NULL CHECK (length(value) BETWEEN 1 AND 253),            -- sicil no ya da alan adı
  proof        text CHECK (proof IS NULL OR proof ~ '^n3-dogrulama=[0-9a-f]{32}$'), -- domain: siteye konan satır
  status       text NOT NULL CHECK (status IN ('draft', 'pending', 'active', 'rejected', 'revoked', 'withdrawn')),
  requested_by uuid NOT NULL,                                                   -- denetim izi: bilerek FK yok
  checked_at   timestamptz,                                                     -- domain: dosya görüldü
  decided_at   timestamptz,
  decided_by   uuid,                                                            -- yönetici (denetim izi)
  reason       text CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 300),
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now()
);
-- Kurumda bir rozetin tek açık isteği; bir değer bir rozette tek kurumda etkin.
CREATE UNIQUE INDEX IF NOT EXISTS org_badges_one_open ON core.org_badges (org_id, badge)
  WHERE status IN ('draft', 'pending', 'active');
CREATE UNIQUE INDEX IF NOT EXISTS org_badges_value_once ON core.org_badges (badge, value) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS org_badges_pending_idx ON core.org_badges (created_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS org_badges_org_idx ON core.org_badges (org_id);
ALTER TABLE core.org_badges ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.org_badges FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS org_badges_select ON core.org_badges;
CREATE POLICY org_badges_select ON core.org_badges FOR SELECT TO n3_app, n3_worker
  USING (org_id = (SELECT core.current_owner()));
GRANT SELECT ON core.org_badges TO n3_app, n3_worker;
-- Yazma yalnız aşağıdaki fonksiyonlarla.

-- Rozet isteğini yapan: kişi kendi adına ve kurumun yönetme yetkili üyesi. Kurum onay bekliyor olabilir.
CREATE OR REPLACE FUNCTION core.org_badge_manager(p_org uuid) RETURNS core.nodes
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_m   core.org_members;
  v_o   core.nodes;
BEGIN
  IF v_me IS NULL OR core.current_actor() IS NOT NULL THEN
    RAISE EXCEPTION 'dogrulamayi kisi kendi adina yapar' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_o FROM core.nodes WHERE id = p_org AND owner_id = p_org AND kind = 'org' AND status <> 'archived';
  v_m := core.org_membership(p_org, v_me);
  IF v_o.id IS NULL OR v_m.id IS NULL OR NOT coalesce((core.org_role_def(v_m.role) ->> 'manage')::boolean, false) THEN
    RAISE EXCEPTION 'bu kurumu dogrulama yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN v_o;
END $$;

-- Kurumun açık rozetleri ve her birinin son isteği (yönetici üye kendi adına görür).
CREATE OR REPLACE FUNCTION core.org_badges_list(p_org uuid)
RETURNS TABLE (key text, label text, help text, hint text, method text, review boolean, activates boolean,
               suffixes jsonb, id uuid, value text, proof text, status text, reason text, checked_at timestamptz,
               decided_at timestamptz, org_status text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_o    core.nodes := core.org_badge_manager(p_org);
  v_type text := core.actor_type_of(v_o.kind, v_o.attributes);
BEGIN
  RETURN QUERY
  SELECT t.name, t.attributes ->> 'label', t.attributes ->> 'help', t.attributes ->> 'hint', t.attributes ->> 'method',
         coalesce((t.attributes ->> 'review')::boolean, true), coalesce((t.attributes ->> 'activates')::boolean, false),
         coalesce(t.attributes -> 'suffixes', '[]'::jsonb),
         b.id, b.value, b.proof, b.status, b.reason, b.checked_at, b.decided_at, v_o.status
    FROM core.nodes t
    LEFT JOIN LATERAL (SELECT * FROM core.org_badges x WHERE x.org_id = p_org AND x.badge = t.name
                        AND x.status <> 'withdrawn' ORDER BY x.created_at DESC LIMIT 1) b ON true
   WHERE t.owner_id IS NULL AND t.kind = 'badge_type' AND t.status = 'active'
     AND core.badge_applies(t.attributes, v_type)
   ORDER BY coalesce((t.attributes ->> 'order')::int, 99), t.name;
END $$;

-- İstek: değer biçimi sözlükten denetlenir. registry -> yönetici incelemesi; domain -> dosya bekleniyor (proof).
CREATE OR REPLACE FUNCTION core.org_badge_claim(p_org uuid, p_badge text, p_value text, p_proof text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_o    core.nodes := core.org_badge_manager(p_org);
  v_def  jsonb := core.badge_def(p_badge);
  v_val  text := btrim(coalesce(p_value, ''));
  v_id   uuid;
BEGIN
  IF NOT core.badge_applies(v_def, core.actor_type_of(v_o.kind, v_o.attributes)) THEN
    RAISE EXCEPTION 'bu rozet bu kurum turune acik degil' USING ERRCODE = '22023';
  END IF;
  IF v_def ->> 'method' = 'domain' THEN
    v_val := lower(v_val);
    IF length(v_val) > 253 OR v_val !~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$'
       OR (jsonb_array_length(coalesce(v_def -> 'suffixes', '[]')) > 0
           AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text(v_def -> 'suffixes') s
                            WHERE v_val LIKE '%.' || s)) THEN
      RAISE EXCEPTION 'alan adi gecersiz' USING ERRCODE = '22023';
    END IF;
    IF p_proof IS NULL OR p_proof !~ '^n3-dogrulama=[0-9a-f]{32}$' THEN
      RAISE EXCEPTION 'dogrulama satiri gecersiz' USING ERRCODE = '22023';
    END IF;
  ELSE
    v_val := upper(v_val);
    IF core.has_hidden_chars(v_val) OR v_val !~ (v_def ->> 'pattern')
       OR (v_def ->> 'check' = 'vkn' AND NOT core.vkn_ok(v_val)) THEN
      RAISE EXCEPTION 'numara gecersiz' USING ERRCODE = '22023';
    END IF;
    p_proof := NULL;
  END IF;
  IF EXISTS (SELECT 1 FROM core.org_badges WHERE badge = p_badge AND value = v_val AND status = 'active') THEN
    RAISE EXCEPTION 'bu kayit baska bir kurumda dogrulanmis' USING ERRCODE = '23505';
  END IF;
  IF (SELECT count(*) FROM core.org_badges WHERE org_id = p_org AND created_at > now() - interval '1 day') >= 20 THEN
    RAISE EXCEPTION 'cok fazla dogrulama istegi' USING ERRCODE = '54000';
  END IF;
  -- Reddedilen ya da geri alınan istek yeniden açılabilir; açık istek varsa önce geri çekilmeli.
  BEGIN
    INSERT INTO core.org_badges (org_id, badge, value, proof, status, requested_by)
    VALUES (p_org, p_badge, v_val, p_proof,
            CASE WHEN v_def ->> 'method' = 'domain' THEN 'draft' ELSE 'pending' END, core.current_owner())
    RETURNING id INTO v_id;
  EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION 'bu rozet icin acik bir istek var' USING ERRCODE = '23505';
  END;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_org, 'user', core.current_owner(), 'app', 'inbound', 'org_badge_requested',
          jsonb_build_object('badge', p_badge, 'request', v_id));
  RETURN v_id;
END $$;

-- Domain: uygulama dosyayı sitede gördü. review=false ise rozet etkin, değilse yönetici incelemesine gider.
CREATE OR REPLACE FUNCTION core.org_badge_checked(p_org uuid, p_id uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_o   core.nodes := core.org_badge_manager(p_org);
  v_b   core.org_badges;
  v_def jsonb;
  v_st  text;
BEGIN
  SELECT * INTO v_b FROM core.org_badges WHERE id = p_id AND org_id = v_o.id AND status = 'draft' FOR UPDATE;
  v_def := core.badge_def(v_b.badge);
  IF v_b.id IS NULL OR v_def ->> 'method' IS DISTINCT FROM 'domain' THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_st := CASE WHEN coalesce((v_def ->> 'review')::boolean, true) THEN 'pending' ELSE 'active' END;
  IF v_st = 'active' AND EXISTS (SELECT 1 FROM core.org_badges WHERE badge = v_b.badge AND value = v_b.value
                                    AND status = 'active') THEN
    RAISE EXCEPTION 'bu kayit baska bir kurumda dogrulanmis' USING ERRCODE = '23505';
  END IF;
  UPDATE core.org_badges SET status = v_st, checked_at = now(), updated_at = now(),
         decided_at = CASE WHEN v_st = 'active' THEN now() END
   WHERE id = v_b.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_o.id, 'user', core.current_owner(), 'app', 'inbound',
          CASE WHEN v_st = 'active' THEN 'org_badge_granted' ELSE 'org_badge_checked' END,
          jsonb_build_object('badge', v_b.badge, 'request', v_b.id, 'by', 'domain'));
  RETURN v_st;
END $$;

-- Kurum kendi isteğini ya da rozetini geri çeker.
CREATE OR REPLACE FUNCTION core.org_badge_withdraw(p_org uuid, p_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_o core.nodes := core.org_badge_manager(p_org);
  v_b core.org_badges;
BEGIN
  UPDATE core.org_badges SET status = 'withdrawn', updated_at = now()
   WHERE id = p_id AND org_id = v_o.id AND status IN ('draft', 'pending', 'active', 'rejected')
  RETURNING * INTO v_b;
  IF v_b.id IS NULL THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_o.id, 'user', core.current_owner(), 'app', 'inbound', 'org_badge_withdrawn',
          jsonb_build_object('badge', v_b.badge, 'request', v_b.id));
END $$;

-- Herkese açık yüz: etkin kurumun etkin rozetleri. Sicil numarası gösterilmez, alan adı gösterilir.
-- Kişi (kurum olmayan sahip) için boş döner. reviewed: yönetici incelemesinden geçti (yalnız site dosyası değil).
CREATE OR REPLACE FUNCTION core.org_badges_public(p_owner uuid)
RETURNS TABLE (key text, label text, shown text, official boolean, reviewed boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT b.badge, t.attributes ->> 'label',
         CASE WHEN t.attributes ->> 'method' = 'domain' THEN b.value END,
         coalesce((t.attributes ->> 'activates')::boolean, false),
         coalesce((t.attributes ->> 'review')::boolean, true)
    FROM core.org_badges b
    JOIN core.nodes o ON o.id = b.org_id AND o.owner_id = o.id AND o.kind = 'org' AND o.status = 'active'
    JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'badge_type' AND t.name = b.badge
   WHERE b.org_id = p_owner AND b.status = 'active'
   ORDER BY coalesce((t.attributes ->> 'order')::int, 99)
   LIMIT 10
$$;

-- ---------------------------------------------------------------------------
-- 3. Yönetici (güven alanı): inceleme kuyruğu ve karar
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_badges(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, org_id uuid, org_name text, org_type text, org_status text, badge text, label text,
               method text, value text, registry jsonb, activates boolean, status text, checked_at timestamptz,
               created_at timestamptz, decided_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT * FROM (
    SELECT b.id, b.org_id, o.name AS org_name, ty.attributes ->> 'label' AS org_type, o.status AS org_status, b.badge,
           t.attributes ->> 'label' AS label, t.attributes ->> 'method' AS method, b.value, t.attributes -> 'registry' AS registry,
           coalesce((t.attributes ->> 'activates')::boolean, false) AS activates, b.status, b.checked_at, b.created_at,
           b.decided_at
      FROM core.org_badges b
      JOIN core.nodes o ON o.id = b.org_id
      LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'badge_type' AND t.name = b.badge
      LEFT JOIN core.nodes ty ON ty.owner_id IS NULL AND ty.kind = 'actor_type'
                             AND ty.name = core.actor_type_of(o.kind, o.attributes)
     WHERE b.status = 'pending'
        OR (b.status = 'active' AND b.decided_at > now() - interval '30 days')) q
   ORDER BY q.status = 'pending' DESC, CASE WHEN q.status = 'pending' THEN q.created_at END, q.decided_at DESC
   LIMIT greatest(1, least(p_limit, 200));
END $$;

-- accept: bekleyen istek etkin olur (activates ise onay bekleyen kurum açılır); reject: reddedilir;
-- revoke: etkin rozet geri alınır. Gerekçe zorunlu; denetim izine ve kuruma olay olarak yazılır.
CREATE OR REPLACE FUNCTION core.admin_badge_decide(p_id uuid, p_action text, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('trust');
  v_b      core.org_badges;
  v_def    jsonb;
  v_st     text;
  v_opened boolean := false;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_b FROM core.org_badges WHERE id = p_id FOR UPDATE;
  IF v_b.id IS NOT NULL AND EXISTS (SELECT 1 FROM core.org_members WHERE org_id = v_b.org_id AND person_id = v_me
                                       AND status <> 'revoked') THEN
    RAISE EXCEPTION 'kendi kurumunda karar veremezsin' USING ERRCODE = '42501';
  END IF;
  IF v_b.id IS NULL
     OR NOT ((p_action IN ('accept', 'reject') AND v_b.status = 'pending')
             OR (p_action = 'revoke' AND v_b.status = 'active')) THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_def := (SELECT attributes FROM core.nodes WHERE owner_id IS NULL AND kind = 'badge_type' AND name = v_b.badge);
  v_st := CASE p_action WHEN 'accept' THEN 'active' WHEN 'reject' THEN 'rejected' ELSE 'revoked' END;
  IF v_st = 'active' AND EXISTS (SELECT 1 FROM core.org_badges WHERE badge = v_b.badge AND value = v_b.value
                                    AND status = 'active') THEN
    RAISE EXCEPTION 'bu kayit baska bir kurumda dogrulanmis' USING ERRCODE = '23505';
  END IF;
  UPDATE core.org_badges SET status = v_st, decided_at = now(), decided_by = v_me, reason = btrim(p_reason),
         updated_at = now()
   WHERE id = v_b.id;
  IF v_st = 'active' AND coalesce((v_def ->> 'activates')::boolean, false) THEN
    UPDATE core.nodes SET status = 'active' WHERE id = v_b.org_id AND kind = 'org' AND status = 'proposed';
    v_opened := FOUND;
  END IF;
  PERFORM core.admin_write_log(v_me, 'badge.' || p_action, 'org', v_b.org_id, btrim(p_reason),
                               jsonb_build_object('badge', v_b.badge, 'request', v_b.id, 'org_opened', v_opened));
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_b.org_id, 'system', 'app', 'internal',
          CASE v_st WHEN 'active' THEN 'org_badge_granted' WHEN 'rejected' THEN 'org_badge_rejected' ELSE 'org_badge_revoked' END,
          jsonb_build_object('badge', v_b.badge, 'request', v_b.id, 'reason', btrim(p_reason), 'org_opened', v_opened));
  RETURN v_st;
END $$;

-- Yönetim ekranı sayacına bekleyen rozet istekleri de eklenir (017'deki özetin üstüne).
CREATE OR REPLACE FUNCTION core.admin_badges_pending() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'trust' = ANY (core.admin_me()) THEN (SELECT count(*) FROM core.org_badges WHERE status = 'pending') END
$$;

REVOKE ALL ON FUNCTION core.badge_seed(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.badge_def(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.badge_applies(jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badge_manager(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badges_list(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badge_claim(uuid, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badge_checked(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badge_withdraw(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_badges_public(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_badges(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_badge_decide(uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_badges_pending() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.vkn_ok(text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.org_badges_list(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_badge_claim(uuid, text, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_badge_checked(uuid, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_badge_withdraw(uuid, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_badges_public(uuid) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.admin_badges(integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_badge_decide(uuid, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_badges_pending() TO n3_app;

SELECT * FROM core.badge_seed(:'badges'::jsonb);

COMMIT;
