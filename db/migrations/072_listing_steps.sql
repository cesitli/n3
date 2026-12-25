-- =============================================================================
-- 072 — Satış ve ilan akışının soruları ve ücret adımı (031 ve 045'in devamı).
--
--   * İşlem sözlüğü (db/seed/actions.json): satan / ilan veren tarafta fiyat tek tutar olarak sorulur
--     (steps[].measure = 'money', `short` özetteki kısa ad, `later` "Fiyatı sonra konuşalım" kaçışı). Yayından
--     önce bir ücret adımı vardır (`price`: 055 fiyat sözlüğündeki kalemin anahtarı). Tutar burada yazmaz; kalemin
--     fiyatı açılana kadar adım "şu an ücretsiz" görünür ve ilan ücretsiz yayınlanır.
--   * Tür kataloğu (db/seed/catalog.json): çevredeki kolaylıklar gayrimenkulün alanıdır (alt türlere miras geçer);
--     "ev" konutun kalem sözcüğüdür; emlakçı bir satış nesnesi değildir, satış yolundan çıkar.
--   * Yöneticinin değiştirdiği alan, sözcük ya da yol ezilmez.
--
-- 031'i yeniden çalıştırır: adımda `price`, `short`, `later` tanınır ve işlem tohumu yazılır.
-- Çalıştırma (depo klasöründen, 071'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/072_listing_steps.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Türün alanları: yalnız türde henüz alan yoksa (045'teki kural).
UPDATE core.nodes t SET attributes = t.attributes || jsonb_build_object('fields', s.item -> 'fields')
  FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') s(item)
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = s.item ->> 'key' AND s.item ->> 'key' = 'gayrimenkul'
   AND s.item ? 'fields' AND NOT t.attributes ? 'fields';

UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{item_words}', '["ev"]'::jsonb || (t.attributes -> 'item_words'))
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = 'konut'
   AND jsonb_typeof(t.attributes -> 'item_words') = 'array' AND NOT t.attributes -> 'item_words' ? 'ev'
   AND jsonb_array_length(t.attributes -> 'item_words') < 20;

-- Yalnız eski tohum değeri duruyorsa değişir.
UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{routes}', '["buy", "rent"]')
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = 'emlak'
   AND t.attributes -> 'routes' = '["buy", "rent", "sell_asset"]'::jsonb;

RESET ROLE;
COMMIT;
