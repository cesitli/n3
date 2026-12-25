-- =============================================================================
-- 109 — Her işlem kendi sonucuyla biter (çekirdek denklem: ... × İşlem = Sonuç).
--
-- Ana ekranda altı işlem aynı sonucu gösteriyordu ("Gelen bir teklifi seçtim"), sayfa kurmanın sonucu yoktu.
--   1. Tohumdaki işlemler sonuç adını kayıtlarında taşır (db/seed/actions.json, `result`: "Satıldı", "Kiralandı" ...).
--      031 yeniden çalıştırılır; tekrar çalıştırılabilir, yöneticinin düzenledikleri kalır.
--   2. Kapanan işe bu ad yazılır: platformda gerçekleşen her başarılı sonuçta (108'de yalnız listedeki ilkindeydi).
--      Sonuç türü (030) değişmez; platform dışı ve olumsuz sonuçlar kendi adıyla kalır. Kapanmış eski işlere dokunulmaz.
--   3. 108'den önce modelin kurduğu belge işlemlerine sonuç adı eklenir: "Fatura kesmek" → "Fatura hazırlandı".
--   4. Modelin kurduğu "İşletme sayfası kurmak" işlemi kapatılır: "Sayfa kurmak" ile aynı iştir ama sayfa yerine belge
--      hazırlıyordu. Silinmez; yönetici Yönetim > İşlemler ekranından yeniden açabilir. Bir kez kapatılır: yönetici yeniden
--      açtıysa bu dosya tekrar çalışınca dokunmaz.
--
-- Çalıştırma (depo klasöründen, 108'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/109_action_results.sql
-- =============================================================================
\set ON_ERROR_STOP on
\ir 031_actions.sql
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.intent_result_name() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_name text;
BEGIN
  SELECT a.attributes ->> 'result' INTO v_name
    FROM core.nodes a
    JOIN core.nodes o ON o.owner_id IS NULL AND o.kind = 'outcome' AND o.name = NEW.result ->> 'outcome'
                     AND o.attributes ->> 'state' = 'closed' AND (o.attributes ->> 'on_platform')::boolean
   WHERE a.owner_id IS NULL AND a.kind = 'action' AND a.name = coalesce(NEW.constraints ->> 'route', NEW.kind);
  IF v_name IS NOT NULL THEN
    NEW.result := jsonb_set(NEW.result, '{label}', to_jsonb(v_name));
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION core.intent_result_name() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.intent_result_name() TO n3_app, n3_worker;

-- 4. Sayfa kurmanın ikinci, yanlış tanımı (3'ten önce: adı olmayan kayıt bir kez kapatılır, yeniden açılana dokunulmaz)
UPDATE core.nodes
   SET status = 'archived', visibility = 'private',
       attributes = attributes || '{"result": "İşletme sayfası hazırlandı"}'
 WHERE owner_id IS NULL AND kind = 'action' AND source = 'model' AND name = 'isletme_sayfasi_kurmak'
   AND attributes ->> 'flow' = 'record' AND NOT attributes ? 'result';

-- 3. Belge işleminin adı: belgenin adı, yoksa işlemin adından fiili atılmış hali (app/agent/actionbuild.py ile aynı)
WITH named AS (
  SELECT id, coalesce(nullif(btrim(attributes ->> 'doc'), ''),
                      regexp_replace(attributes ->> 'label', '\s+\S+m[ae]k$', '')) || ' hazırlandı' AS done
    FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'action' AND source = 'model' AND attributes ->> 'flow' = 'record'
     AND NOT attributes ? 'result')
UPDATE core.nodes n SET attributes = n.attributes || jsonb_build_object('result', named.done)
  FROM named
 WHERE n.id = named.id AND length(named.done) BETWEEN 3 AND 40 AND named.done !~ '[0-9@/<>]';
COMMIT;
