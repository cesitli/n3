-- =============================================================================
-- 043 — Aktör türü ve tüzel kişilik, 4. aşama: şube.
--
-- Şube aynı tüzel kişidir: verisi kurumundur (owner_id = kurum). Şube kurum içinde adlı bir yerdir
-- (kind='branch' düğümü; kuruma 'branch_of' bağı). Kurumun sayfaları şubelere bağlanır ('in_branch' bağı:
-- sayfa -> şube). Sayfa zaten kendi saatlerini, randevularını, siparişlerini, stoğunu, defterini, iş emirlerini,
-- paketlerini ve ekibini (016) taşır; yani şubenin ekibi ve stoğu, şube sayfasının ekibi ve stoğudur. Şube
-- çalışanı yalnız kendi şubesinin sayfasına üye olur ve yalnız onu görür; kurum adına çalışan (sahip, ortak,
-- yönetici) bütün şubeleri görür.
--
-- Bağ sayfanın özniteliğinde değil, ayrı bir bağdadır: sayfa yeniden yayımlanınca şubesi kaybolmaz.
-- Şube kapatılınca (arşiv) sayfaları şubesiz kalır, hiçbir kayıt silinmez.
--
-- Kurallar: şubeyi yalnız kurum adına çalışan ve yönetme yetkisi olan üye kurar, değiştirir, kapatır; bir
-- kurumda en çok 100 şube; bir sayfa tek şubede. Herkese açık yüz: sayfanın şube adı ve aynı kurumun öbür
-- şubelerindeki yayındaki işletme sayfaları (yalnız ad, şube ve yer).
--
-- Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/043_org_branches.sql (depo kökünden)
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Yönetme yetkisiyle kurum adına çalışan üye (039 org_actor üstüne). Döner: kurum kimliği.
CREATE OR REPLACE FUNCTION core.org_manager_acting() RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  IF NOT coalesce((v_a.def ->> 'manage')::boolean, false) THEN
    RAISE EXCEPTION 'subeleri yonetme yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN v_a.org_id;
END $$;

-- Yer metni: tek satır, 1..60 karakter ya da boş.
CREATE OR REPLACE FUNCTION core.branch_place_text(p text) RETURNS text
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE v text := btrim(regexp_replace(coalesce(p, ''), '\s+', ' ', 'g'));
BEGIN
  IF v = '' THEN
    RETURN NULL;
  END IF;
  IF length(v) > 60 OR core.has_hidden_chars(v) THEN
    RAISE EXCEPTION 'sube yeri gecersiz' USING ERRCODE = '22023';
  END IF;
  RETURN v;
END $$;

