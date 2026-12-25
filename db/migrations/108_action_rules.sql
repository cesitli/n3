-- =============================================================================
-- 108 — Yeni işlemler kurallarla kendiliğinden açılır, kendi sonucuyla kapanır (Anayasa 6.7, v1.36).
--
-- Proje sahibinin kararı (25 Aralık 2026): sözlükte olmayan işlemler ona tek tek sorulmaz. Tanımı model kurar,
-- çekirdek denetler. 031 yeniden çalıştırılır (tekrar çalıştırılabilir), içindeki değişiklikler:
--   - Para ve hukuk işlemleri de öneren kullanıcıda hemen yürür, 5 farklı kullanıcıda herkese açılır.
--     Sağlık ve kapalı alanlar (db/seed/action_areas.json: işe alım, bağış toplama) yönetici onayını bekler.
--   - Modelin önerdiği işlemde deftere yazan (ücret) adım olamaz.
--   - `result`: işlemin başarılı kapanışının adı ("Aidat toplandı"); `area`: kapalı alan.
--
-- Bu dosyanın eklediği: iş kapanırken, işlemin kendi sonuç adı varsa kayda o ad yazılır. Sonuç türü (030) değişmez;
-- hangi yoldan kapanırsa kapansın (teklif seçimi, iki tarafın onayı, belge, ilan) aynı kural geçerlidir.
--
-- Çalıştırma (depo klasöründen, 107'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/108_action_rules.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Ad yalnız işlemin asıl sonucunda kullanılır: listedeki ilk başarılı ve platformda gerçekleşen sonuç (app/equation.py ile aynı)
CREATE OR REPLACE FUNCTION core.intent_result_name() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_name text;
  v_main text;
BEGIN
  SELECT a.attributes ->> 'result',
         (SELECT o.name FROM jsonb_array_elements_text(CASE jsonb_typeof(a.attributes -> 'outcomes') WHEN 'array' THEN a.attributes -> 'outcomes' ELSE '[]' END)
                 WITH ORDINALITY x(k, n)
            JOIN core.nodes o ON o.owner_id IS NULL AND o.kind = 'outcome' AND o.name = x.k AND o.status = 'active'
           WHERE o.attributes ->> 'state' = 'closed' AND (o.attributes ->> 'on_platform')::boolean
           ORDER BY x.n LIMIT 1)
    INTO v_name, v_main
    FROM core.nodes a
   WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = coalesce(NEW.constraints ->> 'route', NEW.kind);
  IF v_name IS NOT NULL AND v_main = NEW.result ->> 'outcome' THEN
    NEW.result := jsonb_set(NEW.result, '{label}', to_jsonb(v_name));
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION core.intent_result_name() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.intent_result_name() TO n3_app, n3_worker;
DROP TRIGGER IF EXISTS intent_result_name ON core.intents;
CREATE TRIGGER intent_result_name BEFORE UPDATE OF result ON core.intents
  FOR EACH ROW WHEN (NEW.result IS NOT NULL AND NEW.result ? 'outcome' AND OLD.result IS DISTINCT FROM NEW.result)
  EXECUTE FUNCTION core.intent_result_name();
COMMIT;
