-- =============================================================================
-- 095 — Türün işlem başına cümlesi: ana ekran örnekleri ve giriş sayfası düğmeleri sözlükten.
--
-- Tür adı ile işlemin kalıbı ("{tur} almak istiyorum") her türde doğru cümle kurmuyordu ("Konaklama satmak
-- istiyorum", "Emlakçı almak istiyorum"). Cümle artık türün kaydındadır:
--
--   type.say   isteğe bağlı: {"<işlem anahtarı>": "<cümle>"}, ör. {"buy": "Ev almak istiyorum"}
--
-- Alım, satım ve kiralama örneği ve giriş sayfası düğmesi yalnız türün kaydında cümlesi olan işlem için çıkar;
-- hizmet işlemlerinde (teklif, randevu) yolun kalıbı tür adıyla kurulur (app/directory.py sentences).
-- Biçim uygulamada denetlenir (metin değilse yok sayılır). Yönetici bir türe cümle ekleyebilir; verilen ezilmez.
--
-- Tohum: db/seed/catalog.json'daki say değerleri, tohum türünde henüz yoksa eklenir.
--
-- Çalıştırma (depo kökünden, 094'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/095_type_phrases.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

WITH s AS (
  SELECT item ->> 'key' AS k, item -> 'say' AS v
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
   WHERE jsonb_typeof(item -> 'say') = 'object'
)
UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{say}', s.v)
  FROM s
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = s.k
   AND NOT t.attributes ? 'say';

COMMIT;
