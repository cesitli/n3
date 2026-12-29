-- =============================================================================
-- 131 — Sağlıkta genel alanlar içeride, hekim işi dışarıda (Anayasa 7.19, v1.48).
--
-- 107, "Sağlık" üst türünün kısıtlarını altındaki her mesleğe aynen veriyordu; diyetisyen, psikolog ve fizyoterapist de
-- hekim gibi teklif veremiyordu. Yönetmelik (12 Kasım 2025) herkese açık fiyatı, indirimi, ücretli reklamı ve memnuniyet
-- paylaşımını kısıtlar; soran kişiye özel teklifi değil.
--
--   type.open    isteğe bağlı liste: üst türün kapattığı yüzeylerden bu türde açık olanlar. Yazmayan tür (yeni açılan da)
--                bütün kısıtları alır. Uygulamadaki karşılığı: app/catalog.py closed_in.
--
-- Tohum (db/seed/catalog.json): `open` taşıyan türler güncellenir; dil ve konuşma terapisti, odyolog, podolog,
-- ergoterapist, ebe, evde hemşirelik, gözlükçü ve bakıcı eklenir. Hiçbir sayfa, iş ya da kayıt silinmez.
--
-- Çalıştırma (depo kökünden, 130'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/131_health_open.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Türün kapalı yüzeyleri: kendisininki ve üstlerininki; yol üstündeki bir türün `open` dediği, onun üstünden gelmez
CREATE OR REPLACE FUNCTION core.type_closed(p_types text[]) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH RECURSIVE up(k, n, opened) AS (
    SELECT t, 0, '{}'::text[] FROM unnest(p_types) t
    UNION
    SELECT p.v, up.n + 1, up.opened || ARRAY(
             SELECT o.v FROM jsonb_array_elements_text(CASE jsonb_typeof(t.attributes -> 'open') WHEN 'array' THEN t.attributes -> 'open' ELSE '[]' END) o(v))
      FROM up JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'type' AND t.name = up.k,
           LATERAL jsonb_array_elements_text(CASE jsonb_typeof(t.attributes -> 'parents') WHEN 'array' THEN t.attributes -> 'parents' ELSE '[]' END) p(v)
     WHERE up.n < 6
  )
  SELECT coalesce(array_agg(DISTINCT c.v ORDER BY c.v), '{}') FROM up
    JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'type' AND t.name = up.k,
         LATERAL jsonb_array_elements_text(CASE jsonb_typeof(t.attributes -> 'closed') WHEN 'array' THEN t.attributes -> 'closed' ELSE '[]' END) c(v)
   WHERE c.v <> ALL (up.opened)
$$;
REVOKE ALL ON FUNCTION core.type_closed(text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_closed(text[]) TO n3_app, n3_worker;

CREATE TEMP TABLE _ht ON COMMIT DROP AS
SELECT item ->> 'key' AS k, item - 'key' AS a FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
 WHERE item ? 'open' OR item ->> 'key' = 'bakici';

-- Aynı adla modelin kurduğu tür varsa tohumla birleşir; sayfaları ve kullanım sayısı yerinde kalır
UPDATE core.nodes t SET status = 'active', source = 'catalog', attributes = (t.attributes - 'origin') || h.a
  FROM _ht h WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = h.k AND t.source = 'model';

-- Var olan katalog türü: yalnız kısıtı, nedeni ve boş bırakılmış işletme kategorisi değişir; yöneticinin düzeltmeleri kalır
UPDATE core.nodes t
   SET attributes = (CASE WHEN t.attributes #> '{overture,cats}' = '[]' THEN t.attributes - 'overture' ELSE t.attributes END)
                    || jsonb_strip_nulls(jsonb_build_object('open', h.a -> 'open', 'closed_why', h.a -> 'closed_why'))
  FROM _ht h WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = h.k AND t.source <> 'model' AND NOT t.attributes ? 'open';

INSERT INTO core.nodes (kind, name, visibility, status, source, attributes)
SELECT 'type', h.k, 'public', 'active', 'catalog', h.a FROM _ht h
 WHERE NOT EXISTS (SELECT 1 FROM core.nodes t WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = h.k);

RESET ROLE;
COMMIT;
