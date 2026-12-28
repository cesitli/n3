-- =============================================================================
-- 123 — Çok ürünlü hesapta ve büyük rehberde ekranlar beklemesin, sonuç eksik kalmasın (Anayasa 13.19; docs/N3-Sozlesmeler-v1.md).
--
-- Bir tedarikçi kataloğu 12 bin ilan ekleyince "yayındaki sayfalarım", "bu ilin ilanları" gibi küçük sorular bütün ilanları
-- tek tek açıp okumaya başladı: sol taraftaki Araçlar, ana ekrandaki öneriler, il/tür ve işletme sayfaları yavaşladı.
--
-- * Kısmi indeksler: sorunun kendi koşulunu taşır, katalog ürünü bu indekslere girmez ya da sırayla ilk kayıtta bulunur.
-- * core.listing_posts, core.role_listings, core.places_find, core.places_far: 119 ile aynı gerekçe. Satır güvenliği açıkken
--   PostgreSQL jsonb koşulunu indekste arayamaz. İşlevler yalnız kimlik döndürür ve yalnız herkese açık, yayındaki kaydı bulur;
--   kaydın kendisini uygulama yine satır güvenliğiyle okur.
-- * Doğru sonuç: uyan kayıt sınırdan çoksa listeye rastgele ya da yalnız en yeni olanlar değil en uygun olanlar girer. Rehber en
--   uygun işletmeleri, uzaktakilerde en yakınları; arama istenen yeri, tutarı ve sırayı (en ucuz) bütün kayıtlara uygular.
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

