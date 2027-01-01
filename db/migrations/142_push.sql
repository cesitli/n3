-- =============================================================================
-- 142 — Site kapalıyken bildirim; fiyatı yazılmamış ürüne sipariş.
--
-- Haberler (app/news.py) yalnız site açıkken görünüyordu. Kişi isterse telefonuna ya da bilgisayarına da düşer:
--   * core.push_subs: bildirime izin verilen cihazlar. Yalnız tarayıcının verdiği adres durur; ne yazı ne numara.
--     Bir cihaz tek hesabındır: başka hesapla giriş yapılınca yenisine geçer.
--   * core.push_due: o kişiye yeni bir şey yazılmışsa (ya da bir saattir bakılmamışsa: hatırlatmalar) sıradaki cihazlar.
--     Birden çok işçi aynı cihazı almaz. Ne söyleneceğine app/push.py karar verir.
--   * told: o cihaza söylenmiş haberlerin anahtarları; aynı haber iki kez gitmez.
-- Ayrıca 063'teki sipariş tetikleyicisi, fiyatı yazılmamış ürün sipariş edilince hata verip siparişi düşürüyordu; düzeltildi.
-- Çalıştırılmazsa bildirim açma düğmesi görünmez, haberler site içinde bugünkü gibi çıkar.
--
-- Çalıştırma (depo klasöründen, 141'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -v ON_ERROR_STOP=1 -p 5436 -d n3_dev -f db/migrations/142_push.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.push_subs (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id   uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  endpoint   text NOT NULL UNIQUE CHECK (endpoint ~ '^https://' AND length(endpoint) BETWEEN 20 AND 1000),
  told       jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(told) = 'object' AND pg_column_size(told) < 16384),
  fresh      text[] NOT NULL DEFAULT '{}',                    -- son dürtmede söylenecek haberlerin anahtarları
  fails      smallint NOT NULL DEFAULT 0,
  checked_at timestamptz NOT NULL DEFAULT now(),
  sent_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS push_subs_owner_idx ON core.push_subs (owner_id);
CREATE INDEX IF NOT EXISTS push_subs_checked_idx ON core.push_subs (checked_at);
CREATE INDEX IF NOT EXISTS jobs_notify_owner_idx ON core.jobs (owner_id, created_at) WHERE job_type = 'notify_owner';
ALTER TABLE core.push_subs ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.push_subs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS push_subs_own ON core.push_subs;
CREATE POLICY push_subs_own ON core.push_subs FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()));
REVOKE ALL ON core.push_subs FROM PUBLIC;
GRANT SELECT ON core.push_subs TO n3_app, n3_worker;          -- yazma yalnız aşağıdaki işlevlerle

