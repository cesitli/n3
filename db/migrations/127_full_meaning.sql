-- =============================================================================
-- 127 — Anlam kaydın bütün metninden okunur (Anayasa 1.1, 16.1).
--
-- 124'te bir kaydın anlamı başlığından ve açıklamasının yalnız ilk 200 harfinden çıkarılıyordu; özellikleri, seçenekleri ve
-- işletme sayfasının sundukları hiç girmiyordu. Sonda yazan bilgi eşleştirmede görünmüyordu.
--   * core.listing_meaning: başlık, özellikler, seçenekler, sunulanlar ve açıklamanın tamamı. Fiyat yine girmez: fiyatı değişen
--     ürünün anlamı yeniden hesaplanmaz.
--   * core.listing_vectors_again: bir kez yeniden okunacak eski kayıtlar. Sırası gelene kadar eski anlamıyla aranır,
--     eşleştirme bu sırada durmaz.
-- Görev (python -m app.meaning.worker) yeniden başlatılmalıdır: yeni kod daha uzun metin okur.
--
-- Çalıştırma (depo klasöründen, 124'ten sonra; tekrar çalıştırılabilir, ikinci çalıştırma kayıtları yeniden sıraya almaz):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/127_full_meaning.sql
-- "lock timeout" ya da "deadlock detected" yazarsa hiçbir şey değişmemiştir; birkaç dakika sonra yeniden çalıştırın.
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '10s';
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Eski kayıtlar yalnız ilk kurulumda sıraya girer
SELECT to_regclass('core.listing_vectors_again') IS NULL AS ilk \gset
CREATE TABLE IF NOT EXISTS core.listing_vectors_again (
  node_id uuid PRIMARY KEY REFERENCES core.listing_vectors(node_id) ON DELETE CASCADE
);
ALTER TABLE core.listing_vectors_again ENABLE ROW LEVEL SECURITY;      -- ilke yok: yalnız aşağıdaki işlevlerle
ALTER TABLE core.listing_vectors_again FORCE ROW LEVEL SECURITY;
REVOKE ALL ON core.listing_vectors_again FROM PUBLIC;

-- Kaydın herkese açık metni. Kısa ve ayırt edici olanlar önce: model en çok 512 parça okur, sığmayan sondan düşer.
-- İşletme sayfasında "özellikler" sunduklarının kısaltılmışı, saatler ve konumdur; onun yerine sunduklarının adları okunur.
CREATE OR REPLACE FUNCTION core.listing_meaning(p_name text, p_attrs jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT left(coalesce(nullif(p_attrs ->> 'object', ''), nullif(p_attrs ->> 'topic', '') , p_name)
         || coalesce(' ' || nullif(p_attrs ->> 'action', ''), '') || ': ' || p_name
         || CASE WHEN jsonb_typeof(p_attrs -> 'offerings') = 'array' THEN
              coalesce('. ' || left((SELECT string_agg(o ->> 'name', ', ' ORDER BY i) FROM jsonb_array_elements(p_attrs -> 'offerings') WITH ORDINALITY x(o, i)), 800), '')
            WHEN jsonb_typeof(p_attrs -> 'fields') = 'array' THEN
              coalesce('. ' || left((SELECT string_agg((f ->> 'label') || ': ' || (f ->> 'value'), ', ' ORDER BY i)
                                       FROM jsonb_array_elements(p_attrs -> 'fields') WITH ORDINALITY x(f, i) WHERE f ->> 'value' !~ '[0-9]\s*(TL|₺)'), 800), '')
            ELSE '' END
         || CASE WHEN jsonb_typeof(p_attrs #> '{product,options}') = 'array' THEN
              coalesce('. ' || left((SELECT string_agg((o ->> 'label') || ': ' || (o ->> 'values'), ', ' ORDER BY i)
                                       FROM jsonb_array_elements(p_attrs #> '{product,options}') WITH ORDINALITY x(o, i)), 300), '') ELSE '' END
         || CASE WHEN jsonb_typeof(p_attrs -> 'text') = 'string' THEN '. ' || (p_attrs ->> 'text') ELSE '' END
         || CASE WHEN jsonb_typeof(p_attrs -> 'intro') = 'string' THEN '. ' || (p_attrs ->> 'intro') ELSE '' END, 4000)
$$;

CREATE OR REPLACE FUNCTION core.listing_vector_keep() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_side text := CASE WHEN NEW.attributes ->> 'side' = 'demand' THEN 'demand' ELSE 'supply' END;
  v_city text := coalesce(NEW.attributes #>> '{area,city}', NEW.attributes #>> '{place,city}');
  v_hash text;
  v_same boolean := false;      -- metni değişmeyen kaydın anlamına dokunulmaz (fiyat, stok, süre; sırada bekleyen eski kayıt da)
BEGIN
  IF NEW.visibility <> 'public' OR NEW.status <> 'active' OR NEW.attributes ? 'unlisted' THEN
    DELETE FROM core.listing_vectors WHERE node_id = NEW.id;
    RETURN NULL;
  END IF;
  v_hash := left(md5(core.listing_meaning(NEW.name, NEW.attributes)), 16);
  IF TG_OP = 'UPDATE' THEN
    v_same := v_hash = left(md5(core.listing_meaning(OLD.name, OLD.attributes)), 16);
    IF NOT v_same THEN          -- metni değişen kayıt için eski kararlar geçersiz
      DELETE FROM core.job_matches m USING core.listing_vectors v WHERE v.node_id = NEW.id AND v.text_hash <> v_hash AND m.listing_id = NEW.id;
    END IF;
  END IF;
  INSERT INTO core.listing_vectors AS v (node_id, side, city, text_hash) VALUES (NEW.id, v_side, v_city, v_hash)
  ON CONFLICT (node_id) DO UPDATE SET side = v_side, city = v_city, text_hash = CASE WHEN v_same THEN v.text_hash ELSE v_hash END,
         embedding = CASE WHEN v_same OR v.text_hash = v_hash THEN v.embedding END,
         embedded_at = CASE WHEN v_same OR v.text_hash = v_hash THEN v.embedded_at END
   WHERE (v.side, v.city) IS DISTINCT FROM (v_side, v_city) OR (NOT v_same AND v.text_hash <> v_hash);
  RETURN NULL;
END $$;

-- Görev: önce anlamı hiç yazılmamış kayıtlar (yenisi önce), yer kalırsa yeniden okunacak eskiler.
CREATE OR REPLACE FUNCTION core.listing_vectors_due(p_limit integer) RETURNS TABLE (id uuid, text_hash text, body text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT x.node_id, left(md5(x.body), 16), x.body
    FROM (SELECT d.node_id, d.old, d.created_at, core.listing_meaning(n.name, n.attributes) AS body
            FROM ((SELECT v.node_id, false AS old, v.created_at FROM core.listing_vectors v WHERE v.embedding IS NULL
                    ORDER BY v.created_at DESC LIMIT least(p_limit, 500))
                  UNION ALL
                  (SELECT a.node_id, true, v.created_at FROM core.listing_vectors_again a JOIN core.listing_vectors v ON v.node_id = a.node_id
                    WHERE v.embedding IS NOT NULL ORDER BY a.node_id DESC LIMIT least(p_limit, 500))) d
            JOIN core.nodes n ON n.id = d.node_id
           ORDER BY d.old, d.created_at DESC LIMIT least(p_limit, 500)) x
   ORDER BY x.old, x.created_at DESC
$$;
-- Bu arada metni değişen kayda yazılmaz; sırada kalır. Satır önce kilitlenir ki kaydın son metni görülsün.
CREATE OR REPLACE FUNCTION core.listing_vector_set(p_id uuid, p_hash text, p_model text, p_vec halfvec) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM 1 FROM core.listing_vectors WHERE node_id = p_id FOR UPDATE;
  UPDATE core.listing_vectors v SET embedding = p_vec, text_hash = p_hash, model = p_model, embedded_at = clock_timestamp()
    FROM core.nodes n WHERE v.node_id = p_id AND n.id = p_id AND left(md5(core.listing_meaning(n.name, n.attributes)), 16) = p_hash;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  DELETE FROM core.listing_vectors_again WHERE node_id = p_id;
  RETURN true;
END $$;

\if :ilk
INSERT INTO core.listing_vectors_again (node_id)
SELECT v.node_id FROM core.listing_vectors v JOIN core.nodes n ON n.id = v.node_id
 WHERE v.embedding IS NOT NULL AND v.text_hash <> left(md5(core.listing_meaning(n.name, n.attributes)), 16);
\endif

COMMIT;
