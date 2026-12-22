-- =============================================================================
-- 088 — İlan sahnesi: tür × işlem × yan için bir kez üretilen çizim (Anayasa 1.2; 079'daki şablonun görsel karşılığı).
--
-- Logodaki adam ilandaki işi yapar (bisiklete biner, gömleği satar). Sahne ilana değil (tür, işlem, yan) üçlüsüne
-- aittir: bir kez üretilir, aynı türdeki bütün ilanlar kullanır. Tür ve işlem veridedir; hiçbiri için kod yoktur.
--
--   * Yayına giren ilan sahnesini sıraya koyar (tetikleyici). İlan yayını hiçbir koşulda sahneyi beklemez, sahne
--     yüzünden durmaz.
--   * Arka plan görevi (python -m app.scenes.worker) sıradakini alır, modele çizdirir, çekirdek denetler ve çizer,
--     model çizime başlığını bilmeden bakar; tanımazsa bir kez daha denenir, yine olmazsa sahne 'failed' kalır ve
--     ilanda düz tabela görünür.
--   * Modele ilanın metni, sahibi ya da cevapları gitmez: yalnız türün ve işlemin adı.
--   * Yalnız normal riskli işlem ve tekil ilan; işletme sayfasının kendi görselleri vardır (086).
--
-- Kötü çıkan bir sahneyi kapatmak: UPDATE core.scenes SET status = 'failed' WHERE id = '<adresteki kimlik>';
-- Yeniden ürettirmek:             UPDATE core.scenes SET status = 'pending', tries = 0 WHERE id = '...';
--
-- Çalıştırma (depo klasöründen, 087'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/088_scenes.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.scenes (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),   -- adreste görünür
  type_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  action_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  side        text NOT NULL CHECK (side IN ('demand', 'supply')),
  status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'ready', 'failed')),
  tries       smallint NOT NULL DEFAULT 0,
  body        jsonb CHECK (body IS NULL OR (jsonb_typeof(body) = 'object' AND pg_column_size(body) <= 32768)),
  locked_at   timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (type_id, action_id, side),
  CHECK (status <> 'ready' OR body IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS scenes_queue_idx ON core.scenes (created_at) WHERE status IN ('pending', 'running');

-- Uygulamaya kapalı (ilke yok): yalnız aşağıdaki işlevlerle
ALTER TABLE core.scenes ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.scenes FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.scenes FROM PUBLIC;

-- Yayındaki tekil ilanın sahnesi sıraya girer (varsa dokunulmaz). Türü ya da işlemi bilinmeyen ilanda bir şey olmaz.
CREATE OR REPLACE FUNCTION core.scene_want(p_attrs jsonb) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  INSERT INTO core.scenes (type_id, action_id, side)
  SELECT t.id, a.id, p_attrs ->> 'side'
    FROM core.nodes t, core.nodes a
   WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = p_attrs ->> 'type' AND t.status = 'active'
     AND a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_attrs ->> 'kind' AND a.status = 'active'
     AND a.attributes ->> 'risk' = 'normal' AND a.attributes ->> 'flow' IS DISTINCT FROM 'page_setup'
     AND p_attrs ->> 'side' IN ('demand', 'supply') AND NOT p_attrs ? 'unlisted'
  ON CONFLICT DO NOTHING
$$;

CREATE OR REPLACE FUNCTION core.scenes_listing() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.scene_want(NEW.attributes);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS scenes_listing_new ON core.nodes;
CREATE TRIGGER scenes_listing_new AFTER INSERT ON core.nodes FOR EACH ROW
  WHEN (NEW.kind = 'listing' AND NEW.visibility = 'public' AND NEW.status = 'active' AND NEW.attributes ? 'type')
  EXECUTE FUNCTION core.scenes_listing();
DROP TRIGGER IF EXISTS scenes_listing_edit ON core.nodes;
CREATE TRIGGER scenes_listing_edit AFTER UPDATE OF attributes, status, visibility ON core.nodes FOR EACH ROW
  WHEN (NEW.kind = 'listing' AND NEW.visibility = 'public' AND NEW.status = 'active' AND NEW.attributes ? 'type'
        AND (OLD.status, OLD.visibility, OLD.attributes ->> 'type', OLD.attributes ->> 'kind', OLD.attributes ->> 'side')
            IS DISTINCT FROM
            (NEW.status, NEW.visibility, NEW.attributes ->> 'type', NEW.attributes ->> 'kind', NEW.attributes ->> 'side'))
  EXECUTE FUNCTION core.scenes_listing();

-- Görev: sıradaki sahne. Yalnız yayında ilanı olan çift alınır (boşa üretilmez); çok ilanı olan önce.
--   p_daily: son 24 saatte en çok kaç üretim (masraf tavanı). Yarıda kalan üretim 15, teknik hatayla biten 30 dakika
--            sonra yeniden alınır; en çok üç kez.
--   owner_id: model çağrılarının yazıldığı hesap (o türdeki en yeni ilanın sahibi; günlük hakkından düşmez).
CREATE OR REPLACE FUNCTION core.scene_claim(p_daily integer)
RETURNS TABLE (id uuid, type_key text, action_key text, side text, owner_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
#variable_conflict use_column
DECLARE
  v_id    uuid;
  v_owner uuid;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('core.scene_claim', 0));   -- tavan iki görevde birden aşılmasın
  UPDATE core.scenes s SET status = 'failed', updated_at = now()   -- üç kez yarıda kalan
   WHERE s.status = 'running' AND s.tries >= 3 AND s.locked_at < now() - interval '15 minutes';
  IF (SELECT coalesce(sum(s.tries), 0) FROM core.scenes s WHERE s.locked_at > now() - interval '1 day') >= p_daily THEN
    RETURN;
  END IF;
  SELECT s.id, l.owner INTO v_id, v_owner
    FROM core.scenes s
    JOIN core.nodes t ON t.id = s.type_id AND t.status = 'active'
    JOIN core.nodes a ON a.id = s.action_id AND a.status = 'active'
    CROSS JOIN LATERAL (
      SELECT count(*) AS n, (array_agg(n.owner_id ORDER BY n.created_at DESC))[1] AS owner
        FROM core.nodes n
       WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
         AND n.attributes ->> 'type' = t.name AND n.attributes ->> 'kind' = a.name AND n.attributes ->> 'side' = s.side
         AND (n.attributes ->> 'expires_at')::timestamptz > now()) l
   WHERE l.n > 0 AND s.tries < 3
     AND (s.status = 'pending' AND (s.locked_at IS NULL OR s.locked_at < now() - interval '30 minutes')
          OR s.status = 'running' AND s.locked_at < now() - interval '15 minutes')
   ORDER BY l.n DESC, s.created_at
   LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
  IF v_id IS NULL THEN
    RETURN;
  END IF;
  RETURN QUERY
    UPDATE core.scenes s SET status = 'running', tries = s.tries + 1, locked_at = now(), updated_at = now()
      FROM core.nodes t, core.nodes a
     WHERE s.id = v_id AND t.id = s.type_id AND a.id = s.action_id
    RETURNING s.id, t.name, a.name, s.side, v_owner;
END $$;

-- Görev: sonucu yazar. p_body: denetimden geçen çizim. NULL ise p_final: çizim tanınmadı (kapanır), değilse teknik hata.
CREATE OR REPLACE FUNCTION core.scene_done(p_id uuid, p_body jsonb, p_final boolean) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.scenes
     SET status = CASE WHEN p_body IS NOT NULL THEN 'ready' WHEN p_final OR tries >= 3 THEN 'failed' ELSE 'pending' END,
         body = p_body, updated_at = now()
   WHERE id = p_id AND status = 'running'
  RETURNING status
$$;

-- İlan sayfası: hazır sahnenin kimliği (yoksa NULL) ve çizimin kendisi. Kişisel veri içermez, herkese açıktır.
CREATE OR REPLACE FUNCTION core.scene_for(p_type text, p_action text, p_side text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT s.id FROM core.scenes s
    JOIN core.nodes t ON t.id = s.type_id AND t.owner_id IS NULL AND t.kind = 'type' AND t.name = p_type
    JOIN core.nodes a ON a.id = s.action_id AND a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_action
   WHERE s.side = p_side AND s.status = 'ready'
$$;
CREATE OR REPLACE FUNCTION core.scene_body(p_id uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT s.body FROM core.scenes s WHERE s.id = p_id AND s.status = 'ready'
$$;

REVOKE ALL ON FUNCTION core.scene_want(jsonb), core.scenes_listing(), core.scene_claim(integer),
                       core.scene_done(uuid, jsonb, boolean), core.scene_for(text, text, text), core.scene_body(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.scene_claim(integer), core.scene_done(uuid, jsonb, boolean),
                          core.scene_for(text, text, text), core.scene_body(uuid) TO n3_app;

-- Bugün yayında olan ilanlar da sıraya girer
SELECT core.scene_want(x.a) FROM (
  SELECT DISTINCT jsonb_build_object('type', n.attributes ->> 'type', 'kind', n.attributes ->> 'kind',
                                     'side', n.attributes ->> 'side') AS a
    FROM core.nodes n
   WHERE n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active' AND n.attributes ? 'type'
     AND NOT n.attributes ? 'unlisted') x;

RESET ROLE;
COMMIT;
