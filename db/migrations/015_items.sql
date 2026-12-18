-- =============================================================================
-- 015 — Ürün kaydı (referans kalem) ve teklif karşılaştırması. Sektöre bağlı değildir.
--
-- Üç katman:
--   1. Tür (009): telefon, otomobil, gofret, ev temizliği, karavan kiralama... Kullanımla büyür.
--   2. Ürün kaydı: kind='item', platforma ait (owner_id NULL), herkese açık. Yalnız kalıcı kimliği olan
--      şeyler için açılır. Hangi alanların kimlik olduğunu kod değil TÜR söyler: attributes.identity
--        gofret      -> ["barkod"]
--        telefon     -> ["marka", "model", "hafiza"]
--        otomobil    -> ["marka", "model", "yil"]
--        ev temizliği-> (yok)  => ürün kaydı açılmaz, teklifler türün kendisinde karşılaştırılır
--      Alan adları kart bileşeni id'leridir (010'daki seçeneklerle aynı: marka, model...). Değer anahtarı
--      uygulamadaki options.key() ile katlanır ("iPhone 13" -> "iphone13"); aynı ürün iki kez açılmaz.
--      Ürün kaydı ilan DEĞİLDİR: ilan aramasına girmez, fiyat taşımaz, yalnız "bu ne?" sorusunu cevaplar.
--   3. Teklif: kind='offer', satıcıya ait (her rol: esnaf, galerici, temizlikçi, kiralayan, bireysel).
--      Fiyat, birim, stok, il/ilçe ve geçerlilik taşır. Satıcı başına anahtar ve birim başına tek etkin
--      teklif vardır (yeniden girerse güncellenir; satılık "adet" ile kiralık "gun" ayrı teklif).
--      Anahtar: ürün kaydı varsa o, yoksa tür.
--
-- Karşılaştırma (Anayasa §17.2): aralık, örnek sayısı, tarih; birim başına ayrı (gün ≠ adet).
-- En az 3 farklı satıcı yoksa "yeterli veri yok" (enough=false). Süresi geçmiş teklif sayılmaz.
-- Fiyat yalnız satıcının kendi beyanıdır (§17.1 c); model fiyat yazamaz, dış katalog fiyat taşımaz.
--
-- Dış kataloglar (Wikidata, Open Food Facts...) yalnız ürün kaydını önceden doldurur: core.item_seed,
-- kayıtlı bir veri kaynağı düğümü (kind='data_source', §14.1) olmadan çalışmaz. Fiyat yazmaz.
--
-- Teklif ile ürün bağı kenar değil teklifin kendisindedir (attributes.item_id + ckey): kenarlar yalnız
-- sahibine okunur, karşılaştırma ise herkese açık tekliflerin toplamıdır.
--
-- Çalıştırma (süper kullanıcıyla, 009 ve 010'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/015_items.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Ürün kaydını kimin açtığı/kullandığı (yalnız sınır ve sayaç için; uygulama okuyamaz).
CREATE TABLE IF NOT EXISTS core.item_usage (
  item_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  owner_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  created  boolean NOT NULL DEFAULT false,
  at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (item_id, owner_id)
);
CREATE INDEX IF NOT EXISTS item_usage_owner_idx ON core.item_usage (owner_id, at) WHERE created;
ALTER TABLE core.item_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.item_usage FORCE ROW LEVEL SECURITY;

CREATE INDEX IF NOT EXISTS nodes_item_label_trgm_idx ON core.nodes
  USING gin ((attributes ->> 'label') extensions.gin_trgm_ops)
  WHERE kind = 'item' AND owner_id IS NULL AND status = 'active';
CREATE INDEX IF NOT EXISTS nodes_offer_ckey_idx ON core.nodes ((attributes ->> 'ckey'), city, district)
  WHERE kind = 'offer' AND status = 'active';
DROP INDEX IF EXISTS core.nodes_offer_one_per_seller_idx;
CREATE UNIQUE INDEX nodes_offer_one_per_seller_idx ON core.nodes (owner_id, (attributes ->> 'ckey'), price_unit)
  WHERE kind = 'offer' AND status = 'active';

-- Teklif yalnız çekirdeğin işlevleriyle yazılır (fiyat, anahtar ve süre denetimi atlanamasın).
-- Sahibi kendi teklifini silebilir (RLS); arşivleme core.offer_close ile.
CREATE OR REPLACE FUNCTION core.guard_offer() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NOT pg_has_role(current_user, 'n3_admin', 'MEMBER') AND (NEW.kind = 'offer' OR (TG_OP = 'UPDATE' AND OLD.kind = 'offer')) THEN
    RAISE EXCEPTION 'teklif yalniz core.offer_put ile yazilir' USING ERRCODE = '42501';
  END IF;
  -- Misafir hesabı birleşirken (008) iki tarafta aynı anahtara teklif varsa taşınan arşivlenir.
  IF TG_OP = 'UPDATE' AND NEW.kind = 'offer' AND NEW.status = 'active' AND NEW.owner_id IS DISTINCT FROM OLD.owner_id
     AND EXISTS (SELECT 1 FROM core.nodes x WHERE x.owner_id = NEW.owner_id AND x.kind = 'offer' AND x.status = 'active'
                    AND x.attributes ->> 'ckey' = NEW.attributes ->> 'ckey' AND x.price_unit = NEW.price_unit
                    AND x.id <> NEW.id) THEN
    NEW.status := 'archived';
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS nodes_guard_offer ON core.nodes;
CREATE TRIGGER nodes_guard_offer BEFORE INSERT OR UPDATE ON core.nodes
  FOR EACH ROW EXECUTE FUNCTION core.guard_offer();

-- Türün kimlik alanları (boş dizi: kimlik yok). Biçim bozuksa hata.
CREATE OR REPLACE FUNCTION core.type_identity(p_attrs jsonb) RETURNS text[]
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v text[];
BEGIN
  IF NOT p_attrs ? 'identity' THEN
    RETURN '{}';
  END IF;
  IF jsonb_typeof(p_attrs -> 'identity') IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'tur kimligi bir liste olmali' USING ERRCODE = '22023';
  END IF;
  v := ARRAY(SELECT jsonb_array_elements_text(p_attrs -> 'identity'));
  IF cardinality(v) > 5 OR cardinality(v) <> (SELECT count(DISTINCT x) FROM unnest(v) x)
     OR EXISTS (SELECT 1 FROM unnest(v) x WHERE x !~ '^[a-z][a-z0-9_]{0,39}$') THEN
    RAISE EXCEPTION 'tur kimligi gecersiz' USING ERRCODE = '22023';
  END IF;
  RETURN v;
END $$;

-- Uygulama: kimliği olmayan türe kimlik önerir (model önerir, çekirdek karar verir).
-- Yalnız ilk öneri tutar; değiştirmek yöneticinin işidir (catalog_put). Dönüş: türün geçerli kimliği.
CREATE OR REPLACE FUNCTION core.type_set_identity(p_key text, p_fields jsonb) RETURNS text[]
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_row core.nodes;
  v     text[];
BEGIN
  IF core.current_owner() IS NULL THEN
    RAISE EXCEPTION 'oturum gerekir' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_row FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_key AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tur bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF cardinality(core.type_identity(v_row.attributes)) > 0 THEN
    RETURN core.type_identity(v_row.attributes);
  END IF;
  v := core.type_identity(jsonb_build_object('identity', p_fields));
  IF cardinality(v) = 0 THEN
    RAISE EXCEPTION 'tur kimligi bos olamaz' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('identity', to_jsonb(v)) WHERE id = v_row.id;
  RETURN v;
END $$;

-- Değer etiketi: 1-60 karakter, bağlantı/HTML/görünmez karakter yok.
CREATE OR REPLACE FUNCTION core.item_label_ok(p text, p_max integer DEFAULT 60) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT p IS NOT NULL AND length(btrim(p)) BETWEEN 1 AND p_max AND NOT core.has_hidden_chars(p)
     AND p !~* '(https?://|www\.|javascript:|<\s*[a-z/!?])'
$$;

-- İç: türün kimliğine göre değerleri doğrular. p_values = {"marka": {"k": "apple", "label": "Apple"}, ...}
-- Dönüş: (ad = tur:k1|k2..., temiz değerler, görünen ad).
CREATE OR REPLACE FUNCTION core.item_key(p_type core.nodes, p_values jsonb, OUT name text, OUT vals jsonb, OUT label text)
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id text[] := core.type_identity(p_type.attributes);
  f    text;
  v    jsonb;
  ks   text[] := '{}';
  ls   text[] := '{}';
BEGIN
  IF cardinality(v_id) = 0 THEN
    RAISE EXCEPTION 'bu turde kimlik alani yok (urun kaydi acilmaz)' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_values) IS DISTINCT FROM 'object'
     OR NOT ARRAY(SELECT jsonb_object_keys(p_values)) <@ v_id THEN
    RAISE EXCEPTION 'urun degerleri gecersiz' USING ERRCODE = '22023';
  END IF;
  vals := '{}';
  FOREACH f IN ARRAY v_id LOOP
    v := p_values -> f;
    IF jsonb_typeof(v) IS DISTINCT FROM 'object' OR coalesce(v ->> 'k', '') !~ '^[a-z0-9]{1,40}$'
       OR NOT core.item_label_ok(v ->> 'label') THEN
      RAISE EXCEPTION 'urun kimliginde % eksik ya da gecersiz', f USING ERRCODE = '22023';
    END IF;
    ks := ks || (v ->> 'k');
    ls := ls || btrim(v ->> 'label');
    vals := vals || jsonb_build_object(f, jsonb_build_object('k', v ->> 'k', 'label', btrim(v ->> 'label')));
  END LOOP;
  name := p_type.name || ':' || array_to_string(ks, '|');
  label := array_to_string(ls, ' ');
