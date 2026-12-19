-- =============================================================================
-- 044 — Aktör türü ve tüzel kişilik, 5. aşama: bayi.
--
-- Bayi ayrı bir tüzel kişidir ve kendi verisinin sahibidir. Markaya bayi bağıyla bağlanır; bağ iki tarafın
-- onayıyla kurulur: marka (kurum adına, yönetme yetkili üye) bir davet bağlantısı açar, bayi kurumunun yönetme
-- yetkili üyesi bağlantıyı kendi kurumlarından biriyle kabul eder. Bağı iki taraf da istediği an bitirir.
--
-- Bayinin müşterileri, siparişleri ve defteri bayide kalır; marka bayinin verisini okuyamaz. Markanın ne
-- göreceğini bayinin açık izni belirler (şimdilik tek izin: son 30 günün sipariş özeti; varsayılan kapalı).
-- Marka bir sayfasını "bayi kataloğu" seçebilir; bayi o sayfadaki ürünleri ve markanın yazdığı fiyatları
-- "markanın önerdiği fiyat" olarak görür (fiyatı model tahmin etmez; bu markanın kendi beyanıdır).
-- Herkese açık yüz: bayinin işletme sayfasında "X yetkili bayisi", markanın sayfasında "Bayileri".
--
-- Bağ kişiler arası değil kurumlar arası olduğu için ayrı tabloda durur (iki taraf da kendi satırını görür).
--
-- Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/044_org_dealers.sql (depo kökünden)
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.org_links (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  kind           text NOT NULL DEFAULT 'dealer' CHECK (kind ~ '^[a-z][a-z0-9_]{1,39}$'),
  brand_id       uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  dealer_id      uuid REFERENCES core.nodes(id) ON DELETE CASCADE,            -- kabul edince
  label          text NOT NULL CHECK (length(label) BETWEEN 1 AND 40),        -- markanın notu (ör. "Samsun bayisi")
  status         text NOT NULL DEFAULT 'invited' CHECK (status IN ('invited', 'active', 'ended')),
  token_hash     bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),
  invite_expires timestamptz,
  share          jsonb NOT NULL DEFAULT '{}'::jsonb                            -- bayinin markaya verdiği izinler
                 CHECK (jsonb_typeof(share) = 'object' AND pg_column_size(share) < 1024),
  created_by     uuid NOT NULL,                                               -- denetim izi: bilerek FK yok
  accepted_by    uuid,
  ended_by       uuid,
  created_at     timestamptz NOT NULL DEFAULT now(),
  accepted_at    timestamptz,
  ended_at       timestamptz,
  CHECK (dealer_id IS NULL OR dealer_id <> brand_id),
  CHECK (status = 'invited' OR token_hash IS NULL),
  CHECK (status <> 'invited' OR (token_hash IS NOT NULL AND invite_expires IS NOT NULL)),
  CHECK (status <> 'active' OR dealer_id IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS org_links_one_active ON core.org_links (kind, brand_id, dealer_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS org_links_brand_idx ON core.org_links (brand_id) WHERE status <> 'ended';
CREATE INDEX IF NOT EXISTS org_links_dealer_idx ON core.org_links (dealer_id) WHERE status = 'active';
ALTER TABLE core.org_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.org_links FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS org_links_select ON core.org_links;
CREATE POLICY org_links_select ON core.org_links FOR SELECT TO n3_app, n3_worker
  USING (brand_id = (SELECT core.current_owner()) OR dealer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.org_links TO n3_app, n3_worker;

-- Kişi kendi adına ve kurumun yönetme yetkili üyesi (kabul için). Kurum etkin olmalı.
CREATE OR REPLACE FUNCTION core.org_person_manager(p_org uuid) RETURNS core.nodes
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_m  core.org_members;
  v_o  core.nodes;
BEGIN
  IF v_me IS NULL OR core.current_actor() IS NOT NULL THEN
    RAISE EXCEPTION 'once kendi hesabina don' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_o FROM core.nodes WHERE id = p_org AND owner_id = p_org AND kind = 'org' AND status = 'active';
  v_m := core.org_membership(p_org, v_me);
  IF v_o.id IS NULL OR v_m.id IS NULL OR NOT coalesce((core.org_role_def(v_m.role) ->> 'manage')::boolean, false) THEN
    RAISE EXCEPTION 'bu kurum adina kabul yetkin yok' USING ERRCODE = '42501';
  END IF;
  RETURN v_o;
END $$;

-- Marka: bayi daveti (tek kullanımlık bağlantı, 14 gün). En çok 200 açık davet.
CREATE OR REPLACE FUNCTION core.org_dealer_invite(p_label text, p_token_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
  v_lbl text := btrim(regexp_replace(coalesce(p_label, ''), '\s+', ' ', 'g'));
  v_id  uuid;
BEGIN
  IF length(v_lbl) NOT BETWEEN 1 AND 40 OR core.has_hidden_chars(v_lbl)
     OR p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
    RAISE EXCEPTION 'davet gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.org_links WHERE brand_id = v_org AND status = 'invited' AND invite_expires > now()) >= 200 THEN
    RAISE EXCEPTION 'cok fazla acik davet' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.org_links (brand_id, label, token_hash, invite_expires, created_by)
  VALUES (v_org, v_lbl, p_token_hash, now() + interval '14 days', core.current_actor())
  RETURNING id INTO v_id;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'dealer_invited', jsonb_build_object('link', v_id));
  RETURN v_id;
END $$;

-- Davet bağlantısını açan: hangi marka davet ediyor (kabulden önce gösterilir).
CREATE OR REPLACE FUNCTION core.org_dealer_peek(p_token_hash bytea)
RETURNS TABLE (brand_id uuid, brand text, type_label text, label text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT o.id, o.name, t.attributes ->> 'label', l.label
    FROM core.org_links l
    JOIN core.nodes o ON o.id = l.brand_id AND o.kind = 'org' AND o.status = 'active'
    LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type'
                          AND t.name = core.actor_type_of(o.kind, o.attributes)
   WHERE l.token_hash = p_token_hash AND l.status = 'invited' AND l.invite_expires > now()
$$;

-- Bayi: kendi kurumlarından biriyle kabul (kişi kendi adına, o kurumun yönetme yetkili üyesi).
CREATE OR REPLACE FUNCTION core.org_dealer_accept(p_token_hash bytea, p_dealer uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_d  core.nodes := core.org_person_manager(p_dealer);
  v_l  core.org_links;
BEGIN
  SELECT * INTO v_l FROM core.org_links
   WHERE token_hash = p_token_hash AND status = 'invited' AND invite_expires > now() FOR UPDATE;
  IF v_l.id IS NULL OR NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = v_l.brand_id AND status = 'active') THEN
    RAISE EXCEPTION 'davet gecersiz ya da suresi dolmus' USING ERRCODE = 'P0002';
  END IF;
  IF v_l.brand_id = v_d.id THEN
    RAISE EXCEPTION 'kurum kendi bayisi olamaz' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.org_links WHERE kind = v_l.kind AND brand_id = v_l.brand_id AND dealer_id = v_d.id
                AND status = 'active') THEN
    RAISE EXCEPTION 'zaten bu markanin bayisisin' USING ERRCODE = '23505';
  END IF;
  UPDATE core.org_links SET dealer_id = v_d.id, status = 'active', token_hash = NULL, accepted_at = now(),
         accepted_by = core.current_owner()
   WHERE id = v_l.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_d.id, 'user', core.current_owner(), 'app', 'inbound', 'dealer_link_accepted',
          jsonb_build_object('link', v_l.id, 'brand', v_l.brand_id)),
         (v_l.brand_id, 'system', NULL, 'app', 'internal', 'dealer_link_accepted',
          jsonb_build_object('link', v_l.id, 'dealer', v_d.id));
  RETURN v_l.id;
END $$;

-- Kurum adına: marka olarak bayilerim ve davetlerim, bayi olarak markalarım. Bayinin satış özeti yalnız
-- bayi izin verdiyse (share.sales) markaya döner.
CREATE OR REPLACE FUNCTION core.org_links_list()
RETURNS TABLE (id uuid, side text, other_id uuid, other_name text, other_type text, label text, status text,
               share jsonb, invite_expires timestamptz, accepted_at timestamptz, place text,
               orders_30d bigint, fulfilled_30d bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  RETURN QUERY
  SELECT l.id, CASE WHEN l.brand_id = v_a.org_id THEN 'brand' ELSE 'dealer' END,
         o.id, o.name, t.attributes ->> 'label', l.label, l.status, l.share, l.invite_expires, l.accepted_at,
         (SELECT concat_ws(' / ', p.city, p.district) FROM core.nodes p
           WHERE p.owner_id = o.id AND p.kind = 'listing' AND p.visibility = 'public' AND p.status = 'active'
             AND p.city IS NOT NULL ORDER BY p.updated_at DESC LIMIT 1),
         CASE WHEN l.brand_id <> v_a.org_id OR coalesce((l.share ->> 'sales')::boolean, false) THEN
           (SELECT count(*) FROM core.shop_orders s WHERE s.owner_id = l.dealer_id AND s.created_at > now() - interval '30 days'
               AND s.status IN ('accepted', 'fulfilled')) END,
         CASE WHEN l.brand_id <> v_a.org_id OR coalesce((l.share ->> 'sales')::boolean, false) THEN
           (SELECT count(*) FROM core.shop_orders s WHERE s.owner_id = l.dealer_id AND s.created_at > now() - interval '30 days'
               AND s.status = 'fulfilled') END
    FROM core.org_links l
    LEFT JOIN core.nodes o ON o.id = CASE WHEN l.brand_id = v_a.org_id THEN l.dealer_id ELSE l.brand_id END
    LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type' AND t.name = core.actor_type_of(o.kind, o.attributes)
   WHERE (l.brand_id = v_a.org_id AND (l.status = 'active' OR (l.status = 'invited' AND l.invite_expires > now())))
      OR (l.dealer_id = v_a.org_id AND l.status = 'active')
   ORDER BY l.status = 'active' DESC, o.name NULLS LAST, l.created_at DESC
   LIMIT 500;
END $$;

-- Bayi: markaya verdiği izin (yalnız bilinen anahtarlar; şimdilik sales).
CREATE OR REPLACE FUNCTION core.org_link_share(p_link uuid, p_sales boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
BEGIN
  UPDATE core.org_links SET share = share || jsonb_build_object('sales', coalesce(p_sales, false))
   WHERE id = p_link AND dealer_id = v_org AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'bag bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'dealer_share_changed', jsonb_build_object('link', p_link, 'sales', p_sales));
END $$;

-- İki taraftan biri bağı bitirir (marka açık daveti de geri alır).
CREATE OR REPLACE FUNCTION core.org_link_end(p_link uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
  v_l   core.org_links;
BEGIN
  UPDATE core.org_links SET status = 'ended', token_hash = NULL, ended_at = now(), ended_by = core.current_actor()
   WHERE id = p_link AND status IN ('invited', 'active') AND (brand_id = v_org OR (dealer_id = v_org AND status = 'active'))
  RETURNING * INTO v_l;
  IF v_l.id IS NULL THEN
    RAISE EXCEPTION 'bag bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_org, 'user', 'app', 'inbound', 'dealer_link_ended', jsonb_build_object('link', v_l.id));
  IF v_l.dealer_id IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (CASE WHEN v_org = v_l.brand_id THEN v_l.dealer_id ELSE v_l.brand_id END, 'system', 'app', 'internal',
            'dealer_link_ended', jsonb_build_object('link', v_l.id));
  END IF;
END $$;

-- Marka: bayilere açılan katalog sayfası (NULL: kapat). Sayfa markanın olmalı.
CREATE OR REPLACE FUNCTION core.org_dealer_catalog_set(p_listing uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_org uuid := core.org_manager_acting();
BEGIN
  IF p_listing IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = v_org
                                              AND kind = 'listing' AND status <> 'archived') THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  UPDATE core.nodes SET attributes = CASE WHEN p_listing IS NULL THEN attributes - 'dealer_catalog'
                                          ELSE attributes || jsonb_build_object('dealer_catalog', p_listing) END
   WHERE id = v_org;
END $$;

-- Bayi: markanın kataloğu (ürün adı, birim, markanın yazdığı fiyat). Bağ etkin olmalı.
CREATE OR REPLACE FUNCTION core.org_dealer_catalog(p_link uuid)
RETURNS TABLE (brand text, listing_title text, items jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_a record;
BEGIN
  SELECT * INTO v_a FROM core.org_actor();
  RETURN QUERY
  SELECT b.name, p.name,
         coalesce((SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object('name', i ->> 'name', 'unit', i ->> 'unit',
                                                                          'price_try', i -> 'price_try')))
                     FROM jsonb_array_elements(CASE
                            WHEN jsonb_typeof(p.attributes #> '{order,items}') = 'array' THEN p.attributes #> '{order,items}'
                            WHEN jsonb_typeof(p.attributes #> '{booking,services}') = 'array' THEN p.attributes #> '{booking,services}'
                            ELSE '[]'::jsonb END) WITH ORDINALITY AS x(i, n)
                    WHERE n <= 100 AND i ->> 'name' IS NOT NULL), '[]'::jsonb)
    FROM core.org_links l
    JOIN core.nodes b ON b.id = l.brand_id AND b.status = 'active'
    JOIN core.nodes p ON p.id = (b.attributes ->> 'dealer_catalog')::uuid AND p.owner_id = b.id AND p.kind = 'listing'
                     AND p.status <> 'archived'
   WHERE l.id = p_link AND l.dealer_id = v_a.org_id AND l.status = 'active';
END $$;

-- Herkese açık yüz: sayfanın sahibi kurumsa yetkili bayisi olduğu markalar (side=brand) ve bir markaysa
-- bayilerinin yayındaki işletme sayfaları (side=dealer). İki taraf da etkin, bağ etkin.
CREATE OR REPLACE FUNCTION core.org_dealer_public(p_listing uuid)
RETURNS TABLE (side text, name text, listing_id uuid, title text, place text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH me AS (
    SELECT l.owner_id AS org FROM core.nodes l
      JOIN core.nodes o ON o.id = l.owner_id AND o.owner_id = o.id AND o.kind = 'org' AND o.status = 'active'
     WHERE l.id = p_listing AND l.kind = 'listing' AND l.visibility = 'public' AND l.status = 'active')
  SELECT 'brand', b.name, NULL::uuid, NULL::text, NULL::text
    FROM me JOIN core.org_links k ON k.dealer_id = me.org AND k.status = 'active' AND k.kind = 'dealer'
    JOIN core.nodes b ON b.id = k.brand_id AND b.status = 'active'
  UNION ALL
  SELECT * FROM (
    SELECT DISTINCT ON (d.id) 'dealer', d.name, p.id, p.name, concat_ws(' / ', p.city, p.district)
      FROM me JOIN core.org_links k ON k.brand_id = me.org AND k.status = 'active' AND k.kind = 'dealer'
      JOIN core.nodes d ON d.id = k.dealer_id AND d.status = 'active'
      JOIN core.nodes p ON p.owner_id = d.id AND p.kind = 'listing' AND p.visibility = 'public' AND p.status = 'active'
                       AND (p.attributes ->> 'expires_at')::timestamptz > now()
                       AND (p.attributes ->> 'kind' = 'offer_booking' OR p.attributes ? 'booking')
     ORDER BY d.id, p.updated_at DESC
     LIMIT 30) dealers
$$;

REVOKE ALL ON FUNCTION core.org_person_manager(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_invite(text, bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_peek(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_accept(bytea, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_links_list() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_link_share(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_link_end(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_catalog_set(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_catalog(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.org_dealer_public(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.org_dealer_invite(text, bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_dealer_peek(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_dealer_accept(bytea, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_links_list() TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_link_share(uuid, boolean) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_link_end(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_dealer_catalog_set(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_dealer_catalog(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.org_dealer_public(uuid) TO n3_app, n3_worker;

COMMIT;