-- Şube kur ya da değiştir (p_id NULL: yeni). Ad kurum içinde tekil (etkin şubeler arasında).
CREATE OR REPLACE FUNCTION core.org_branch_save(p_id uuid, p_name text, p_city text, p_district text,
                                               p_neighborhood text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org   uuid := core.org_manager_acting();
  v_name  text := btrim(regexp_replace(coalesce(p_name, ''), '\s+', ' ', 'g'));
  v_place jsonb;
  v_id    uuid := p_id;
BEGIN
  IF length(v_name) NOT BETWEEN 2 AND 60 OR core.has_hidden_chars(v_name) THEN
    RAISE EXCEPTION 'sube adi 2-60 karakter olmali' USING ERRCODE = '22023';
  END IF;
  v_place := jsonb_strip_nulls(jsonb_build_object('city', core.branch_place_text(p_city),
                                                  'district', core.branch_place_text(p_district),
                                                  'neighborhood', core.branch_place_text(p_neighborhood)));
  PERFORM 1 FROM core.nodes WHERE id = v_org FOR UPDATE;   -- aynı anda iki kayıt: sayı ve ad denetimi tutarlı
  IF EXISTS (SELECT 1 FROM core.nodes WHERE owner_id = v_org AND kind = 'branch' AND status = 'active'
                AND lower(name) = lower(v_name) AND id IS DISTINCT FROM v_id) THEN
    RAISE EXCEPTION 'bu adda sube var' USING ERRCODE = '23505';
  END IF;
  IF v_id IS NULL THEN
    IF (SELECT count(*) FROM core.nodes WHERE owner_id = v_org AND kind = 'branch' AND status = 'active') >= 100 THEN
      RAISE EXCEPTION 'en cok 100 sube' USING ERRCODE = '54000';
    END IF;
    INSERT INTO core.nodes (owner_id, kind, name, attributes, visibility, status, source)
    VALUES (v_org, 'branch', v_name, jsonb_build_object('place', v_place), 'private', 'active', 'user')
    RETURNING id INTO v_id;
    INSERT INTO core.edges (owner_id, source_id, target_id, role) VALUES (v_org, v_id, v_org, 'branch_of');
  ELSE
    UPDATE core.nodes SET name = v_name, attributes = attributes || jsonb_build_object('place', v_place)
     WHERE id = v_id AND owner_id = v_org AND kind = 'branch' AND status = 'active';
    IF NOT FOUND THEN
      RAISE EXCEPTION 'sube bulunamadi' USING ERRCODE = 'P0002';
    END IF;
  END IF;
  UPDATE core.nodes SET city = v_place ->> 'city', district = v_place ->> 'district' WHERE id = v_id;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', CASE WHEN p_id IS NULL THEN 'branch_created' ELSE 'branch_updated' END,
          jsonb_build_object('branch', v_id));
  RETURN v_id;
END $$;

-- Şubeyi kapat: arşivlenir, sayfaları şubesiz kalır (kayıt silinmez).
CREATE OR REPLACE FUNCTION core.org_branch_archive(p_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
BEGIN
  UPDATE core.nodes SET status = 'archived' WHERE id = p_id AND owner_id = v_org AND kind = 'branch' AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sube bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  UPDATE core.edges SET status = 'revoked', valid_until = now()
   WHERE owner_id = v_org AND role IN ('in_branch', 'branch_of') AND (target_id = p_id OR source_id = p_id)
     AND status <> 'revoked';
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'branch_archived', jsonb_build_object('branch', p_id));
END $$;

-- Sayfayı şubeye bağla (p_branch NULL: şubeden çıkar). Sayfa kurumun olmalı; bir sayfa tek şubede.
CREATE OR REPLACE FUNCTION core.org_branch_assign(p_listing uuid, p_branch uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = v_org AND kind = 'listing'
                    AND status <> 'archived') THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_branch IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_branch AND owner_id = v_org
                                             AND kind = 'branch' AND status = 'active') THEN
    RAISE EXCEPTION 'sube bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM 1 FROM core.nodes WHERE id = p_listing FOR UPDATE;
  UPDATE core.edges SET status = 'revoked', valid_until = now()
   WHERE owner_id = v_org AND source_id = p_listing AND role = 'in_branch' AND status <> 'revoked'
     AND target_id IS DISTINCT FROM p_branch;
  IF p_branch IS NOT NULL THEN
    INSERT INTO core.edges (owner_id, source_id, target_id, role) VALUES (v_org, p_listing, p_branch, 'in_branch')
    ON CONFLICT (source_id, target_id, role) WHERE status <> 'revoked' DO NOTHING;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'branch_page_assigned',
          jsonb_build_object('listing', p_listing, 'branch', p_branch));
END $$;