END $$;

-- İç: ürün kaydını bulur ya da açar. Arşivlenmişse NULL.
CREATE OR REPLACE FUNCTION core.item_upsert(p_type core.nodes, p_values jsonb, p_label text,
                                            p_source text, p_source_ref text, OUT id uuid, OUT created boolean)
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  k     record;
  v_lbl text;
  v_st  text;
BEGIN
  k := core.item_key(p_type, p_values);
  created := false;
  SELECT n.id, n.status INTO id, v_st FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'item' AND n.name = k.name;
  IF FOUND THEN
    IF v_st <> 'active' THEN
      id := NULL;
    END IF;
    RETURN;
  END IF;
  IF p_label IS NOT NULL AND NOT core.item_label_ok(p_label, 120) THEN
    RAISE EXCEPTION 'urun adi gecersiz' USING ERRCODE = '22023';
  END IF;
  v_lbl := coalesce(btrim(p_label), k.label);
  INSERT INTO core.nodes (owner_id, kind, type_id, name, visibility, status, source, source_ref, attributes)
  VALUES (NULL, 'item', p_type.id, k.name, 'public', 'active', p_source, p_source_ref,
          jsonb_build_object('type', p_type.name, 'label', v_lbl, 'values', k.vals))
  ON CONFLICT DO NOTHING
  RETURNING nodes.id INTO id;
  IF id IS NULL THEN       -- aynı anda başkası açtı
    SELECT n.id INTO id FROM core.nodes n
     WHERE n.owner_id IS NULL AND n.kind = 'item' AND n.name = k.name AND n.status = 'active';
  ELSE
    created := true;
  END IF;
