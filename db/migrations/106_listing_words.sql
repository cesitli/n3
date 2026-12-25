-- =============================================================================
-- 106 — Cümleyle arama: yayındaki kaydın sözcükleri (app/agent/find.py).
--
-- "sadece mavi renkli bmw 500000 e kadar" yazılınca aday kayıtlar buradan gelir: kaydın adı, konusu, görünen bilgileri
-- (Marka: BMW, Renk: Mavi), türü, onaylı metni ve işletme sayfasında sunulanların adı ile özellikleri. Hangi türün hangi
-- özelliği olduğu burada yazmaz; her tür ve işlem aynı dizini kullanır. Yalnız herkese açık kayıtta zaten görünen
-- bilgiler okunur. Tutar ve ölçü karşılaştırması uygulamadadır; dizin yalnız adayları getirir.
--
-- Bu dosya çalıştırılmadan da arama çalışır (en yeni kayıtlara bakar); kayıt sayısı büyüyünce gereklidir.
--
-- Çalıştırma (105'ten sonra, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/106_listing_words.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE OR REPLACE FUNCTION core.listing_words(p_name text, p_attrs jsonb)
RETURNS tsvector LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = pg_catalog
AS $$
  SELECT to_tsvector('simple'::regconfig, left(lower(translate(
           concat_ws(' ', p_name, 'tyq' || regexp_replace(p_attrs ->> 'type', '[^[:alnum:]]', '', 'g'), p_attrs ->> 'topic', p_attrs ->> 'object', p_attrs ->> 'type_label', p_attrs -> 'fields', p_attrs -> 'offerings', p_attrs ->> 'text'),
           'çğıöşüâîûÇĞİÖŞÜÂÎÛI', 'cgiosuaiucgiosuaiui')), 60000))
$$;
REVOKE ALL ON FUNCTION core.listing_words(text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.listing_words(text, jsonb) TO n3_app, n3_worker;

CREATE INDEX IF NOT EXISTS nodes_listing_words ON core.nodes USING gin (core.listing_words(name, attributes))
  WHERE kind = 'listing' AND visibility = 'public' AND status = 'active';

COMMIT;
