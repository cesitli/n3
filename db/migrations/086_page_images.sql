-- =============================================================================
-- 086 — Sayfa görselleri: işletme sayfasına logo, kapak ve sunduklarının yanına görsel (Anayasa 13.11, v1.17).
--
--   * Görsel bir sayfa işine (intents) bağlıdır; iş silinince silinir, misafirin işi hesaba geçince onunla geçer.
--   * Dosya JPEG'dir. Tarayıcı küçültür, uygulama (app/images.py) yapısını denetler ve üst verisini (konum, cihaz, tarih)
--     atar; burada yalnız boyut sınırı vardır.
--   * Herkes yalnız yayındaki bir sayfada kullanılan görseli açabilir (core.page_image). Sayfa yayından kalkınca ya da
--     yönetim kaldırınca görsel de açılmaz. Taslaktaki görseli yalnız sahibi görür.
--   * Hiçbir yerde kullanılmayan görsel bir gün sonra, aynı işe yeni görsel eklenirken silinir.
--
-- Çalıştırma (depo klasöründen, 085'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/086_page_images.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.page_images (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),   -- adreste görünür: sırası ve zamanı belli olmasın
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  intent_id   uuid NOT NULL REFERENCES core.intents(id) ON DELETE CASCADE,
  kind        text NOT NULL CHECK (kind IN ('logo', 'cover', 'item')),
  body        bytea NOT NULL CHECK (octet_length(body) BETWEEN 100 AND 409600),
  sha         bytea NOT NULL CHECK (octet_length(sha) = 32),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (intent_id, kind, sha)
);
ALTER TABLE core.page_images ALTER COLUMN body SET STORAGE EXTERNAL;   -- JPEG yeniden sıkışmaz
CREATE INDEX IF NOT EXISTS page_images_owner_idx ON core.page_images (owner_id);

ALTER TABLE core.page_images ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.page_images FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS page_images_select ON core.page_images;
CREATE POLICY page_images_select ON core.page_images FOR SELECT TO n3_app
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.page_images TO n3_app;   -- yazma yalnız fonksiyonla

CREATE OR REPLACE FUNCTION core.page_image_add(p_intent uuid, p_kind text, p_body bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_sha  bytea := sha256(p_body);
  v_used text;
  v_id   uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT i.constraints::text INTO v_used FROM core.intents i
   WHERE i.id = p_intent AND i.owner_id = v_me AND i.kind = 'offer_booking' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT g.id INTO v_id FROM core.page_images g WHERE g.intent_id = p_intent AND g.kind = p_kind AND g.sha = v_sha;
  IF FOUND THEN
    UPDATE core.page_images SET created_at = now() WHERE id = v_id;
    RETURN v_id;
  END IF;
  -- taslakta ve yayındaki sayfada geçmeyen, bir günden eski görseller
  v_used := v_used || coalesce((SELECT string_agg(n.attributes::text, ' ') FROM core.nodes n
                                 WHERE n.owner_id = v_me AND n.kind = 'listing'), '');
  DELETE FROM core.page_images g
   WHERE g.intent_id = p_intent AND g.created_at < now() - interval '1 day' AND position(g.id::text IN v_used) = 0;
  IF (SELECT count(*) FROM core.page_images g WHERE g.intent_id = p_intent) >= 60
     OR (SELECT count(*) FROM core.page_images g WHERE g.owner_id = v_me) >= 200 THEN
    RAISE EXCEPTION 'gorsel siniri doldu' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.page_images (owner_id, intent_id, kind, body, sha) VALUES (v_me, p_intent, p_kind, p_body, v_sha)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Yayındaki bir sayfada kullanılan görsel (oturum gerekmez). Görselin sahibi ile sayfanın sahibi aynı olmalıdır.
CREATE OR REPLACE FUNCTION core.page_image(p_id uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT g.body FROM core.page_images g
   WHERE g.id = p_id
     AND EXISTS (SELECT 1 FROM core.nodes n
                  WHERE n.owner_id = g.owner_id AND n.kind = 'listing' AND n.visibility = 'public' AND n.status = 'active'
                    AND position(g.id::text IN n.attributes::text) > 0)
$$;

-- Misafirin işi hesaba geçince (008) görselleri de geçer.
CREATE OR REPLACE FUNCTION core.page_images_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.page_images SET owner_id = NEW.owner_id WHERE intent_id = NEW.id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS page_images_follow ON core.intents;
CREATE TRIGGER page_images_follow AFTER UPDATE OF owner_id ON core.intents
  FOR EACH ROW WHEN (OLD.owner_id IS DISTINCT FROM NEW.owner_id) EXECUTE FUNCTION core.page_images_follow();

-- 084'ten beri randevu ayarının içinde iletişimin bir kopyası (gizlenen numara dahil) kalıyordu. Sayfada hiç gösterilmedi;
-- açık olan iletişim zaten attributes.contact altındadır. Kopya silinir.
UPDATE core.nodes SET attributes = attributes #- '{booking,contact}'
 WHERE kind = 'listing' AND attributes -> 'booking' ? 'contact';

REVOKE ALL ON FUNCTION core.page_image_add(uuid, text, bytea), core.page_image(uuid), core.page_images_follow() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.page_image_add(uuid, text, bytea), core.page_image(uuid) TO n3_app;

RESET ROLE;
COMMIT;