END $$;

-- Uygulama: kullanıcının seçtiği/yazdığı değerlerle ürün kaydını bulur ya da açar.
-- p_label: yalnız ilk açılışta görünen ad (barkodlu üründe "Ülker Çikolatalı Gofret 36 g"); yoksa değerlerden.
-- Kullanıcı başına günde en çok 50 yeni ürün kaydı. Dönüş: ürün id'si ya da NULL (arşivli).
CREATE OR REPLACE FUNCTION core.item_resolve(p_type text, p_values jsonb, p_label text DEFAULT NULL) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_type core.nodes;
  r      record;
  k      record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum gerekir' USING ERRCODE = '42501';
  END IF;
  IF pg_column_size(p_values) > 4096 OR core.has_hidden_chars(p_values::text) THEN
    RAISE EXCEPTION 'urun degerleri gecersiz' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_type FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tur bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  k := core.item_key(v_type, p_values);
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'item' AND name = k.name)
     AND (SELECT count(*) FROM core.item_usage WHERE owner_id = v_me AND created AND at > now() - interval '1 day') >= 50 THEN
    RAISE EXCEPTION 'gunluk yeni urun kaydi siniri' USING ERRCODE = '54000';
  END IF;
  r := core.item_upsert(v_type, p_values, p_label, 'user', NULL);
  IF r.id IS NOT NULL THEN
    INSERT INTO core.item_usage (item_id, owner_id, created) VALUES (r.id, v_me, r.created)
    ON CONFLICT DO NOTHING;
  END IF;
  RETURN r.id;
