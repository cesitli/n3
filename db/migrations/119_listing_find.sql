-- =============================================================================
-- 119 — Arama indeksleri satır güvenliği altında da çalışsın (Anayasa 13.19; docs/N3-Sozlesmeler-v1.md).
--
-- 054 ve 106'daki indeksler, satır güvenliği (RLS) açıkken kullanılamıyordu: PostgreSQL, sızdırmaz olmayan işleci
-- (@@, %>) güvenlik süzgecinden önce çalıştırmaz, o yüzden her aramada yayındaki bütün kayıtlar tek tek okunuyordu.
-- 15 bin ürünlük bir katalogda tek sorgu 1 saniye sürüyordu; bu işlevlerle birkaç milisaniye.
--
-- İşlevler yalnız kimlik döndürür ve yalnız herkese açık, yayında, süresi geçmemiş kaydı bulur; kaydın kendisini
-- uygulama yine satır güvenliğiyle okur. Bir hesabın çok ürünü olması ötekileri aday listesinden düşürmez: her
-- hesaptan önce en yeni 200 kayıt gelir.
--
-- Bu dosya çalıştırılmadan da arama ve öneri çalışır (eski, yavaş yoldan).
--
-- Çalıştırma (118'den sonra, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/119_listing_find.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Cümledeki sözcüklerin geçtiği kayıtlar (app/agent/find.py)
CREATE OR REPLACE FUNCTION core.listing_find(p_q tsquery, p_city text, p_limit integer) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.id FROM (
    SELECT n.id, n.created_at, coalesce(coalesce(n.attributes #>> '{area,city}', n.attributes #>> '{place,city}') = p_city, false) AS here,
           row_number() OVER (PARTITION BY n.owner_id ORDER BY n.created_at DESC) > 200 AS many
      FROM core.nodes n
     WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND core.listing_words(n.name, n.attributes) @@ p_q
       AND NOT n.attributes ? 'unlisted' AND (n.attributes ->> 'expires_at')::timestamptz > now()) x
   ORDER BY x.here DESC, x.many, x.created_at DESC LIMIT least(p_limit, 1000)
$$;

-- Konusu benzeyen başkalarının kayıtları (app/agent/match.py suggestions)
CREATE OR REPLACE FUNCTION core.listing_like(p_q text, p_terms text[], p_min real, p_side text, p_limit integer) RETURNS TABLE (id uuid, score real)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  RETURN QUERY
  SELECT x.id, x.score FROM (
    SELECT n.id, n.created_at, n.attributes ->> 'side' AS side,
           greatest(word_similarity(p_q, coalesce(n.attributes ->> 'topic', n.name)), word_similarity(coalesce(n.attributes ->> 'topic', n.name), p_q)) AS score
      FROM core.nodes n
     WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
       AND coalesce(n.attributes ->> 'topic', n.name) %> ANY (p_terms)
       AND n.owner_id <> core.current_owner() AND NOT n.attributes ? 'unlisted'
       AND (n.attributes ->> 'expires_at')::timestamptz > now()) x
   WHERE x.score >= p_min
   ORDER BY (x.side <> p_side) DESC, x.score DESC, x.created_at DESC LIMIT least(p_limit, 200);
END $$;

REVOKE ALL ON FUNCTION core.listing_find(tsquery, text, integer), core.listing_like(text, text[], real, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_find(tsquery, text, integer), core.listing_like(text, text[], real, text, integer) TO n3_app, n3_worker;

COMMIT;