-- Bu cihazda bildirim açıldı. p_told: şu an bekleyen haberler; açar açmaz eskiler yağmasın.
CREATE OR REPLACE FUNCTION core.push_open(p_endpoint text, p_told jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.current_owner();
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'sahip baglami yok' USING ERRCODE = '42501';
  END IF;
  IF (SELECT count(*) FROM core.push_subs WHERE owner_id = v_me AND endpoint <> p_endpoint) >= 10 THEN      -- en eski cihaz yer açar
    DELETE FROM core.push_subs WHERE id = (SELECT id FROM core.push_subs WHERE owner_id = v_me ORDER BY created_at LIMIT 1);
  END IF;
  INSERT INTO core.push_subs AS s (owner_id, endpoint, told) VALUES (v_me, p_endpoint, coalesce(p_told, '{}'))
  ON CONFLICT (endpoint) DO UPDATE SET owner_id = EXCLUDED.owner_id, fails = 0,
         told = CASE WHEN s.owner_id = EXCLUDED.owner_id THEN s.told ELSE EXCLUDED.told END,
         fresh = CASE WHEN s.owner_id = EXCLUDED.owner_id THEN s.fresh ELSE '{}' END;
  RETURN true;
END $$;

-- Cihazın adresi yalnız o cihazda bilinir: bilen kapatabilir (çıkış yapılmış cihaz da).
CREATE OR REPLACE FUNCTION core.push_close(p_endpoint text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  DELETE FROM core.push_subs WHERE endpoint = p_endpoint;
  RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION core.push_due(p_kinds text[], p_limit integer DEFAULT 200)
RETURNS TABLE (id uuid, owner_id uuid, endpoint text, told jsonb)
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH pick AS (
    SELECT s.id FROM core.push_subs s
     WHERE s.checked_at < now() - interval '1 hour'
        OR EXISTS (SELECT 1 FROM core.events e WHERE e.owner_id = s.owner_id AND e.created_at > s.checked_at AND e.kind = ANY (p_kinds))
        OR EXISTS (SELECT 1 FROM core.jobs j WHERE j.owner_id = s.owner_id AND j.job_type = 'notify_owner' AND j.created_at > s.checked_at)
     ORDER BY s.checked_at LIMIT greatest(1, least(p_limit, 1000)) FOR UPDATE SKIP LOCKED)
  UPDATE core.push_subs s SET checked_at = now() FROM pick WHERE s.id = pick.id
  RETURNING s.id, s.owner_id, s.endpoint, s.told
$$;

-- Sonuç: gitti (told ve fresh yazılır), cihaz artık yok (silinir) ya da gidemedi (20 kez üst üste olursa silinir).
CREATE OR REPLACE FUNCTION core.push_result(p_id uuid, p_state text, p_told jsonb DEFAULT NULL, p_fresh text[] DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF p_state = 'sent' THEN
    UPDATE core.push_subs SET told = coalesce(p_told, told), fresh = coalesce(p_fresh, fresh), fails = 0, sent_at = now() WHERE id = p_id;
  ELSIF p_state = 'quiet' THEN
    UPDATE core.push_subs SET told = coalesce(p_told, told) WHERE id = p_id;
  ELSIF p_state = 'gone' THEN
    DELETE FROM core.push_subs WHERE id = p_id;
  ELSE
    UPDATE core.push_subs SET fails = fails + 1, checked_at = now() - interval '50 minutes' WHERE id = p_id;      -- on dakika sonra yeniden
    DELETE FROM core.push_subs WHERE id = p_id AND fails >= 20;
  END IF;
END $$;

REVOKE ALL ON FUNCTION core.push_open(text, jsonb), core.push_close(text), core.push_due(text[], integer), core.push_result(uuid, text, jsonb, text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.push_open(text, jsonb), core.push_close(text), core.push_due(text[], integer), core.push_result(uuid, text, jsonb, text[]) TO n3_app, n3_worker;

-- 063'teki tetikleyicinin aynısı; fiyatı yazılmamış üründe kampanya aranmaz, sipariş olduğu gibi yazılır.
CREATE OR REPLACE FUNCTION core.promo_apply_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  it    jsonb;
  r     record;
  v_out jsonb := '[]'::jsonb;
  v_off bigint := 0;
BEGIN
  FOR it IN SELECT e FROM jsonb_array_elements(NEW.items) e LOOP
    IF jsonb_typeof(it -> 'price_try') = 'number' THEN
      SELECT * INTO r FROM core.promo_price(NEW.listing_id, it ->> 'name', (it ->> 'price_try')::integer);
      IF r.promo_id IS NOT NULL THEN
        v_off := v_off + ((it ->> 'price_try')::integer - r.price)::bigint * coalesce((it ->> 'qty')::integer, 1);
        it := it || jsonb_build_object('list_price_try', (it ->> 'price_try')::integer, 'price_try', r.price,
                                       'promo', jsonb_build_object('id', r.promo_id, 'title', r.title));
      END IF;
    END IF;
    v_out := v_out || jsonb_build_array(it);
  END LOOP;
  NEW.items := v_out;
  IF NEW.total_try IS NOT NULL AND v_off > 0 THEN
    NEW.total_try := greatest(0, NEW.total_try - v_off);
  END IF;
  RETURN NEW;
END $$;

RESET ROLE;
COMMIT;