END $$;

-- Uygulama: barkodu olmayan ürün yazılınca benzerlerini önerir (seçim kullanıcının; eşleşme yoksa yenisi açılır).
CREATE OR REPLACE FUNCTION core.item_search(p_type text, p_text text, p_limit integer DEFAULT 8)
RETURNS TABLE (id uuid, label text, vals jsonb, score real)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.id, n.attributes ->> 'label', n.attributes -> 'values',
         extensions.similarity(n.attributes ->> 'label', p_text)
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'item' AND n.status = 'active'
     AND n.attributes ->> 'type' = p_type
     AND length(coalesce(p_text, '')) BETWEEN 2 AND 120
     AND (n.attributes ->> 'label') OPERATOR(extensions.%) p_text
   ORDER BY 4 DESC, 2
   LIMIT least(greatest(p_limit, 1), 20)
$$;

-- Yönetici / ETL: dış katalogdan ürün kaydı (fiyat yok). Veri kaynağı düğümü kayıtlı olmalı (§14.1).
CREATE OR REPLACE FUNCTION core.item_seed(p_type text, p_values jsonb, p_label text, p_source text, p_source_ref text)
RETURNS uuid
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_type core.nodes;
  r      record;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.nodes WHERE owner_id IS NULL AND kind = 'data_source'
                    AND name = p_source AND status = 'active') THEN
    RAISE EXCEPTION 'veri kaynagi kayitli degil: %', p_source USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_type FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tur bulunamadi: %', p_type USING ERRCODE = 'P0002';
  END IF;
  IF p_source_ref IS NOT NULL AND EXISTS (SELECT 1 FROM core.nodes WHERE source = p_source AND source_ref = p_source_ref) THEN
    RETURN (SELECT id FROM core.nodes WHERE source = p_source AND source_ref = p_source_ref);
  END IF;
  r := core.item_upsert(v_type, p_values, p_label, p_source, p_source_ref);
  RETURN r.id;
END $$;