-- Metnin karşılaştırma biçimi (app/places/tr.py fold): küçük harf, Türkçe harfler ASCII, noktalama boşluk
CREATE OR REPLACE FUNCTION core.folded(p_text text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT regexp_replace(lower(translate(p_text, 'çğıöşüâîûÇĞİÖŞÜÂÎÛI', 'cgiosuaiucgiosuaiui')), '[^0-9a-z]+', ' ', 'g')
$$;

-- Rehberde il/ilçe ve kategoriye uyan işletmeler (app/places/search.py _fetch), en uygunu önce. Sıra search._score ile aynıdır:
-- sınırdan çok kayıt varsa rastgele değil en uygun olanlar gelir. p_near: geniş kategoriler, yalnız adı uyan girer.
-- p_name, p_own, p_avoid: addaki kökler (düzenli ifade). p_main_first: asıl işi bu olan öne (modelin seçtiği geniş liste)
CREATE OR REPLACE FUNCTION core.places_find(p_cats text[], p_near text[], p_name text, p_own text, p_avoid text, p_main_first boolean,
                                            p_city text, p_district text, p_not_district text, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT x.id FROM (
    SELECT n.id, n.name, n.source_confidence AS conf, (n.attributes -> 'categories') ?| p_cats AS main,
           p_main_first AND coalesce(n.attributes ->> 'category' = ANY (p_cats), false) AS first,
           CASE WHEN coalesce((n.attributes ->> 'phone_mobile')::boolean, false) THEN 1.0 WHEN n.attributes ->> 'phone' <> '' THEN 0.5 ELSE -2.0 END AS reach,
           coalesce(f.name ~ p_own, false) AS own, coalesce(f.name ~ p_name, false) AS named, coalesce(f.name ~ p_avoid, false) AS avoid
      FROM core.nodes n, LATERAL (SELECT CASE WHEN coalesce(p_name, p_own, p_avoid) IS NOT NULL THEN core.folded(n.name) END AS name) f
     WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
       AND n.city = p_city AND (n.attributes -> 'categories') ?| (p_cats || p_near)
       AND (p_district IS NULL OR n.district = p_district)
       AND (p_not_district IS NULL OR n.district IS DISTINCT FROM p_not_district)) x
   WHERE NOT x.avoid AND (x.main OR x.named OR x.own)
   ORDER BY CASE WHEN x.main THEN 3.0 + (x.named OR x.own)::int + 2.0 * x.first::int ELSE 1.5 END + 2.0 * x.own::int + x.reach + coalesce(x.conf, 0) DESC,
            x.name COLLATE "C", x.id
   LIMIT least(p_limit, 500);
END $$;

-- Başka illerdeki telefonlu işletmeler (app/places/search.py _nearest), p_from noktasına en yakın olan önce
CREATE OR REPLACE FUNCTION core.places_far(p_cats text[], p_city text, p_from geography, p_limit integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
BEGIN
  RETURN QUERY
  SELECT n.id FROM core.nodes n
   WHERE n.kind = 'provider' AND n.source = 'overture' AND n.status = 'active' AND n.visibility = 'public'
     AND n.geom IS NOT NULL AND n.city <> p_city AND (n.attributes -> 'categories') ?| p_cats AND n.attributes ? 'phone'
   ORDER BY st_distance(n.geom, p_from, false) LIMIT least(p_limit, 5000);
END $$;

-- Kaydın tek ve belli tutarı (TL); aralık, birden çok tutar ya da yazılmamış tutar NULL
CREATE OR REPLACE FUNCTION core.listing_price(p_attrs jsonb) RETURNS numeric LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT CASE WHEN jsonb_typeof(p_attrs #> '{product,price,amount}') = 'number' AND (p_attrs #>> '{product,price,amount}')::numeric > 0
              THEN (p_attrs #>> '{product,price,amount}')::numeric
              WHEN jsonb_typeof(p_attrs -> 'fields') = 'array' THEN (
                SELECT CASE WHEN count(*) = 1 THEN min(replace(replace(substring(f ->> 'value' FROM '^\s*([0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]{1,2})?|[0-9]+(?:,[0-9]{1,2})?)\s*TL'), '.', ''), ',', '.')::numeric) END
                  FROM jsonb_array_elements(p_attrs -> 'fields') f WHERE f ->> 'value' ~ '[0-9]\s*TL') END
$$;

-- 119'daki aramanın yer, tutar ve sıra bilen hali (app/agent/find.py _pool): sınırdan çok kayıt uyuyorsa önce istenen yerdekiler,
-- sonra tutar sınırına uyanlar, sonra istenen sıradakiler (en ucuz, en pahalı, en yeni) gelir. Tutara bakılan aramada
-- tutarı belli olmayan kayıtlar ayrı sayılır: ucuz ürünler onları, onlar da ucuz ürünleri listeden düşürmez.
CREATE OR REPLACE FUNCTION core.listing_find(p_q tsquery, p_side text, p_city text, p_district text, p_lo numeric, p_hi numeric, p_sort text, p_limit integer)
RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog SET plan_cache_mode = force_custom_plan AS $$
DECLARE
  v_priced boolean := p_lo IS NOT NULL OR p_hi IS NOT NULL OR p_sort <> 'new';
BEGIN
  RETURN QUERY
  SELECT z.id FROM (
    SELECT y.id, row_number() OVER (PARTITION BY v_priced AND y.price IS NULL
                   ORDER BY y.here DESC, y.off, CASE p_sort WHEN 'asc' THEN y.price WHEN 'desc' THEN -y.price END, p_sort = 'new' AND y.many, y.created_at DESC, y.id) AS nth
      FROM (
        SELECT x.id, x.price, x.created_at,
               CASE WHEN p_city IS NULL OR x.place ->> 'city' IS DISTINCT FROM p_city THEN 0
                    WHEN p_district IS NULL OR coalesce(x.place ->> 'district', p_district) = p_district THEN 2 ELSE 1 END AS here,
               greatest(p_lo - x.price, x.price - p_hi, 0) AS off,
               row_number() OVER (PARTITION BY x.owner_id ORDER BY x.created_at DESC) > 200 AS many
          FROM (SELECT n.id, n.owner_id, n.created_at, coalesce(n.attributes -> 'area', n.attributes -> 'place') AS place,
                       CASE WHEN v_priced THEN core.listing_price(n.attributes) END AS price
                  FROM core.nodes n
                 WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND core.listing_words(n.name, n.attributes) @@ p_q
                   AND coalesce(n.attributes ->> 'side', 'supply') = p_side
                   AND NOT n.attributes ? 'unlisted' AND (n.attributes ->> 'expires_at')::timestamptz > now()) x) y) z
   WHERE z.nth <= least(p_limit, 3000) ORDER BY z.nth, z.id;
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
  core.places_find(text[], text[], text, text, text, boolean, text, text, text, integer), core.places_far(text[], text, geography, integer),
  core.listing_find(tsquery, text, text, text, numeric, numeric, text, integer), core.folded(text), core.listing_price(jsonb),
  core.listing_like(text, text[], real, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_posts(text, text, text[], text, integer), core.role_listings(uuid, text, uuid, text, integer),
  core.places_find(text[], text[], text, text, text, boolean, text, text, text, integer), core.places_far(text[], text, geography, integer),
  core.listing_find(tsquery, text, text, text, numeric, numeric, text, integer), core.folded(text), core.listing_price(jsonb),
  core.listing_like(text, text[], real, text, integer) TO n3_app, n3_worker;
COMMIT;
