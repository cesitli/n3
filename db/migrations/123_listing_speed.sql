-- =============================================================================
-- 123 — Çok ürünlü hesapta ve büyük rehberde ekranlar beklemesin (Anayasa 13.19; docs/N3-Sozlesmeler-v1.md).
--
-- Bir tedarikçi kataloğu 12 bin ilan ekleyince "yayındaki sayfalarım", "bu ilin ilanları" gibi küçük sorular bütün ilanları
-- tek tek açıp okumaya başladı: sol taraftaki Araçlar, ana ekrandaki öneriler, il/tür ve işletme sayfaları yavaşladı.
--
-- * Kısmi indeksler: sorunun kendi koşulunu taşır, katalog ürünü bu indekslere girmez ya da sırayla ilk kayıtta bulunur.
-- * core.listing_posts, core.role_listings, core.places_find, core.places_far: 119 ile aynı gerekçe. Satır güvenliği açıkken
--   PostgreSQL jsonb koşulunu indekste arayamaz. İşlevler yalnız kimlik döndürür ve yalnız herkese açık, yayındaki kaydı bulur;
--   kaydın kendisini uygulama yine satır güvenliğiyle okur.
-- * core.listing_like (119): bakanın kendi kayıtları açılıp okunmadan elenir. Sonuç aynıdır.
--
-- Bu dosya çalıştırılmadan da ekranlar açılır (eski, yavaş yoldan). İndeksler CONCURRENTLY kurulur: site çalışırken yazma
-- durmaz. Yarıda kalırsa yeniden çalıştırın; yarım kalmış indeks silinip baştan kurulur.
--
-- Çalıştırma (122'den sonra, tekrar çalıştırılabilir; 1,7 milyon işletmede birkaç dakika sürebilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/123_listing_speed.sql
-- =============================================================================
\set ON_ERROR_STOP on
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE i.indrelid = 'core.nodes'::regclass AND NOT i.indisvalid
              AND c.relname IN ('nodes_own_pages_idx', 'nodes_own_active_idx', 'nodes_own_single_idx', 'nodes_business_place_idx',
                                'nodes_listing_area_idx', 'nodes_listing_role_idx') LOOP
    EXECUTE format('DROP INDEX core.%I', r.relname);
  END LOOP;
END $$;

-- Hesabın işletme sayfaları (cashbook.pages, hrm._pages, agenda)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_own_pages_idx ON core.nodes (owner_id)
  WHERE kind = 'listing' AND (attributes ? 'capabilities' OR jsonb_typeof(attributes -> 'booking') = 'object' OR jsonb_typeof(attributes -> 'rental') = 'object');
-- Hesabın yayındaki kayıtları, sırasıyla (promos.pages)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_own_active_idx ON core.nodes (owner_id, created_at) WHERE kind = 'listing' AND status = 'active';
-- Hesabın katalogdan gelmeyen kayıtları (stock._pages)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_own_single_idx ON core.nodes (owner_id, created_at)
  WHERE kind = 'listing' AND status = 'active' AND source IS DISTINCT FROM 'supply';
-- Bir yerdeki işletme sayfaları (directory: listing_rows, _counts; booking.pages_for_intent)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_business_place_idx ON core.nodes (city, district)
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active' AND attributes ->> 'kind' = 'offer_booking';
-- Bir yerdeki, aramaya açık ilan ve talepler (core.listing_posts)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_listing_area_idx ON core.nodes ((attributes #>> '{area,city}'), (attributes ->> 'type'), created_at DESC)
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active' AND attributes ? 'search_terms';
-- Bir rolün yayındaki ilanları (core.role_listings)
CREATE INDEX CONCURRENTLY IF NOT EXISTS nodes_listing_role_idx ON core.nodes (owner_id, (attributes ->> 'role_ref'), updated_at DESC)
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active';
ANALYZE core.nodes;

BEGIN;
-- İl/ilçedeki aramaya açık ilan ve talepler (app/directory.py post_rows). p_page: işletme sayfasının türü (listede ayrı durur)
CREATE OR REPLACE FUNCTION core.listing_posts(p_city text, p_district text, p_types text[], p_page text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT n.id FROM core.nodes n
   WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND n.attributes ? 'search_terms'
     AND n.attributes #>> '{area,city}' = p_city AND n.attributes ->> 'type' = ANY (p_types)
     AND (p_district IS NULL OR n.attributes #>> '{area,district}' = p_district)
     AND n.attributes ->> 'kind' IS DISTINCT FROM p_page AND NOT n.attributes ? 'unlisted'
     AND (n.attributes ->> 'expires_at')::timestamptz > now()
   ORDER BY n.created_at DESC LIMIT least(p_limit, 200);
END $$;

-- İşletme sayfasında "İlanları" (app/agent/booking.py role_listings)
CREATE OR REPLACE FUNCTION core.role_listings(p_owner uuid, p_ref text, p_exclude uuid, p_page text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT n.id FROM core.nodes n
   WHERE n.owner_id = p_owner AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
     AND n.attributes ->> 'role_ref' = p_ref AND n.id <> p_exclude
     AND n.attributes ->> 'side' = 'supply' AND n.attributes ->> 'kind' IS DISTINCT FROM p_page
     AND (n.attributes ->> 'expires_at')::timestamptz > now()
   ORDER BY n.updated_at DESC LIMIT least(p_limit, 200);
END $$;

-- Rehberde il/ilçe ve kategoriye uyan işletmeler (app/places/search.py _fetch)
CREATE OR REPLACE FUNCTION core.places_find(p_cats text[], p_city text, p_district text, p_not_district text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT n.id FROM core.nodes n
   WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
     AND n.city = p_city AND (n.attributes -> 'categories') ?| p_cats
     AND (p_district IS NULL OR n.district = p_district)
     AND (p_not_district IS NULL OR n.district IS DISTINCT FROM p_not_district)
   LIMIT least(p_limit, 500);
END $$;

-- Başka illerdeki telefonlu işletmeler (app/places/search.py _nearest)
CREATE OR REPLACE FUNCTION core.places_far(p_cats text[], p_city text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT n.id FROM core.nodes n
   WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
     AND n.geom IS NOT NULL AND n.city <> p_city AND (n.attributes -> 'categories') ?| p_cats AND n.attributes ? 'phone'
   LIMIT least(p_limit, 5000);
END $$;

-- 119'daki işlev; tek fark: bakanın kendi kayıtları ilk koşulda elenir (kendi 12 bin ürününün metni her işte okunuyordu)
CREATE OR REPLACE FUNCTION core.listing_like(p_q text, p_terms text[], p_min real, p_side text, p_limit integer) RETURNS TABLE (id uuid, score real)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  RETURN QUERY
  SELECT x.id, x.score FROM (
    SELECT n.id, n.created_at, n.attributes ->> 'side' AS side,
           greatest(word_similarity(p_q, coalesce(n.attributes ->> 'topic', n.name)), word_similarity(coalesce(n.attributes ->> 'topic', n.name), p_q)) AS score
      FROM core.nodes n
     WHERE n.owner_id <> v_me AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
       AND coalesce(n.attributes ->> 'topic', n.name) %> ANY (p_terms)
       AND NOT n.attributes ? 'unlisted'
       AND (n.attributes ->> 'expires_at')::timestamptz > now()) x
   WHERE x.score >= p_min
   ORDER BY (x.side <> p_side) DESC, x.score DESC, x.created_at DESC LIMIT least(p_limit, 200);
END $$;

REVOKE ALL ON FUNCTION core.listing_posts(text, text, text[], text, integer), core.role_listings(uuid, text, uuid, text, integer),
  core.places_find(text[], text, text, text, integer), core.places_far(text[], text, integer),
  core.listing_like(text, text[], real, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_posts(text, text, text[], text, integer), core.role_listings(uuid, text, uuid, text, integer),
  core.places_find(text[], text, text, text, integer), core.places_far(text[], text, integer),
  core.listing_like(text, text[], real, text, integer) TO n3_app, n3_worker;
COMMIT;
