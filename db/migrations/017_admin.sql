-- =============================================================================
-- 017 — Platform yönetimi: yöneticiler, şikayet kuyruğu, içerik kaldırma ve itiraz, dört göz onayı,
-- değiştirilemez denetim izi, katalog ve maliyet özetleri.
--
-- Yönetici ayrı bir roldür; kullanıcı verisini varsayılan olarak görmez. Yalnız aşağıdaki SECURITY
-- DEFINER fonksiyonlarla, kendi yetki alanında (roles) çalışır ve her eylemi core.admin_log'a yazılır.
-- core.admin_log yalnız eklenebilir: güncelleme ve silme süper kullanıcı dışında herkese yasaktır
-- (n3_admin dahil; SECURITY DEFINER fonksiyonlar da değiştiremez).
--
-- Yetki alanları: trust (şikayet, kaldırma, itiraz), catalog (türler), finance (maliyet), owner (yönetici
-- listesi). Toplu ve geri dönüşü zor işler (bir kullanıcının tüm sayfalarını kaldırma) iki ayrı yöneticinin
-- onayıyla çalışır: biri ister, başka biri onaylar (core.admin_request / core.admin_approve).
--
-- İlk yönetici yalnız veritabanından eklenir (uygulamada kimse kendini yönetici yapamaz):
--   sudo -u postgres psql -p 5436 -d n3_dev -c "SELECT core.admin_grant('<kişi node id>', '{trust,catalog,finance,owner}')"
--
-- Çalıştırma (016'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/017_admin.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- Yöneticiler
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.admins (
  node_id    uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  roles      text[] NOT NULL CHECK (cardinality(roles) BETWEEN 1 AND 4
                AND roles <@ ARRAY['trust', 'catalog', 'finance', 'owner']),
  created_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz
);
ALTER TABLE core.admins ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.admins FORCE ROW LEVEL SECURITY;
-- uygulama bu tabloyu okuyamaz; yalnız core.admin_me()

-- ---------------------------------------------------------------------------
-- Denetim izi: yalnız eklenebilir (süper kullanıcı dışında kimse değiştiremez)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.admin_log (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  admin_id    uuid NOT NULL,
  action      text NOT NULL CHECK (action ~ '^[a-z_.]{3,40}$'),
  target_kind text,
  target_id   uuid,
  reason      text CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 300),
  payload     jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (pg_column_size(payload) < 4096),
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS admin_log_time_idx ON core.admin_log (created_at DESC);
CREATE INDEX IF NOT EXISTS admin_log_target_idx ON core.admin_log (target_id) WHERE target_id IS NOT NULL;
ALTER TABLE core.admin_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.admin_log FORCE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION core.forbid_any_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT rolsuper FROM pg_roles WHERE rolname = session_user) THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
  END IF;
  RAISE EXCEPTION '% tablosu yalnizca eklenebilir (% yasak)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;
DROP TRIGGER IF EXISTS admin_log_append_only ON core.admin_log;
CREATE TRIGGER admin_log_append_only BEFORE UPDATE OR DELETE ON core.admin_log
  FOR EACH ROW EXECUTE FUNCTION core.forbid_any_mutation();

-- Süper kullanıcı: yönetici ekle / alanlarını değiştir / çıkar (uygulamaya açılmaz).
CREATE OR REPLACE FUNCTION core.admin_grant(p_node uuid, p_roles text[]) RETURNS void
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  INSERT INTO core.admins (node_id, roles) VALUES (p_node, p_roles)
  ON CONFLICT (node_id) DO UPDATE SET roles = EXCLUDED.roles, revoked_at = NULL;
  INSERT INTO core.admin_log (admin_id, action, target_kind, target_id, payload)
  VALUES (p_node, 'admin.grant', 'person', p_node, jsonb_build_object('roles', p_roles, 'by', session_user));
END $$;
CREATE OR REPLACE FUNCTION core.admin_revoke(p_node uuid) RETURNS void
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.admins SET revoked_at = now() WHERE node_id = p_node AND revoked_at IS NULL;
  INSERT INTO core.admin_log (admin_id, action, target_kind, target_id, payload)
  VALUES (p_node, 'admin.revoke', 'person', p_node, jsonb_build_object('by', session_user));
END $$;

-- Oturumdaki kişinin yönetici alanları (yönetici değilse boş).
CREATE OR REPLACE FUNCTION core.admin_me() RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce((SELECT roles FROM core.admins WHERE node_id = core.current_owner() AND revoked_at IS NULL), '{}')
$$;

