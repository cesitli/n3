-- =============================================================================
-- 039 — Aktör türü ve tüzel kişilik (çekirdek denklemin "Aktör" kısmı), 1. aşama.
--
-- Tasarım: "Aktör türü ve tüzel kişilik: tasarım" belgesi. Özet:
--   * Aktör türleri veridedir: sahipsiz `actor_type` düğümleri (kişi, işletme, yarı kurum, kurum, AI ve alt
--     türleri: şahıs işletmesi, limited, kooperatif, dernek, belediye ...). Kurum üyelik rolleri de veridedir:
--     sahipsiz `org_role` düğümleri (sahip, ortak, yönetici, çalışan, muhasebeci, üye). Tohum: db/seed/actors.json.
--     Bir düğümün aktör türü: attributes.actor_type; yoksa kind'dan (person -> kisi, agent -> ai, org -> isletme).
--   * Tüzel kişi (işletme, kooperatif, dernek, kurum) bir `org` düğümüdür ve kişi düğümü gibi KENDİ verisinin
--     sahibidir (owner_id = org'un kendisi). RLS modeli değişmez: org'un verisi org'un kapsamındadır.
--   * Kişi org'a core.org_members ile bağlanır (rol + süre). Model üyelik veremez; davet, kabul ve çıkarma
--     yalnız kişilerin dokunuşuyla.
--   * "Hesap değiştir": rolü act_as olan üye (sahip, ortak, yönetici) org adına çalışır. Uygulama önce
--     core.org_can_act ile denetler, sonra isteği org'un kapsamında yürütür (app.owner_id = org) ve işi yapan
--     kişiyi app.actor_id'ye yazar. Olaylara kişi kendiliğinden düşer (actor_node_id; tetikleyici aşağıda).
--     Çalışan ve muhasebeci geçemez; onlar 016'daki gibi izinli fonksiyonlarla çalışır (2. aşamada org'a bağlanır).
--   * Onay isteyen türler (kurum: belediye, kamu kurumu) 'proposed' açılır; yönetici onayına kadar org adına
--     çalışılamaz.
--
-- Bu aşamada bugünkü işletmeler (kişinin sayfası) olduğu gibi kalır; taşıma 2. aşamadır. Şube ve bayi sonraki
-- aşamalardır. İş sohbeti odalarına (038) dokunulmaz.
--
-- Çalıştırma (depo klasöründen, 038'den sonra; tekrar çalıştırılabilir, sözlük değişince yeniden çalıştırılır):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/039_orgs.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set actors `cat db/seed/actors.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Sözlük: aktör türleri ve kurum üyelik rolleri
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.actor_seed(p_doc jsonb, OUT added integer, OUT updated integer, OUT archived integer)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ver  text := p_doc #>> '{source,version}';
  v_rows jsonb;
BEGIN
  IF coalesce(v_ver, '') = '' THEN
    RAISE EXCEPTION 'aktorler: kaynak surumu zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT jsonb_agg(r) INTO v_rows FROM (
    SELECT jsonb_build_object('kind', 'actor_type', 'key', t.key, 'attrs', t.value || jsonb_build_object('source_version', v_ver)) AS r
      FROM jsonb_each(coalesce(p_doc -> 'actor_types', '{}')) t
    UNION ALL
    SELECT jsonb_build_object('kind', 'org_role', 'key', t.key, 'attrs', t.value || jsonb_build_object('source_version', v_ver))
      FROM jsonb_each(coalesce(p_doc -> 'org_roles', '{}')) t) q;
  IF v_rows IS NULL THEN
    RAISE EXCEPTION 'aktorler: belge bos' USING ERRCODE = '22023';
  END IF;
  -- Biçim: anahtar, ad, üst tür belgede olmalı; rol sırası 1..100; bayraklar boolean.
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'key' !~ '^[a-z][a-z0-9_]{1,39}$'
                 OR length(btrim(coalesce(r #>> '{attrs,label}', ''))) NOT BETWEEN 1 AND 60
                 OR core.has_hidden_chars(r ->> 'attrs')
                 OR EXISTS (SELECT 1 FROM jsonb_each(r -> 'attrs') f
                             WHERE f.key IN ('org', 'approval', 'act_as', 'manage')
                               AND jsonb_typeof(f.value) <> 'boolean')) THEN
    RAISE EXCEPTION 'aktorler: anahtar, ad ya da bayrak gecersiz' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r, jsonb_array_elements_text(coalesce(r #> '{attrs,parents}', '[]')) p
              WHERE r ->> 'kind' = 'actor_type'
                AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) s
                                 WHERE s ->> 'kind' = 'actor_type' AND s ->> 'key' = p)) THEN
    RAISE EXCEPTION 'aktorler: ust tur belgede yok' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
              WHERE r ->> 'kind' = 'org_role'
                AND (jsonb_typeof(r #> '{attrs,rank}') IS DISTINCT FROM 'number'
                     OR (r #>> '{attrs,rank}')::numeric NOT BETWEEN 1 AND 100)) THEN
    RAISE EXCEPTION 'aktorler: rol sirasi (rank) 1..100 olmali' USING ERRCODE = '22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
                  WHERE r ->> 'kind' = 'org_role' AND r ->> 'key' = 'sahip'
                    AND (r #>> '{attrs,act_as}')::boolean AND (r #>> '{attrs,manage}')::boolean) THEN
    RAISE EXCEPTION 'aktorler: sahip rolu (act_as, manage) zorunlu' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.nodes n, jsonb_array_elements(v_rows) r
              WHERE n.owner_id IS NULL AND n.kind = r ->> 'kind' AND n.name = r ->> 'key'
                AND n.source IS DISTINCT FROM 'seed') THEN
    RAISE EXCEPTION 'aktorler: anahtar baska bir kayitta kullaniliyor' USING ERRCODE = '23505';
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
  -- Listeden düşen arşivlenir (bağlar kopmasın diye silinmez).
  WITH arc AS (
    UPDATE core.nodes n
       SET status = 'archived', attributes = n.attributes || jsonb_build_object('dropped_in', v_ver)
     WHERE n.owner_id IS NULL AND n.kind IN ('actor_type', 'org_role') AND n.source = 'seed'
       AND NOT n.attributes ? 'dropped_in'
       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_rows) r
                        WHERE r ->> 'kind' = n.kind AND r ->> 'key' = n.name)
    RETURNING 1)
  SELECT count(*) INTO archived FROM arc;
END $$;

-- Düğümün aktör türü: açık alan, yoksa kind'dan.
CREATE OR REPLACE FUNCTION core.actor_type_of(p_kind text, p_attrs jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT coalesce(p_attrs ->> 'actor_type',
                  CASE p_kind WHEN 'person' THEN 'kisi' WHEN 'agent' THEN 'ai' WHEN 'org' THEN 'isletme' END)
$$;

-- İşi yapan kişi (org adına çalışırken). Ayar yoksa NULL: kişi kendi adına çalışıyor.
CREATE OR REPLACE FUNCTION core.current_actor() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$ SELECT NULLIF(current_setting('app.actor_id', true), '')::uuid $$;

-- Olaylara işi yapan kişi kendiliğinden yazılır (kim yaptı izi). Kod tek tek değişmez.
CREATE OR REPLACE FUNCTION core.events_actor_from_context() RETURNS trigger
LANGUAGE plpgsql SET search_path = core, pg_catalog AS $$
BEGIN
  IF NEW.actor_node_id IS NULL AND NEW.actor_kind = 'user' THEN
    NEW.actor_node_id := core.current_actor();
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS events_actor_from_context ON core.events;
CREATE TRIGGER events_actor_from_context BEFORE INSERT ON core.events
  FOR EACH ROW EXECUTE FUNCTION core.events_actor_from_context();

-- ---------------------------------------------------------------------------
-- 2. Üyelik: kişi -> org
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.org_members (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  org_id         uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  person_id      uuid REFERENCES core.nodes(id) ON DELETE CASCADE,            -- kabul edince
  role           text NOT NULL CHECK (role ~ '^[a-z][a-z0-9_]{1,39}$'),       -- org_role sözlüğünden
  label          text NOT NULL CHECK (length(label) BETWEEN 1 AND 40),        -- davet edenin verdiği ad
  status         text NOT NULL DEFAULT 'invited' CHECK (status IN ('invited', 'active', 'revoked')),
  token_hash     bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),
  invite_expires timestamptz,
  access_until   timestamptz,                                                 -- süreli erişim (muhasebeci)
  invited_by     uuid,                                                        -- denetim izi: bilerek FK yok
  created_at     timestamptz NOT NULL DEFAULT now(),
  accepted_at    timestamptz,
  revoked_at     timestamptz,
  CHECK (person_id IS NULL OR person_id <> org_id),
  CHECK (status = 'invited' OR token_hash IS NULL),
  CHECK (status <> 'invited' OR (token_hash IS NOT NULL AND invite_expires IS NOT NULL)),
  CHECK (status <> 'active' OR person_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS org_members_org_idx ON core.org_members (org_id) WHERE status <> 'revoked';
CREATE INDEX IF NOT EXISTS org_members_person_idx ON core.org_members (person_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS org_members_one_active ON core.org_members (org_id, person_id) WHERE status = 'active';
ALTER TABLE core.org_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.org_members FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS org_members_select ON core.org_members;
CREATE POLICY org_members_select ON core.org_members FOR SELECT TO n3_app, n3_worker
  USING (person_id = (SELECT core.current_owner()) OR org_id = (SELECT core.current_owner()));
GRANT SELECT ON core.org_members TO n3_app, n3_worker;

-- Rol tanımı (sözlükten, yalnız etkin).
CREATE OR REPLACE FUNCTION core.org_role_def(p_role text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'org_role' AND name = p_role AND status = 'active'
$$;

-- Bir kişinin org'daki geçerli üyeliği (etkin, süresi dolmamış). İç yardımcı.
CREATE OR REPLACE FUNCTION core.org_membership(p_org uuid, p_person uuid) RETURNS core.org_members
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT * FROM core.org_members
   WHERE org_id = p_org AND person_id = p_person AND status = 'active'
     AND (access_until IS NULL OR access_until > now())
$$;

-- Org adına çalışırken işi yapan kişinin rolü. current_owner org olmalı, current_actor üye olmalı.
CREATE OR REPLACE FUNCTION core.org_actor() RETURNS TABLE (org_id uuid, person_id uuid, role text, def jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.current_owner();
  v_me  uuid := core.current_actor();
  v_m   core.org_members;
BEGIN
  IF v_org IS NULL OR v_me IS NULL THEN
    RAISE EXCEPTION 'kurum adina calismiyorsun' USING ERRCODE = '42501';
  END IF;
  v_m := core.org_membership(v_org, v_me);
  IF v_m.id IS NULL OR NOT coalesce((core.org_role_def(v_m.role) ->> 'act_as')::boolean, false) THEN
    RAISE EXCEPTION 'bu kurum adina calisma yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN QUERY SELECT v_org, v_me, v_m.role, core.org_role_def(v_m.role);
END $$;

-- ---------------------------------------------------------------------------
-- 3. Kurum kurma, listeleme, adına çalışma
-- ---------------------------------------------------------------------------
-- Kişi kendi adına kurar (org adına çalışırken değil). Kurucu 'sahip' olur. Onay isteyen tür 'proposed' açılır.
-- Telefon doğrulaması uygulamada denetlenir (geliştirme ayarıyla birlikte). Bir kişinin en çok 20 org'u.
CREATE OR REPLACE FUNCTION core.org_create(p_type text, p_name text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_id     uuid := uuidv7();
  v_t      core.nodes;
  v_appr   boolean;
  v_role   uuid;
  v_name   text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g'));
BEGIN
  IF v_me IS NULL OR core.current_actor() IS NOT NULL
     OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = v_me AND owner_id = v_me AND kind = 'person') THEN
    RAISE EXCEPTION 'kurumu kisi kendi adina kurar' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_t FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'actor_type' AND name = p_type AND status = 'active'
     AND coalesce((attributes ->> 'org')::boolean, false);
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kurum turu gecersiz' USING ERRCODE = '22023';
  END IF;
  IF length(v_name) NOT BETWEEN 2 AND 120 OR core.has_hidden_chars(v_name) THEN
    RAISE EXCEPTION 'kurum adi 2-120 karakter olmali' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.org_members m JOIN core.nodes o ON o.id = m.org_id AND o.status <> 'archived'
       WHERE m.person_id = v_me AND m.role = 'sahip' AND m.status = 'active') >= 20 THEN
    RAISE EXCEPTION 'en cok 20 kurum kurulabilir' USING ERRCODE = '54000';
  END IF;
  -- Onay: türün kendisi ya da üst türü onay istiyorsa.
  SELECT coalesce((v_t.attributes ->> 'approval')::boolean, false)
      OR EXISTS (SELECT 1 FROM core.nodes p, jsonb_array_elements_text(coalesce(v_t.attributes -> 'parents', '[]')) k
                  WHERE p.owner_id IS NULL AND p.kind = 'actor_type' AND p.name = k
                    AND coalesce((p.attributes ->> 'approval')::boolean, false))
    INTO v_appr;
  SELECT id INTO v_role FROM core.nodes WHERE kind = 'role' AND name = 'personal' AND owner_id IS NULL;

  INSERT INTO core.nodes (id, owner_id, kind, name, attributes, visibility, status, source)
  VALUES (v_id, v_id, 'org', v_name, jsonb_build_object('actor_type', p_type), 'private',
          CASE WHEN v_appr THEN 'proposed' ELSE 'active' END, 'user');
  -- Org'un kendi kapsamındaki "kişisel" rol kenarı: hafıza ve işler bu kenara bağlanır (kişi düğümü gibi).
  INSERT INTO core.edges (owner_id, source_id, target_id, role) VALUES (v_id, v_id, v_role, 'holds_role');
  INSERT INTO core.org_members (org_id, person_id, role, label, status, accepted_at, invited_by)
  VALUES (v_id, v_me, 'sahip', 'Kurucu', 'active', now(), v_me);
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_id, 'user', v_me, 'app', 'inbound', 'org_created',
          jsonb_build_object('actor_type', p_type, 'approval', v_appr));
  RETURN v_id;
END $$;

-- Kişinin kurumları (kişi kendi adına çağırır).
CREATE OR REPLACE FUNCTION core.my_orgs()
RETURNS TABLE (org_id uuid, name text, actor_type text, type_label text, status text, member_id uuid,
               role text, role_label text, act_as boolean, manage boolean, access_until timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT o.id, o.name, core.actor_type_of(o.kind, o.attributes), t.attributes ->> 'label', o.status, m.id,
         m.role, r.attributes ->> 'label', coalesce((r.attributes ->> 'act_as')::boolean, false),
         coalesce((r.attributes ->> 'manage')::boolean, false), m.access_until
    FROM core.org_members m
    JOIN core.nodes o ON o.id = m.org_id AND o.kind = 'org' AND o.status <> 'archived'
    LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type'
                          AND t.name = core.actor_type_of(o.kind, o.attributes)
    LEFT JOIN core.nodes r ON r.owner_id IS NULL AND r.kind = 'org_role' AND r.name = m.role
   WHERE m.person_id = core.current_owner() AND core.current_actor() IS NULL
     AND m.status = 'active' AND (m.access_until IS NULL OR m.access_until > now())
   ORDER BY coalesce((r.attributes ->> 'rank')::int, 0) DESC, o.name
   LIMIT 50
$$;

-- Kişi bu org adına çalışabilir mi? Dönüş: rol anahtarı ya da NULL. Org etkin, üyelik geçerli, rol act_as.
CREATE OR REPLACE FUNCTION core.org_can_act(p_org uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT m.role FROM core.org_members m
    JOIN core.nodes o ON o.id = m.org_id AND o.owner_id = o.id AND o.kind = 'org' AND o.status = 'active'
   WHERE m.org_id = p_org AND m.person_id = core.current_owner() AND core.current_actor() IS NULL
     AND m.status = 'active' AND (m.access_until IS NULL OR m.access_until > now())
     AND coalesce((core.org_role_def(m.role) ->> 'act_as')::boolean, false)
$$;

-- ---------------------------------------------------------------------------
-- 4. Üyeler: davet, kabul, çıkarma, ayrılma (org adına çalışan yönetici yapar; kabul kişinin kendisi)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.org_invite(p_role text, p_label text, p_token_hash bytea, p_access_until timestamptz)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a    record;
  v_def  jsonb := core.org_role_def(p_role);
  v_id   uuid;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  IF NOT coalesce((v_a.def ->> 'manage')::boolean, false) THEN
    RAISE EXCEPTION 'uye davet etme yetkin yok' USING ERRCODE = '42501';
  END IF;
  IF v_def IS NULL THEN
    RAISE EXCEPTION 'rol gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (v_def ->> 'rank')::int > (v_a.def ->> 'rank')::int OR (p_role = 'sahip' AND v_a.role <> 'sahip') THEN
    RAISE EXCEPTION 'kendinden yuksek rolu davet edemezsin' USING ERRCODE = '42501';
  END IF;
  IF length(btrim(coalesce(p_label, ''))) NOT BETWEEN 1 AND 40 OR core.has_hidden_chars(p_label)
     OR p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
    RAISE EXCEPTION 'davet gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_access_until IS NOT NULL AND (p_access_until <= now() OR p_access_until > now() + interval '400 days') THEN
    RAISE EXCEPTION 'erisim suresi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.org_members WHERE org_id = v_a.org_id AND status <> 'revoked') >= 100 THEN
    RAISE EXCEPTION 'en cok 100 uye' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.org_members (org_id, role, label, status, token_hash, invite_expires, access_until, invited_by)
  VALUES (v_a.org_id, p_role, btrim(p_label), 'invited', p_token_hash, now() + interval '7 days', p_access_until,
          v_a.person_id)
  RETURNING id INTO v_id;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_a.org_id, 'user', 'app', 'internal', 'org_member_invited', jsonb_build_object('member', v_id, 'role', p_role));
  RETURN v_id;
END $$;

-- Davet bağlantısı: hangi kurum, hangi rol (kabul etmeden önce gösterilir).
CREATE OR REPLACE FUNCTION core.org_invite_peek(p_token_hash bytea)
RETURNS TABLE (org_name text, type_label text, label text, role text, role_label text, help text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT o.name, t.attributes ->> 'label', m.label, m.role, r.attributes ->> 'label', r.attributes ->> 'help'
    FROM core.org_members m
    JOIN core.nodes o ON o.id = m.org_id AND o.status <> 'archived'
    LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type' AND t.name = core.actor_type_of(o.kind, o.attributes)
    LEFT JOIN core.nodes r ON r.owner_id IS NULL AND r.kind = 'org_role' AND r.name = m.role
   WHERE m.token_hash = p_token_hash AND m.status = 'invited' AND m.invite_expires > now()
$$;

-- Kişi kendi adına kabul eder. Zaten üyeyse hata.
CREATE OR REPLACE FUNCTION core.org_invite_accept(p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_m  core.org_members;
BEGIN
  IF v_me IS NULL OR core.current_actor() IS NOT NULL
     OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = v_me AND owner_id = v_me AND kind = 'person') THEN
    RAISE EXCEPTION 'daveti kisi kendi adina kabul eder' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_m FROM core.org_members
   WHERE token_hash = p_token_hash AND status = 'invited' AND invite_expires > now() FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'davet gecersiz ya da suresi dolmus' USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM core.org_members WHERE org_id = v_m.org_id AND person_id = v_me AND status = 'active') THEN
    RAISE EXCEPTION 'zaten bu kurumun uyesisin' USING ERRCODE = '23505';
  END IF;
  UPDATE core.org_members SET person_id = v_me, status = 'active', token_hash = NULL, accepted_at = now()
   WHERE id = v_m.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_m.org_id, 'user', v_me, 'app', 'inbound', 'org_member_joined',
          jsonb_build_object('member', v_m.id, 'role', v_m.role));
  RETURN v_m.org_id;
END $$;

-- Son sahip ayrılamaz ve çıkarılamaz (kurum sahipsiz kalmaz).
CREATE OR REPLACE FUNCTION core.org_last_owner(p_member core.org_members) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p_member.role = 'sahip' AND p_member.status = 'active'
     AND NOT EXISTS (SELECT 1 FROM core.org_members
                      WHERE org_id = p_member.org_id AND role = 'sahip' AND status = 'active' AND id <> p_member.id)
$$;

-- Yönetici (org adına) çıkarır ya da daveti geri alır: kendinden yüksek rolü çıkaramaz.
CREATE OR REPLACE FUNCTION core.org_member_revoke(p_member uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a record;
  v_m core.org_members;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  SELECT * INTO v_m FROM core.org_members WHERE id = p_member AND org_id = v_a.org_id AND status <> 'revoked' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'uye bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF NOT coalesce((v_a.def ->> 'manage')::boolean, false)
     OR coalesce((core.org_role_def(v_m.role) ->> 'rank')::int, 0) > (v_a.def ->> 'rank')::int
     OR (v_m.role = 'sahip' AND v_a.role <> 'sahip') THEN
    RAISE EXCEPTION 'bu uyeyi cikarma yetkin yok' USING ERRCODE = '42501';
  END IF;
  IF core.org_last_owner(v_m) THEN
    RAISE EXCEPTION 'son sahip cikarilamaz; once sahipligi devret' USING ERRCODE = '23514';
  END IF;
  UPDATE core.org_members SET status = 'revoked', token_hash = NULL, revoked_at = now() WHERE id = v_m.id;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_a.org_id, 'user', 'app', 'internal', 'org_member_revoked', jsonb_build_object('member', v_m.id));
END $$;

-- Kişi kendi adına ayrılır.
CREATE OR REPLACE FUNCTION core.org_leave(p_org uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_m  core.org_members;
BEGIN
  IF core.current_actor() IS NOT NULL THEN
    RAISE EXCEPTION 'once kendi hesabina don' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_m FROM core.org_members WHERE org_id = p_org AND person_id = v_me AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bu kurumun uyesi degilsin' USING ERRCODE = 'P0002';
  END IF;
  IF core.org_last_owner(v_m) THEN
    RAISE EXCEPTION 'son sahip ayrilamaz; once sahipligi devret' USING ERRCODE = '23514';
  END IF;
  UPDATE core.org_members SET status = 'revoked', revoked_at = now() WHERE id = v_m.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (p_org, 'user', v_me, 'app', 'inbound', 'org_member_left', jsonb_build_object('member', v_m.id));
END $$;

-- Org adına çalışan üye: üyeler ve davetler. Kişinin adı yalnız kayıtlı adıysa gösterilir.
CREATE OR REPLACE FUNCTION core.org_members_list()
RETURNS TABLE (id uuid, label text, person_name text, role text, role_label text, rank integer, status text,
               is_me boolean, invite_expires timestamptz, access_until timestamptz, accepted_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  RETURN QUERY
  SELECT m.id, m.label, CASE WHEN p.name IS NOT NULL AND p.name <> 'Misafir' THEN p.name END,
         m.role, r.attributes ->> 'label', coalesce((r.attributes ->> 'rank')::int, 0), m.status,
         m.person_id = v_a.person_id, m.invite_expires, m.access_until, m.accepted_at
    FROM core.org_members m
    LEFT JOIN core.nodes p ON p.id = m.person_id AND p.kind = 'person'
    LEFT JOIN core.nodes r ON r.owner_id IS NULL AND r.kind = 'org_role' AND r.name = m.role
   WHERE m.org_id = v_a.org_id AND m.status <> 'revoked'
     AND (m.status = 'active' OR m.invite_expires > now())
   ORDER BY m.status = 'active' DESC, coalesce((r.attributes ->> 'rank')::int, 0) DESC, m.created_at;
END $$;

REVOKE ALL ON FUNCTION core.actor_seed(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_role_def(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_membership(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_actor() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_create(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.my_orgs() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_can_act(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_invite(text, text, bytea, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_invite_peek(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_invite_accept(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_last_owner(core.org_members) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_member_revoke(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_leave(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_members_list() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.actor_type_of(text, jsonb) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.current_actor() TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.org_create(text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.my_orgs() TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_can_act(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_actor() TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_invite(text, text, bytea, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_invite_peek(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_invite_accept(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_member_revoke(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_leave(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_members_list() TO n3_app;

SELECT * FROM core.actor_seed(:'actors'::jsonb);

COMMIT;