-- Uygulama: satıcının teklifi (yeni ya da güncelleme). Satıcı başına anahtar ve birim başına tek etkin teklif.
--   Türde kimlik varsa p_item zorunlu ve o türün ürünü olmalı; kimlik yoksa p_item verilmez.
--   p_details: {"stock": 0..1e6, "note": "<=140"}; geçerlilik 1-90 gün.
CREATE OR REPLACE FUNCTION core.offer_put(p_type text, p_item uuid, p_price_try bigint, p_price_max_try bigint,
                                          p_unit text, p_city text, p_district text,
                                          p_details jsonb DEFAULT '{}', p_days integer DEFAULT 30)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_type  core.nodes;
  v_item  core.nodes;
  v_ckey  text;
  v_name  text;
  v_attrs jsonb;
  v_id    uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum gerekir' USING ERRCODE = '42501';
  END IF;
  SELECT * INTO v_type FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'tur bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF cardinality(core.type_identity(v_type.attributes)) > 0 THEN
    SELECT * INTO v_item FROM core.nodes
     WHERE id = p_item AND owner_id IS NULL AND kind = 'item' AND status = 'active' AND type_id = v_type.id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'bu turde teklif bir urun kaydina baglanmali' USING ERRCODE = '22023';
    END IF;
    v_ckey := 'i:' || v_item.id;
    v_name := v_item.attributes ->> 'label';
  ELSIF p_item IS NOT NULL THEN
    RAISE EXCEPTION 'bu turde urun kaydi yok' USING ERRCODE = '22023';
  ELSE
    v_ckey := 't:' || v_type.name;
    v_name := coalesce(v_type.attributes ->> 'label', v_type.name);
  END IF;

  IF p_price_try IS NULL OR p_price_try NOT BETWEEN 1 AND 10000000000
     OR (p_price_max_try IS NOT NULL AND p_price_max_try NOT BETWEEN p_price_try AND 10000000000) THEN
    RAISE EXCEPTION 'fiyat gecersiz' USING ERRCODE = '22023';
  END IF;
  IF coalesce(p_unit, '') !~ '^[a-z][a-z0-9_]{1,19}$' THEN
    RAISE EXCEPTION 'birim gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (p_city IS NOT NULL AND NOT core.item_label_ok(p_city, 80))
     OR (p_district IS NOT NULL AND (p_city IS NULL OR NOT core.item_label_ok(p_district, 80))) THEN
    RAISE EXCEPTION 'konum gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_days IS NULL OR p_days NOT BETWEEN 1 AND 90 THEN
    RAISE EXCEPTION 'gecerlilik 1-90 gun olmali' USING ERRCODE = '22023';
  END IF;
  p_details := coalesce(p_details, '{}');
  IF jsonb_typeof(p_details) IS DISTINCT FROM 'object'
     OR NOT ARRAY(SELECT jsonb_object_keys(p_details)) <@ ARRAY['stock', 'note']
     OR (p_details ? 'stock' AND (jsonb_typeof(p_details -> 'stock') IS DISTINCT FROM 'number'
                                  OR (p_details ->> 'stock')::numeric NOT BETWEEN 0 AND 1000000
                                  OR (p_details ->> 'stock')::numeric <> trunc((p_details ->> 'stock')::numeric)))
     OR (p_details ? 'note' AND NOT core.item_label_ok(p_details ->> 'note', 140)) THEN
    RAISE EXCEPTION 'teklif ayrintisi gecersiz' USING ERRCODE = '22023';
  END IF;

  v_attrs := jsonb_build_object('ckey', v_ckey, 'type', v_type.name, 'item_id', v_item.id) || p_details;
  SELECT id INTO v_id FROM core.nodes
   WHERE owner_id = v_me AND kind = 'offer' AND status = 'active' AND attributes ->> 'ckey' = v_ckey
     AND price_unit = p_unit FOR UPDATE;
  IF v_id IS NULL THEN
    IF (SELECT count(*) FROM core.nodes WHERE owner_id = v_me AND kind = 'offer' AND status = 'active') >= 500 THEN
      RAISE EXCEPTION 'etkin teklif siniri' USING ERRCODE = '54000';
    END IF;
    INSERT INTO core.nodes (owner_id, kind, type_id, name, visibility, status, source, attributes,
                            price_min_try, price_max_try, price_unit, city, district, valid_until)
    VALUES (v_me, 'offer', v_type.id, left(v_name, 300), 'public', 'active', 'user', jsonb_strip_nulls(v_attrs),
            p_price_try, coalesce(p_price_max_try, p_price_try), p_unit, btrim(p_city), btrim(p_district),
            now() + make_interval(days => p_days))
    RETURNING id INTO v_id;
  ELSE
    UPDATE core.nodes
       SET name = left(v_name, 300), attributes = jsonb_strip_nulls(v_attrs),
           price_min_try = p_price_try, price_max_try = coalesce(p_price_max_try, p_price_try), price_unit = p_unit,
           city = btrim(p_city), district = btrim(p_district), valid_until = now() + make_interval(days => p_days)
     WHERE id = v_id;
  END IF;
  RETURN v_id;
END $$;