-- İç: bu alanda yönetici mi? Değilse hata.
CREATE OR REPLACE FUNCTION core.admin_need(p_role text) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL OR NOT EXISTS (SELECT 1 FROM core.admins WHERE node_id = v_me AND revoked_at IS NULL
                                   AND p_role = ANY (roles)) THEN
    RAISE EXCEPTION 'yonetici yetkisi yok' USING ERRCODE = '42501';
  END IF;
  RETURN v_me;
END $$;

CREATE OR REPLACE FUNCTION core.admin_write_log(p_admin uuid, p_action text, p_kind text, p_target uuid,
                                                p_reason text, p_payload jsonb) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  INSERT INTO core.admin_log (admin_id, action, target_kind, target_id, reason, payload)
  VALUES (p_admin, p_action, p_kind, p_target, p_reason, coalesce(p_payload, '{}'::jsonb));
$$;

-- ---------------------------------------------------------------------------
-- Şikayet ve itiraz
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.reports (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  reporter_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  target_kind  text NOT NULL CHECK (target_kind IN ('listing', 'review')),
  target_id    uuid NOT NULL,
  target_owner uuid REFERENCES core.nodes(id) ON DELETE CASCADE,
  reason       text NOT NULL CHECK (reason IN ('misleading', 'fake', 'inappropriate', 'fraud', 'other', 'appeal')),
  note         text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 300),
  status       text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'actioned', 'dismissed')),
  decided_by   uuid,
  decision     text CHECK (decision IS NULL OR length(decision) BETWEEN 1 AND 300),
  decided_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reports_open_idx ON core.reports (created_at) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS reports_target_idx ON core.reports (target_id);
CREATE UNIQUE INDEX IF NOT EXISTS reports_one_open ON core.reports (reporter_id, target_id) WHERE status = 'open';
ALTER TABLE core.reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.reports FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS reports_select ON core.reports;
CREATE POLICY reports_select ON core.reports FOR SELECT TO n3_app, n3_worker
  USING (reporter_id = (SELECT core.current_owner()));     -- kişi yalnız kendi şikayetini görür
GRANT SELECT ON core.reports TO n3_app;

-- Kullanıcı: herkese açık bir sayfayı ya da yorumu şikayet eder (kendi içeriğini değil; günde en çok 10).
-- İçerik sahibi: kaldırılan sayfası için itiraz (reason = 'appeal').
CREATE OR REPLACE FUNCTION core.report_content(p_kind text, p_target uuid, p_reason text, p_note text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_owner uuid;
  v_id    uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF p_kind = 'listing' THEN
    SELECT owner_id INTO v_owner FROM core.nodes WHERE id = p_target AND kind = 'listing'
       AND (visibility = 'public' OR owner_id = v_me);
  ELSIF p_kind = 'review' THEN
    SELECT reviewer_id INTO v_owner FROM core.reviews WHERE id = p_target AND status = 'visible';
  END IF;
  IF v_owner IS NULL THEN
    RAISE EXCEPTION 'icerik bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_reason = 'appeal' THEN
    IF p_kind <> 'listing' OR v_owner <> v_me OR NOT EXISTS (
         SELECT 1 FROM core.nodes WHERE id = p_target AND attributes ? 'moderation') THEN
      RAISE EXCEPTION 'itiraz yalniz kaldirilan kendi sayfan icin' USING ERRCODE = '22023';
    END IF;
  ELSIF v_owner = v_me THEN
    RAISE EXCEPTION 'kendi icerigini sikayet edemezsin' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.reports WHERE reporter_id = v_me AND created_at > now() - interval '1 day') >= 10 THEN
    RAISE EXCEPTION 'gunluk sikayet siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.reports (reporter_id, target_kind, target_id, target_owner, reason, note)
  VALUES (v_me, p_kind, p_target, v_owner, p_reason, p_note)
  ON CONFLICT (reporter_id, target_id) WHERE status = 'open' DO UPDATE SET note = coalesce(EXCLUDED.note, core.reports.note)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Yönetici (trust): açık şikayetler, hedefin özetiyle; aynı hedefe gelen şikayet sayısı önce.
