-- =============================================================================
-- 106 — Meslek kısıtları türün tanımından (Anayasa 7.19).
--
-- Kanunun ücret duyurusunu, reklamı ve müşteri yönlendirmeyi kısıtladığı mesleklerde (avukatlık, sağlık) sayfa,
-- randevu ve listede görünme açıktır; bazı yüzeyler kapalıdır. Hangi türde neyin kapalı olduğu koda yazılmaz:
--
--   type.closed      isteğe bağlı liste: quote (teklif ve ilan) | price (fiyat, indirim, kapora) | sponsor (sponsorlu yer,
--                    tanıtım) | review (puan, yorum) | fee (platformun yayın ücreti). Üst türdeki kısıt alt türde de geçer.
--   type.closed_why  isteğe bağlı: sahibine gösterilen neden
--   type.license     isteğe bağlı: yayından önce istenen sicil numarası, {"label": "Baro sicil numarası", "hint": "..."}
--
-- Yeni bir meslek, kaydına closed yazılarak ya da kısıtlı bir üst türe bağlanarak bu kurallara girer. Bir kısıtı
-- kaldırmak (ör. avukat görüşünden sonra fee) yalnız bu listeyi değiştirmektir.
--
-- Uygulama (app/limits.py) formu, teklif yolunu ve ücreti buna göre kurar; sponsorlu yer, tanıtım, kampanya ve yorum
-- burada da durdurulur (doğrudan işlev çağrısı da geçemez).
--
-- Tohum: db/seed/catalog.json'daki hukuk ve sağlık türleri eklenir. Aynı anahtarla modelin kurduğu tür varsa tohumla
-- birleşir (sayfaları ve kullanım sayısı yerinde kalır). Modelin kurduğu hukuk türleri "Hukuk" üst türüne bağlanır.
--
-- Çalıştırma (depo kökünden, 103'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/106_type_limits.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Türün kapalı yüzeyleri: kendisininki ve bütün üstlerininki
CREATE OR REPLACE FUNCTION core.type_closed(p_types text[]) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH RECURSIVE up(k, n) AS (
    SELECT t, 0 FROM unnest(p_types) t
    UNION
    SELECT p.v, up.n + 1 FROM up JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'type' AND t.name = up.k,
           LATERAL jsonb_array_elements_text(CASE jsonb_typeof(t.attributes -> 'parents') WHEN 'array' THEN t.attributes -> 'parents' ELSE '[]' END) p(v)
     WHERE up.n < 6
  )
  SELECT coalesce(array_agg(DISTINCT c.v ORDER BY c.v), '{}') FROM up
    JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'type' AND t.name = up.k,
         LATERAL jsonb_array_elements_text(CASE jsonb_typeof(t.attributes -> 'closed') WHEN 'array' THEN t.attributes -> 'closed' ELSE '[]' END) c(v)
$$;

-- Yayındaki kaydın türünden; rehberdeki işletmenin (türü yazılı değildir) kategorisine bakan türlerden
CREATE OR REPLACE FUNCTION core.listing_closed(p_node uuid) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.type_closed(CASE WHEN n.kind = 'provider' THEN ARRAY(
           SELECT t.name FROM core.nodes t
            WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.status = 'active'
              AND (t.attributes #> '{overture,cats}') ? (n.attributes ->> 'category'))
         ELSE ARRAY[n.attributes ->> 'type'] END)
    FROM core.nodes n WHERE n.id = p_node AND n.kind IN ('listing', 'provider')
$$;
REVOKE ALL ON FUNCTION core.type_closed(text[]), core.listing_closed(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_closed(text[]), core.listing_closed(uuid) TO n3_app, n3_worker;

-- TG_ARGV[0]: kapalıysa kayıt açılmayan yüzey
CREATE OR REPLACE FUNCTION core.closed_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_sponsor uuid := (to_jsonb(NEW) ->> 'sponsor_id')::uuid;   -- tanıtım, sayfa seçilmeden sponsorun bütün sayfaları için de açılır
BEGIN
  IF EXISTS (SELECT 1 FROM core.nodes n
              WHERE (n.id = NEW.listing_id OR NEW.listing_id IS NULL AND n.owner_id = v_sponsor AND n.kind = 'listing' AND n.status = 'active')
                AND TG_ARGV[0] = ANY(coalesce(core.listing_closed(n.id), '{}'))) THEN
    RAISE EXCEPTION 'meslek kisiti: %', TG_ARGV[0] USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION core.closed_guard() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.closed_guard() TO n3_app, n3_worker;

DROP TRIGGER IF EXISTS sponsorships_closed ON core.sponsorships;
CREATE TRIGGER sponsorships_closed BEFORE INSERT ON core.sponsorships FOR EACH ROW EXECUTE FUNCTION core.closed_guard('sponsor');
DROP TRIGGER IF EXISTS campaigns_closed ON core.campaigns;
CREATE TRIGGER campaigns_closed BEFORE INSERT ON core.campaigns FOR EACH ROW EXECUTE FUNCTION core.closed_guard('sponsor');
DROP TRIGGER IF EXISTS promotions_closed ON core.promotions;
CREATE TRIGGER promotions_closed BEFORE INSERT ON core.promotions FOR EACH ROW EXECUTE FUNCTION core.closed_guard('price');
DROP TRIGGER IF EXISTS reviews_closed ON core.reviews;
CREATE TRIGGER reviews_closed BEFORE INSERT ON core.reviews FOR EACH ROW EXECUTE FUNCTION core.closed_guard('review');

-- Tohum türleri: closed taşıyanlar ve onlara bağlı olanlar
WITH s AS (
  SELECT item ->> 'key' AS k, item - 'key' AS a
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
), limited AS (
  SELECT * FROM s WHERE a ? 'closed' OR a -> 'parents' ?| ARRAY(SELECT k FROM s WHERE a ? 'closed')
), merged AS (
  UPDATE core.nodes t SET status = 'active', source = 'catalog', attributes = (t.attributes - 'origin') || l.a
    FROM limited l WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = l.k AND t.source = 'model'
  RETURNING t.name
)
INSERT INTO core.nodes (kind, name, visibility, status, source, attributes)
SELECT 'type', l.k, 'public', 'active', 'catalog', l.a FROM limited l
 WHERE NOT EXISTS (SELECT 1 FROM core.nodes t WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = l.k);

-- Modelin kurduğu hukuk türleri (ör. "Hukuki danışmanlık"): üst türü yazılmamışsa "Hukuk"
UPDATE core.nodes t
   SET attributes = jsonb_set(t.attributes, '{parents}', (CASE jsonb_typeof(t.attributes -> 'parents') WHEN 'array' THEN t.attributes -> 'parents' ELSE '[]' END) || '["hukuk"]')
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.source = 'model' AND t.attributes ->> 'label' ~* '(avukat|hukuk|arabulucu)'
   AND NOT coalesce(t.attributes -> 'parents', '[]') ? 'hukuk';

RESET ROLE;
COMMIT;