-- Kurum adına çalışan (act_as) üye: şubeler, sayfaları ve bekleyen işleri; şubesiz sayfalar ayrıca.
CREATE OR REPLACE FUNCTION core.org_branches()
RETURNS TABLE (branch_id uuid, name text, place jsonb, listing_id uuid, listing_title text, listing_live boolean,
               bookings_pending bigint, orders_pending bigint, team bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  RETURN QUERY
  WITH br AS (
    SELECT b.id, b.name, coalesce(b.attributes -> 'place', '{}'::jsonb) AS place, b.created_at
      FROM core.nodes b WHERE b.owner_id = v_a.org_id AND b.kind = 'branch' AND b.status = 'active'),
  pg AS (
    SELECT l.id, l.name, (l.visibility = 'public' AND l.status = 'active'
                          AND coalesce((l.attributes ->> 'expires_at')::timestamptz > now(), false)) AS live,
           (SELECT e.target_id FROM core.edges e WHERE e.owner_id = v_a.org_id AND e.source_id = l.id
               AND e.role = 'in_branch' AND e.status = 'active' LIMIT 1) AS branch_id
      FROM core.nodes l
     WHERE l.owner_id = v_a.org_id AND l.kind = 'listing' AND l.status <> 'archived'
       AND (l.attributes ->> 'kind' = 'offer_booking' OR l.attributes ? 'booking'))
  SELECT br.id, br.name, br.place, pg.id, pg.name, pg.live,
         (SELECT count(*) FROM core.bookings x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'pending'),
         (SELECT count(*) FROM core.shop_orders x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'pending'),
         (SELECT count(*) FROM core.members x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'active')
    FROM br LEFT JOIN pg ON pg.branch_id = br.id
  UNION ALL
  SELECT NULL, NULL, NULL, pg.id, pg.name, pg.live,
         (SELECT count(*) FROM core.bookings x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'pending'),
         (SELECT count(*) FROM core.shop_orders x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'pending'),
         (SELECT count(*) FROM core.members x WHERE x.owner_id = v_a.org_id AND x.listing_id = pg.id AND x.status = 'active')
    FROM pg WHERE pg.branch_id IS NULL
  LIMIT 500;
END $$;

-- Herkese açık yüz: sayfanın şubesi ve aynı kurumun öbür şubelerindeki yayındaki işletme sayfaları.
-- Sayfa bir kurumun değilse ya da şubesi yoksa boş döner. own=true: sayfanın kendi şubesi.
CREATE OR REPLACE FUNCTION core.branch_public(p_listing uuid)
RETURNS TABLE (own boolean, branch text, place jsonb, listing_id uuid, title text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH me AS (
    SELECT l.owner_id AS org, e.target_id AS branch
      FROM core.nodes l
      JOIN core.nodes o ON o.id = l.owner_id AND o.owner_id = o.id AND o.kind = 'org' AND o.status = 'active'
      JOIN core.edges e ON e.owner_id = l.owner_id AND e.source_id = l.id AND e.role = 'in_branch' AND e.status = 'active'
     WHERE l.id = p_listing AND l.kind = 'listing' AND l.visibility = 'public' AND l.status = 'active')
  SELECT true, b.name, coalesce(b.attributes -> 'place', '{}'::jsonb), NULL::uuid, NULL::text
    FROM me JOIN core.nodes b ON b.id = me.branch AND b.kind = 'branch' AND b.status = 'active'
  UNION ALL
  SELECT * FROM (
    SELECT false, b.name, coalesce(b.attributes -> 'place', '{}'::jsonb), l.id, l.name
      FROM me
      JOIN core.edges e ON e.owner_id = me.org AND e.role = 'in_branch' AND e.status = 'active' AND e.target_id <> me.branch
      JOIN core.nodes b ON b.id = e.target_id AND b.kind = 'branch' AND b.status = 'active'
      JOIN core.nodes l ON l.id = e.source_id AND l.owner_id = me.org AND l.kind = 'listing'
                       AND l.visibility = 'public' AND l.status = 'active'
                       AND (l.attributes ->> 'expires_at')::timestamptz > now()
                       AND (l.attributes ->> 'kind' = 'offer_booking' OR l.attributes ? 'booking')
     ORDER BY b.name, l.name
     LIMIT 20) others
$$;

REVOKE ALL ON FUNCTION core.org_manager_acting() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_branch_save(uuid, text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_branch_archive(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_branch_assign(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_branches() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.branch_public(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.branch_place_text(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_branch_save(uuid, text, text, text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_branch_archive(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_branch_assign(uuid, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_branches() TO n3_app;
GRANT EXECUTE ON FUNCTION core.branch_public(uuid) TO n3_app, n3_worker;

COMMIT;
