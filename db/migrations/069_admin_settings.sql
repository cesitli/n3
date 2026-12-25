-- =============================================================================
-- 069 — Yönetim: kullanıcılar ve ayarlar (017 ve 055'in ekrandan yürüyen kısmı).
--
-- Yöneticiler, hizmet kredisi politikası ve fiyatlar bugüne dek yalnız psql ile açılıyordu. Bu dosya
-- /yonetim/ayarlar ekranının okuma ve yazma fonksiyonlarını ekler; kurallar aynı kalır:
--   * Yönetici ekleme, rollerini değiştirme ve çıkarma yalnız `owner` yetkisiyle. Kimse kendi yetkisini
--     değiştiremez: hem kendine finans yetkisi veremez hem son `owner` yanlışlıkla kaybolmaz. İlk yönetici yine
--     yalnız veritabanından eklenir (017 core.admin_grant).
--   * Yönetici kullanıcı verisini görmez: arama yalnız tam telefon numarasının özeti (HMAC) ya da hesap
--     kimliğiyle tek kişi döndürür; ada göre arama ve kullanıcı listesi yoktur. Her arama denetim izine yazılır
--     (numara yazılmaz).
--   * Fiyat ve politika iki kişiyle açılır (055): öneren onaylayamaz. `core.admin_setting_decide` buna "gördüğüm
--     öneri bu mu" denetimini ekler: onaylayan bakarken öneri değiştiyse karar verilmez (N3A01).
--   * Fiyat kalemleri sahipsiz `price` düğümlerinden okunur; yeni kalem için bu dosya ve ekran değişmez.
--
-- Hata kodları (SQLSTATE): N3A01 öneri bu arada değişti, N3A02 kişinin telefonu doğrulanmamış.
--
-- Çalıştırma (depo klasöründen, 055'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/069_admin_settings.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Yöneticiler (owner)
-- ---------------------------------------------------------------------------
-- İç: kişinin görünen adı (ad yazmamışsa NULL).
CREATE OR REPLACE FUNCTION core.admin_name(p_node uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN name <> 'Misafir' THEN left(name, 80) END FROM core.nodes WHERE id = p_node AND kind = 'person'
$$;

-- İç: yönetici yapılabilir mi? Etkin, telefonu doğrulanmış kişi hesabı.
CREATE OR REPLACE FUNCTION core.admin_eligible(p_node uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM core.nodes n JOIN core.identities i ON i.owner_id = n.id
                  WHERE n.id = p_node AND n.owner_id = n.id AND n.kind = 'person' AND n.status = 'active'
                    AND i.kind = 'phone' AND i.verified_at IS NOT NULL)
$$;

CREATE OR REPLACE FUNCTION core.admin_list()
RETURNS TABLE (id uuid, name text, roles text[], mine boolean, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('owner');
BEGIN
  RETURN QUERY SELECT a.node_id, core.admin_name(a.node_id), a.roles, a.node_id = v_me, a.created_at
    FROM core.admins a WHERE a.revoked_at IS NULL ORDER BY a.created_at, a.node_id;
END $$;

-- Tek kişi arama: telefon özeti ya da hesap kimliği (yalnız biri). Bulunamazsa satır dönmez; arama yine kayda geçer.
CREATE OR REPLACE FUNCTION core.admin_lookup(p_phone_hmac bytea, p_id uuid)
RETURNS TABLE (id uuid, name text, eligible boolean, roles text[], mine boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('owner');
  v_id uuid;
BEGIN
  IF num_nonnulls(p_phone_hmac, p_id) <> 1 THEN
    RAISE EXCEPTION 'telefon ya da hesap kimligi gerekir' USING ERRCODE = '22023';
  END IF;
  IF p_id IS NOT NULL THEN
    SELECT n.id INTO v_id FROM core.nodes n WHERE n.id = p_id AND n.owner_id = n.id AND n.kind = 'person' AND n.status = 'active';
  ELSE
    SELECT n.id INTO v_id FROM core.identities i JOIN core.nodes n ON n.id = i.owner_id
     WHERE i.kind = 'phone' AND i.value_hmac = p_phone_hmac AND i.verified_at IS NOT NULL
       AND n.owner_id = n.id AND n.kind = 'person' AND n.status = 'active';
  END IF;
  PERFORM core.admin_write_log(v_me, 'admin.lookup', 'person', v_id, NULL,
            jsonb_build_object('via', CASE WHEN p_id IS NULL THEN 'phone' ELSE 'id' END, 'found', v_id IS NOT NULL));
  IF v_id IS NULL THEN
    RETURN;
  END IF;
  RETURN QUERY SELECT v_id, core.admin_name(v_id), core.admin_eligible(v_id),
         coalesce((SELECT a.roles FROM core.admins a WHERE a.node_id = v_id AND a.revoked_at IS NULL), '{}'), v_id = v_me;
END $$;

-- Rolleri ayarla: yeni kişi ekler, var olanı değiştirir; boş liste yöneticiliği kaldırır.
CREATE OR REPLACE FUNCTION core.admin_set_roles(p_node uuid, p_roles text[], p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid;
  v_new   text[] := ARRAY(SELECT DISTINCT r FROM unnest(coalesce(p_roles, '{}')) r ORDER BY r);
  v_old   text[];
  v_what  text;
BEGIN
  -- Yetki değişiklikleri sırayla; yetki kilitten sonra denetlenir (iki owner birbirini aynı anda çıkaramaz).
  PERFORM pg_advisory_xact_lock(hashtextextended('n3.admins', 0));
  v_me := core.admin_need('owner');
  IF p_node = v_me THEN
    RAISE EXCEPTION 'kendi yetkini degistiremezsin' USING ERRCODE = '42501';
  END IF;
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  IF NOT v_new <@ ARRAY['trust', 'catalog', 'finance', 'owner'] OR array_position(v_new, NULL) IS NOT NULL THEN
    RAISE EXCEPTION 'bilinmeyen yetki' USING ERRCODE = '22023';
  END IF;
  SELECT a.roles INTO v_old FROM core.admins a WHERE a.node_id = p_node AND a.revoked_at IS NULL;
  IF cardinality(v_new) = 0 THEN
    IF v_old IS NULL THEN
      RAISE EXCEPTION 'yonetici bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    UPDATE core.admins SET revoked_at = now() WHERE node_id = p_node;
    v_what := 'revoke';
  ELSE
    IF v_old <@ v_new AND v_new <@ v_old THEN
      RETURN 'unchanged';
    END IF;
    IF v_old IS NULL AND NOT EXISTS (SELECT 1 FROM core.nodes n WHERE n.id = p_node AND n.owner_id = n.id AND n.kind = 'person') THEN
      RAISE EXCEPTION 'kisi bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    -- Yetki azaltmak her zaman mümkün; yeni yetki yalnız telefonu doğrulanmış hesaba.
    IF NOT v_new <@ coalesce(v_old, '{}') AND NOT core.admin_eligible(p_node) THEN
      RAISE EXCEPTION 'telefonu dogrulanmamis' USING ERRCODE = 'N3A02';
    END IF;
    INSERT INTO core.admins (node_id, roles) VALUES (p_node, v_new)
    ON CONFLICT (node_id) DO UPDATE SET roles = EXCLUDED.roles, revoked_at = NULL;
    v_what := CASE WHEN v_old IS NULL THEN 'grant' ELSE 'update' END;
  END IF;
  PERFORM core.admin_write_log(v_me, 'admin.' || v_what, 'person', p_node, btrim(p_reason),
                               jsonb_build_object('roles', v_new, 'before', coalesce(v_old, '{}')));
  RETURN v_what;
END $$;

-- ---------------------------------------------------------------------------
-- 2. Fiyat ve kredi politikası (finance)
-- ---------------------------------------------------------------------------
-- İç: bekleyen öneri, öneren adıyla. `at` onayda aynen geri gelir (gördüğüm öneri bu mu).
CREATE OR REPLACE FUNCTION core.admin_pending(p_attrs jsonb, p_me uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN p_attrs ? 'pending' THEN
    (p_attrs -> 'pending') - 'by' || jsonb_build_object(
      'by_name', core.admin_name((p_attrs #>> '{pending,by}')::uuid),
      'mine', (p_attrs #>> '{pending,by}')::uuid = p_me) END
$$;

-- Bütün fiyat kalemleri (kapalı olanlar dahil) ve politika; bekleyen öneriler içinde.
CREATE OR REPLACE FUNCTION core.admin_settings() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    'finance_admins', (SELECT count(*) FROM core.admins WHERE revoked_at IS NULL AND 'finance' = ANY (roles)),
    'prices', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                 'key', n.name, 'label', coalesce(n.attributes ->> 'label', n.name), 'description', n.attributes ->> 'description',
                 'active', n.status = 'active', 'version', coalesce((n.attributes ->> 'version')::int, 0),
                 'mandate', coalesce((n.attributes ->> 'mandate')::boolean, false), 'rule', n.attributes -> 'rule',
                 'basis', n.attributes -> 'basis',
                 'pending', core.admin_pending(n.attributes, v_me)) ORDER BY n.attributes ->> 'label', n.name), '[]')
                 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.status IN ('proposed', 'active')),
    'policy', (SELECT jsonb_build_object('active', n.status = 'active', 'version', coalesce((n.attributes ->> 'version')::int, 0),
                                         'rules', n.attributes -> 'rules', 'pending', core.admin_pending(n.attributes, v_me))
                 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'credit_policy' AND n.name = 'default'));
END $$;

-- Onayımı bekleyen öneri sayısı (finans yöneticisi değilse 0; kendi önerilerim sayılmaz).
CREATE OR REPLACE FUNCTION core.admin_settings_waiting() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT CASE WHEN 'finance' = ANY (core.admin_me()) THEN
    (SELECT count(*)::int FROM core.nodes WHERE owner_id IS NULL AND kind IN ('price', 'credit_policy', 'payment_policy')
        AND attributes ? 'pending' AND (attributes #>> '{pending,by}')::uuid <> core.current_owner()) ELSE 0 END
$$;

-- Karar: gördüğüm öneri hâlâ duruyorsa 055'in iki kişi kuralıyla açar ya da reddeder (redde gerekçe zorunlu).
CREATE OR REPLACE FUNCTION core.admin_setting_decide(p_kind text, p_key text, p_seen text, p_accept boolean, p_reason text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_at     text;
  v_reason text := nullif(btrim(coalesce(p_reason, '')), '');
BEGIN
  PERFORM core.admin_need('finance');
  IF p_kind NOT IN ('price', 'credit_policy') OR p_accept IS NULL THEN
    RAISE EXCEPTION 'gecersiz karar' USING ERRCODE = '22023';
  END IF;
  IF NOT p_accept AND length(coalesce(v_reason, '')) < 3 THEN
    RAISE EXCEPTION 'gerekce gerekli' USING ERRCODE = '22023';
  END IF;
  SELECT attributes #>> '{pending,at}' INTO v_at FROM core.nodes
   WHERE owner_id IS NULL AND kind = p_kind AND name = p_key FOR UPDATE;
  IF v_at IS NULL THEN
    RAISE EXCEPTION 'bekleyen oneri yok' USING ERRCODE = 'P0002';
  END IF;
  IF v_at IS DISTINCT FROM p_seen THEN
    RAISE EXCEPTION 'oneri degisti' USING ERRCODE = 'N3A01';
  END IF;
  IF p_kind = 'price' THEN
    RETURN core.admin_price_decide(p_key, p_accept, v_reason);
  END IF;
  RETURN core.admin_credit_policy_decide(p_accept, v_reason);
END $$;

-- ---------------------------------------------------------------------------
-- 3. Denetim izi (owner): kim, ne, hangi kayıt. Kişi adı yalnız yönetici yetkisi kayıtlarında görünür.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_log_view(p_limit integer DEFAULT 50)
RETURNS TABLE (action text, target_kind text, reason text, mine boolean, created_at timestamptz,
               actor_name text, from_server boolean, target_label text, roles jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('owner');
BEGIN
  RETURN QUERY
  SELECT l.action, l.target_kind, l.reason, l.admin_id = v_me AND NOT l.payload ? 'by', l.created_at,
         core.admin_name(l.admin_id), l.payload ? 'by',
         CASE WHEN l.action LIKE 'admin.%' THEN core.admin_name(l.target_id)
              WHEN l.payload ? 'key' THEN coalesce((SELECT n.attributes ->> 'label' FROM core.nodes n
                     WHERE n.owner_id IS NULL AND n.kind = l.target_kind AND n.name = l.payload ->> 'key' LIMIT 1), l.payload ->> 'key') END,
         CASE WHEN l.action LIKE 'admin.%' THEN l.payload -> 'roles' END
    FROM core.admin_log l ORDER BY l.created_at DESC LIMIT greatest(1, least(p_limit, 200));
END $$;

-- ---------------------------------------------------------------------------
-- 4. Yetkiler
-- ---------------------------------------------------------------------------
DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['core.admin_name(uuid)', 'core.admin_eligible(uuid)', 'core.admin_pending(jsonb, uuid)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
  END LOOP;
  FOREACH f IN ARRAY ARRAY['core.admin_list()', 'core.admin_lookup(bytea, uuid)', 'core.admin_set_roles(uuid, text[], text)',
                           'core.admin_settings()', 'core.admin_settings_waiting()',
                           'core.admin_setting_decide(text, text, text, boolean, text)', 'core.admin_log_view(integer)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;

RESET ROLE;
COMMIT;