-- Uygulama: satıcı kendi teklifini kaldırır.
CREATE OR REPLACE FUNCTION core.offer_close(p_offer uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.nodes SET status = 'archived'
   WHERE id = p_offer AND kind = 'offer' AND status = 'active'
     AND owner_id = core.current_owner() AND core.current_owner() IS NOT NULL;
  RETURN FOUND;
END $$;

-- Uygulama: karşılaştırma (oturum gerekmez; satıcı kimliği dönmez, yalnız teklif id'si).
--   Anahtar: p_item verilirse ürün, yoksa tür. İl/ilçe isteğe bağlı süzgeç.
--   Birim başına grup: n (satıcı sayısı), en düşük, en yüksek, ortanca, en yeni/en eski tarih,
--   enough (en az 3 satıcı), en ucuzdan 20 teklif.
CREATE OR REPLACE FUNCTION core.offer_compare(p_type text, p_item uuid DEFAULT NULL,
                                              p_city text DEFAULT NULL, p_district text DEFAULT NULL)
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH k AS (
    SELECT CASE WHEN p_item IS NULL THEN 't:' || p_type ELSE 'i:' || p_item END AS ckey
  ), o AS (
    SELECT n.* FROM core.nodes n, k
     WHERE n.kind = 'offer' AND n.status = 'active' AND n.visibility = 'public'
       AND n.attributes ->> 'ckey' = k.ckey AND n.attributes ->> 'type' = p_type
       AND n.valid_until > now()
       AND (p_city IS NULL OR n.city = p_city)
       AND (p_district IS NULL OR n.district = p_district)
  ), g AS (
    SELECT o.price_unit AS unit, count(*)::integer AS n,
           min(o.price_min_try) AS min_try, max(o.price_max_try) AS max_try,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY o.price_min_try) AS median_try,
           max(o.updated_at) AS newest, min(o.updated_at) AS oldest,
           (SELECT jsonb_agg(x ORDER BY (x ->> 'price_min_try')::bigint, x ->> 'updated_at' DESC)
              FROM (SELECT jsonb_build_object('id', p.id, 'price_min_try', p.price_min_try,
                                              'price_max_try', p.price_max_try, 'city', p.city,
                                              'district', p.district, 'stock', p.attributes -> 'stock',
                                              'note', p.attributes ->> 'note', 'updated_at', p.updated_at) AS x
                      FROM o p WHERE p.price_unit = o.price_unit
                     ORDER BY p.price_min_try, p.updated_at DESC LIMIT 20) s) AS offers
      FROM o GROUP BY o.price_unit
  )
  SELECT jsonb_build_object(
           'type', p_type,
           'item_id', p_item,
           'label', coalesce((SELECT i.attributes ->> 'label' FROM core.nodes i
                               WHERE i.id = p_item AND i.kind = 'item' AND i.owner_id IS NULL),
                             (SELECT t.attributes ->> 'label' FROM core.nodes t
                               WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = p_type)),
           'source', 'seller_declared',
           'groups', coalesce((SELECT jsonb_agg(jsonb_build_object(
                         'unit', g.unit, 'n', g.n, 'enough', g.n >= 3,
                         'min_try', g.min_try, 'max_try', g.max_try, 'median_try', g.median_try,
                         'newest', g.newest, 'oldest', g.oldest, 'offers', g.offers) ORDER BY g.n DESC, g.unit)
                                 FROM g), '[]'::jsonb))
$$;

REVOKE ALL ON core.item_usage FROM PUBLIC;
REVOKE ALL ON FUNCTION core.guard_offer() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_identity(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_set_identity(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_label_ok(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_key(core.nodes, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_upsert(core.nodes, jsonb, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_resolve(text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_search(text, text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.item_seed(text, jsonb, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.offer_put(text, uuid, bigint, bigint, text, text, text, jsonb, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.offer_close(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.offer_compare(text, uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.type_set_identity(text, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.item_resolve(text, jsonb, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.item_search(text, text, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.offer_put(text, uuid, bigint, bigint, text, text, text, jsonb, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.offer_close(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.offer_compare(text, uuid, text, text) TO n3_app, n3_worker;

COMMIT;
