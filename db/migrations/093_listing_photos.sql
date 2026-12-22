-- =============================================================================
-- 093 — İlan ve talep resimleri (Anayasa 13.11, v1.24).
--
--   * Resim işe (intents) bağlıdır, 086'daki tabloda durur (kind = 'photo'); hangi tür ya da işlem olduğuna bakılmaz.
--     Bir işte en çok 8 resim, sırası `pos`; ilki kapaktır.
--   * Yayındaki kaydın attributes.photos alanı bu sıradan yazılır (app/agent/match.py).
--   * Herkes yalnız yayındaki ve süresi dolmamış kaydın resmini açabilir (core.page_image). Yayından önce ve
--     sonra yalnız sahibi görür. Sahibinin kaldırdığı resim hemen silinir.
--   * Üst veri (konum, cihaz, tarih) kaydedilmeden önce atılır (app/images.py), 086 ile aynı yol.
--
--   * İşin kaydı silinince (034: satır kalır, içeriği boşaltılır) görselleri de silinir; 086'nın sayfa görselleri dahil.
--
-- Çalıştırma (depo klasöründen, 092'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/093_listing_photos.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.page_images ADD COLUMN IF NOT EXISTS pos smallint NOT NULL DEFAULT 0;
ALTER TABLE core.page_images DROP CONSTRAINT IF EXISTS page_images_kind_check;
ALTER TABLE core.page_images ADD CONSTRAINT page_images_kind_check CHECK (kind IN ('logo', 'cover', 'item', 'photo'));

-- İşin sonuna bir resim ekler. Aynı dosya ikinci kez eklenmez. İş kilitlenir: aynı anda gelen yüklemeler sınırı aşmaz.
CREATE OR REPLACE FUNCTION core.job_photo_add(p_intent uuid, p_body bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me  uuid := core.current_owner();
  v_sha bytea := sha256(p_body);
  v_id  uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  PERFORM 1 FROM core.intents i
    WHERE i.id = p_intent AND i.owner_id = v_me AND i.state NOT IN ('closed', 'failed', 'expired', 'cancelled') FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT g.id INTO v_id FROM core.page_images g WHERE g.intent_id = p_intent AND g.kind = 'photo' AND g.sha = v_sha;
  IF FOUND THEN
    RETURN v_id;
  END IF;
  IF (SELECT count(*) FROM core.page_images g WHERE g.intent_id = p_intent AND g.kind = 'photo') >= 8
     OR (SELECT count(*) FROM core.page_images g WHERE g.owner_id = v_me) >= 200 THEN
    RAISE EXCEPTION 'gorsel siniri doldu' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.page_images (owner_id, intent_id, kind, body, sha, pos)
  VALUES (v_me, p_intent, 'photo', p_body, v_sha,
          (SELECT coalesce(max(g.pos), 0) + 1 FROM core.page_images g WHERE g.intent_id = p_intent AND g.kind = 'photo'))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- İşin resimleri tam olarak bu listedir, bu sırayla: listede olmayan silinir. İşe ait olmayan kimlik reddedilir.
CREATE OR REPLACE FUNCTION core.job_photos_set(p_intent uuid, p_ids uuid[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  PERFORM 1 FROM core.intents i WHERE i.id = p_intent AND i.owner_id = v_me FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(p_ids) x(id)
              WHERE NOT EXISTS (SELECT 1 FROM core.page_images g
                                 WHERE g.id = x.id AND g.intent_id = p_intent AND g.kind = 'photo')) THEN
    RAISE EXCEPTION 'resim bu ise ait degil' USING ERRCODE = '22023';
  END IF;
  DELETE FROM core.page_images g WHERE g.intent_id = p_intent AND g.kind = 'photo' AND NOT g.id = ANY (p_ids);
  UPDATE core.page_images g SET pos = x.n
    FROM (SELECT u.id, min(u.n)::smallint AS n FROM unnest(p_ids) WITH ORDINALITY u(id, n) GROUP BY u.id) x
   WHERE g.id = x.id;
END $$;

-- 086'daki işlev; eki: ilan ya da talep resmi yalnız kayıt yayındayken ve süresi dolmamışken açılır.
CREATE OR REPLACE FUNCTION core.page_image(p_id uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT g.body FROM core.page_images g
   WHERE g.id = p_id
     AND EXISTS (SELECT 1 FROM core.nodes n
                  WHERE n.owner_id = g.owner_id AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
                    AND CASE WHEN g.kind = 'photo'
                             THEN n.attributes -> 'photos' ? g.id::text AND (n.attributes ->> 'expires_at')::timestamptz > now()
                             ELSE position(g.id::text IN n.attributes::text) > 0 END)
$$;

-- Kaydı silinen işin görselleri: erase_chat (034) satırı silmez, `erased` yazar; ON DELETE CASCADE çalışmaz.
CREATE OR REPLACE FUNCTION core.page_images_erase() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.page_images WHERE intent_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS page_images_erase ON core.intents;
CREATE TRIGGER page_images_erase AFTER UPDATE OF constraints ON core.intents
  FOR EACH ROW WHEN (NEW.constraints ? 'erased' AND NOT OLD.constraints ? 'erased') EXECUTE FUNCTION core.page_images_erase();
-- Daha önce kaydı silinmiş işlerden kalanlar
DELETE FROM core.page_images g USING core.intents i WHERE i.id = g.intent_id AND i.constraints ? 'erased';

REVOKE ALL ON FUNCTION core.job_photo_add(uuid, bytea), core.job_photos_set(uuid, uuid[]), core.page_image(uuid),
  core.page_images_erase() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.job_photo_add(uuid, bytea), core.job_photos_set(uuid, uuid[]), core.page_image(uuid) TO n3_app;

RESET ROLE;
COMMIT;
