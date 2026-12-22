-- =============================================================================
-- 094 — Arama motorlarında görünürlük türün tanımından; giriş sayfaları işin ilk adımı (Anayasa 13.13).
--
-- Arama sonucundan ya da bir yapay zekâ asistanından gelen kişi işin girişine düşer: /samsun/ilkadim/elektrik
-- sayfası türün ve konumun hazır geldiği, işi tek dokunuşla başlatan sayfadır. Sistemde kayıt olması gerekmez.
-- Hangi türün aramaya açılacağı koda yazılmaz, sözlükteki tür kaydındadır:
--
--   type.search        isteğe bağlı: default | consent | never; yoksa üst türden. Hiçbirinde yoksa ve adı sağlık,
--                      siyasi görev ya da dernek gibi özel nitelikli bir konuya işaret ediyorsa never, değilse default
--                      never: giriş sayfası da açılmaz (kamu görevi ve sivil toplum: özel nitelikli veri)
--   journey.start       isteğe bağlı: işi başlatan cümle, "{tur}" yer tutucusuyla ("{tur} arıyorum, ...")
--   journey.start_label isteğe bağlı: düğmenin adı ("Teklif topla")
--
-- Tohum: db/seed/catalog.json'daki değerler var olan tohum kayıtlarına yalnız kayıtta henüz yoksa eklenir
-- (yöneticinin verdiği değer ezilmez). Biçim uygulamada denetlenir; bilinmeyen değer yok sayılır.
--
-- Çalıştırma (depo kökünden; 093'e bağlı değil, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/094_search_policy.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set catalog `cat db/seed/catalog.json`
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

WITH s AS (
  SELECT item ->> 'key' AS k, item ->> 'search' AS v
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'type') AS x(item)
   WHERE item ? 'search'
)
UPDATE core.nodes t SET attributes = jsonb_set(t.attributes, '{search}', to_jsonb(s.v))
  FROM s
 WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = s.k
   AND NOT t.attributes ? 'search';

WITH s AS (
  SELECT item ->> 'key' AS k, item ->> 'start' AS v, item ->> 'start_label' AS l
    FROM jsonb_array_elements(:'catalog'::jsonb -> 'journey') AS x(item)
   WHERE item ? 'start'
)
UPDATE core.nodes t SET attributes = t.attributes || jsonb_build_object('start', s.v, 'start_label', s.l)
  FROM s
 WHERE t.owner_id IS NULL AND t.kind = 'journey' AND t.name = s.k
   AND NOT t.attributes ? 'start';

COMMIT;