DROP FUNCTION IF EXISTS core.admin_reports(integer);
CREATE OR REPLACE FUNCTION core.admin_reports(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, target_kind text, target_id uuid, target_owner uuid, reason text, note text,
               created_at timestamptz, same_target bigint, title text, summary text, hidden boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY
  SELECT r.id, r.target_kind, r.target_id, r.target_owner, r.reason, r.note, r.created_at,
         count(*) OVER (PARTITION BY r.target_id),
         CASE r.target_kind WHEN 'listing' THEN n.name ELSE 'Yorum · ' || v.rating || '/5' END,
         CASE r.target_kind WHEN 'listing' THEN left(coalesce(n.attributes ->> 'intro', n.attributes ->> 'topic', ''), 200)
                            ELSE left(coalesce(v.note, ''), 200) END,
         CASE r.target_kind WHEN 'listing' THEN n.attributes ? 'moderation' ELSE v.status = 'removed' END
    FROM core.reports r
    LEFT JOIN core.nodes n ON r.target_kind = 'listing' AND n.id = r.target_id
    LEFT JOIN core.reviews v ON r.target_kind = 'review' AND v.id = r.target_id
   WHERE r.status = 'open'
   ORDER BY r.reason = 'appeal' DESC, count(*) OVER (PARTITION BY r.target_id) DESC, r.created_at
   LIMIT greatest(1, least(p_limit, 200));
END $$;

-- Yönetici (trust): şikayeti karara bağla. remove: içeriği kaldırır (sayfa arşivlenir ve yeniden
-- yayınlanamaz; yorum gizlenir); dismiss: dokunmaz; restore: itirazı kabul eder, sayfayı geri açar.
-- Gerekçe zorunlu; içerik sahibine bildirim olayı yazılır; aynı hedefin açık şikayetleri birlikte kapanır.
CREATE OR REPLACE FUNCTION core.admin_decide_report(p_report uuid, p_action text, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  r    core.reports%ROWTYPE;
  v_st text;
BEGIN
  IF p_action NOT IN ('remove', 'dismiss', 'restore') OR length(coalesce(p_reason, '')) < 3 THEN
    RAISE EXCEPTION 'karar ve gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO r FROM core.reports WHERE id = p_report AND status = 'open' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sikayet bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF r.target_owner = v_me OR r.reporter_id = v_me THEN
    RAISE EXCEPTION 'kendi isinde karar veremezsin' USING ERRCODE = '42501';
  END IF;
  -- itirazi, kaldirma kararini veren yonetici degil baska biri inceler
  IF r.reason = 'appeal' AND v_me IN (
       SELECT x.decided_by FROM core.nodes n JOIN core.reports x ON x.id = (n.attributes #>> '{moderation,report}')::uuid
        WHERE n.id = r.target_id
       UNION
       SELECT q.decided_by FROM core.nodes n JOIN core.admin_requests q ON q.id = (n.attributes #>> '{moderation,request}')::uuid
        WHERE n.id = r.target_id) THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli: itirazi kaldiran yonetici inceleyemez' USING ERRCODE = '42501';
  END IF;
  IF p_action = 'remove' THEN
    IF r.target_kind = 'listing' THEN
      UPDATE core.nodes SET status = 'archived', visibility = 'private',
             attributes = attributes || jsonb_build_object('moderation',
               jsonb_build_object('reason', p_reason, 'at', now(), 'report', r.id))
       WHERE id = r.target_id;
    ELSE
      UPDATE core.reviews SET status = 'removed' WHERE id = r.target_id;
    END IF;
  ELSIF p_action = 'restore' THEN
    IF r.target_kind <> 'listing' THEN
      RAISE EXCEPTION 'geri acma yalniz sayfa icin' USING ERRCODE = '22023';
    END IF;
    UPDATE core.nodes SET status = 'active', visibility = 'public', attributes = attributes - 'moderation'
     WHERE id = r.target_id AND attributes ? 'moderation';
  END IF;
  v_st := CASE p_action WHEN 'dismiss' THEN 'dismissed' ELSE 'actioned' END;
  UPDATE core.reports SET status = v_st, decided_by = v_me, decision = p_reason, decided_at = now()
   WHERE target_id = r.target_id AND status = 'open'
     AND (p_action <> 'restore' OR id = r.id);     -- itiraz kabulü diğer şikayetleri kapatmaz
  PERFORM core.admin_write_log(v_me, 'report.' || p_action, r.target_kind, r.target_id, p_reason,
                               jsonb_build_object('report', r.id, 'reason', r.reason));
  IF p_action <> 'dismiss' AND r.target_owner IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (r.target_owner, 'system', 'platform', 'inbound', 'moderation_' || p_action,
            jsonb_build_object('target_kind', r.target_kind, 'target_id', r.target_id, 'reason', p_reason));
  END IF;
  RETURN v_st;
END $$;

-- ---------------------------------------------------------------------------
-- Dört göz: toplu / geri dönüşü zor işler. Biri ister, başka bir yönetici onaylar; onayla çalışır.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.admin_requests (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  action       text NOT NULL CHECK (action IN ('user.suspend_pages')),
  target_id    uuid NOT NULL,
  reason       text NOT NULL CHECK (length(reason) BETWEEN 3 AND 300),
  requested_by uuid NOT NULL,
  status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'executed', 'rejected')),
  decided_by   uuid,
  decided_at   timestamptz,
  result       jsonb,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (decided_by IS NULL OR decided_by <> requested_by)
);
CREATE UNIQUE INDEX IF NOT EXISTS admin_requests_one_pending ON core.admin_requests (action, target_id) WHERE status = 'pending';
ALTER TABLE core.admin_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.admin_requests FORCE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION core.admin_request(p_action text, p_target uuid, p_reason text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  v_id uuid;
BEGIN
  IF p_target = v_me THEN
    RAISE EXCEPTION 'kendi hesabin icin istek acamazsin' USING ERRCODE = '42501';
  END IF;
  INSERT INTO core.admin_requests (action, target_id, reason, requested_by) VALUES (p_action, p_target, p_reason, v_me)
  RETURNING id INTO v_id;
  PERFORM core.admin_write_log(v_me, 'request.open', 'person', p_target, p_reason, jsonb_build_object('request', v_id, 'action', p_action));
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION core.admin_approve(p_request uuid, p_accept boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('trust');
  q    core.admin_requests%ROWTYPE;
  v_n  integer := 0;
BEGIN
  SELECT * INTO q FROM core.admin_requests WHERE id = p_request AND status = 'pending' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'istek bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF q.requested_by = v_me OR q.target_id = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli' USING ERRCODE = '42501';
  END IF;
  IF NOT p_accept THEN
    UPDATE core.admin_requests SET status = 'rejected', decided_by = v_me, decided_at = now() WHERE id = q.id;
    PERFORM core.admin_write_log(v_me, 'request.reject', 'person', q.target_id, q.reason, jsonb_build_object('request', q.id));
    RETURN 'rejected';
  END IF;
  IF q.action = 'user.suspend_pages' THEN
    UPDATE core.nodes SET status = 'archived', visibility = 'private',
           attributes = attributes || jsonb_build_object('moderation',
             jsonb_build_object('reason', q.reason, 'at', now(), 'request', q.id))
     WHERE owner_id = q.target_id AND kind = 'listing' AND status = 'active';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (q.target_id, 'system', 'platform', 'inbound', 'moderation_suspend',
            jsonb_build_object('reason', q.reason, 'pages', v_n));
  END IF;
  UPDATE core.admin_requests SET status = 'executed', decided_by = v_me, decided_at = now(),
         result = jsonb_build_object('pages', v_n) WHERE id = q.id;
  PERFORM core.admin_write_log(v_me, 'request.execute', 'person', q.target_id, q.reason,
                               jsonb_build_object('request', q.id, 'action', q.action, 'pages', v_n));
  RETURN 'executed';
END $$;

CREATE OR REPLACE FUNCTION core.admin_pending_requests()
RETURNS TABLE (id uuid, action text, target_id uuid, reason text, mine boolean, created_at timestamptz, pages bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('trust');
BEGIN
  RETURN QUERY SELECT q.id, q.action, q.target_id, q.reason, q.requested_by = v_me, q.created_at,
         (SELECT count(*) FROM core.nodes n WHERE n.owner_id = q.target_id AND n.kind = 'listing' AND n.status = 'active')
    FROM core.admin_requests q WHERE q.status = 'pending' ORDER BY q.created_at LIMIT 50;
END $$;

-- ---------------------------------------------------------------------------
-- Özetler: pazar sağlığı (owner/trust), maliyet (finance), katalog (catalog), denetim izi
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_stats() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_roles text[] := core.admin_me();
  out     jsonb;
BEGIN
  IF cardinality(v_roles) = 0 THEN
    RAISE EXCEPTION 'yonetici yetkisi yok' USING ERRCODE = '42501';
  END IF;
  out := jsonb_build_object(
    'people', (SELECT count(*) FROM core.nodes WHERE kind = 'person' AND owner_id = id),
    'pages_live', (SELECT count(*) FROM core.nodes WHERE kind = 'listing' AND status = 'active'
                     AND attributes ->> 'kind' = 'offer_booking' AND (attributes ->> 'expires_at')::timestamptz > now()),
    'pages_removed', (SELECT count(*) FROM core.nodes WHERE kind = 'listing' AND attributes ? 'moderation'),
    'intents_24h', (SELECT count(*) FROM core.intents WHERE created_at > now() - interval '1 day'),
    'bookings_24h', (SELECT count(*) FROM core.bookings WHERE created_at > now() - interval '1 day'),
    'reports_open', (SELECT count(*) FROM core.reports WHERE status = 'open'),
    'requests_pending', (SELECT count(*) FROM core.admin_requests WHERE status = 'pending'));
  IF 'finance' = ANY (v_roles) OR 'owner' = ANY (v_roles) THEN
    out := out || jsonb_build_object('llm', (
      SELECT coalesce(jsonb_agg(x ORDER BY x ->> 'provider'), '[]'::jsonb) FROM (
        SELECT jsonb_build_object('provider', coalesce(provider, '-'), 'calls', count(*),
                 'cost_usd', round(coalesce(sum(cost_usd), 0), 4),
                 'failed', count(*) FILTER (WHERE status <> 'ok'),
                 'users', count(DISTINCT owner_id)) AS x
          FROM core.llm_calls WHERE created_at > now() - interval '1 day' GROUP BY provider) s));
  END IF;
  RETURN out;
END $$;

-- Katalog (catalog): yeni (emerging) türler, kullanıcı sayısıyla. Onay: ortak listeye al; arşivle.
CREATE OR REPLACE FUNCTION core.admin_types(p_limit integer DEFAULT 50)
RETURNS TABLE (key text, label text, tier text, users bigint, parents jsonb, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY SELECT c.key, c.label, c.tier, c.users, c.parents, c.created_at FROM core.catalog_types c
   WHERE c.status = 'active' AND c.tier = 'emerging' LIMIT greatest(1, least(p_limit, 200));
END $$;

CREATE OR REPLACE FUNCTION core.admin_type_decide(p_key text, p_action text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('catalog');
  v_id uuid;
BEGIN
  SELECT id INTO v_id FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_key AND status = 'active';
  IF v_id IS NULL OR p_action NOT IN ('share', 'archive') THEN
    RAISE EXCEPTION 'tur bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_action = 'share' THEN
    UPDATE core.nodes SET attributes = attributes || '{"tier": "shared"}' WHERE id = v_id;
  ELSE
    PERFORM core.catalog_archive('type', p_key);
  END IF;
  PERFORM core.admin_write_log(v_me, 'type.' || p_action, 'type', v_id, p_reason, jsonb_build_object('key', p_key));
END $$;

-- Denetim izi (owner): son kayıtlar.
CREATE OR REPLACE FUNCTION core.admin_log_tail(p_limit integer DEFAULT 50)
RETURNS TABLE (action text, target_kind text, reason text, mine boolean, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  PERFORM core.admin_need('owner');
  RETURN QUERY SELECT l.action, l.target_kind, l.reason, l.admin_id = v_me, l.created_at FROM core.admin_log l
   ORDER BY l.created_at DESC LIMIT greatest(1, least(p_limit, 200));
END $$;

-- İçerik sahibi: kaldırılan sayfasının gerekçesi (itiraz için).
CREATE OR REPLACE FUNCTION core.my_moderation(p_listing uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes -> 'moderation' || jsonb_build_object('appeal_open', EXISTS (
           SELECT 1 FROM core.reports r WHERE r.target_id = p_listing AND r.reason = 'appeal' AND r.status = 'open'))
    FROM core.nodes WHERE id = p_listing AND owner_id = core.current_owner() AND attributes ? 'moderation'
$$;

-- Yetkiler: uygulamaya yalnız fonksiyonlar açılır; tablolar kapalı.
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY[
    'core.admin_me()', 'core.report_content(text, uuid, text, text)', 'core.admin_reports(integer)',
    'core.admin_decide_report(uuid, text, text)', 'core.admin_request(text, uuid, text)',
    'core.admin_approve(uuid, boolean)', 'core.admin_pending_requests()', 'core.admin_stats()',
    'core.admin_types(integer)', 'core.admin_type_decide(text, text, text)', 'core.admin_log_tail(integer)',
    'core.my_moderation(uuid)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
  FOREACH f IN ARRAY ARRAY['core.admin_grant(uuid, text[])', 'core.admin_revoke(uuid)', 'core.admin_need(text)',
                           'core.admin_write_log(uuid, text, text, uuid, text, jsonb)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
  END LOOP;
END $$;

COMMIT;
