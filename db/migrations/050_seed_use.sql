-- =============================================================================
-- 050 — Veri tohumlarının kullanımı: rolde resmî belge (MYK), yeni türün ürün sınıfı (GS1 GPC, TÜİK CPA),
--       kurum doğrulamasında DETSİS kaydı.
--
-- 049 iki yeni sözlük türü yükler; bu migration onları uygulamaya bağlar. Hiçbir belge, sektör ya da ürün
-- sınıfı koda yazılmaz: aday listeleri yalnız core.nodes içindeki etkin sözlükten gelir (Anayasa 1.2).
--
-- 1) Rolde belge (kind='qualification'): kullanıcı rolüne ("Aşçı", "Kaynakçı") sahip olduğu resmî belgeleri
--    listeden seçer. Bu bir BEYANDIR, doğrulama değildir; arayüz "beyan" diye gösterir. Kural önerir,
--    kullanıcı seçer (037 gibi): core.qualification_suggest rol adından (ve meslek kolundan) adayları sıralar,
--    model çağrısı yok. Belge zorunluluğu (ör. 5544 s. Kanun ek-1) kaynağın kendi işaretidir; seçimde gösterilir.
--      rol düğümü attributes.qualifications = ['myk_09uy0001_3', ...]  (en çok 10)
--
-- 2) Ürün sınıfı (kind='product_class'): model katalogda olmayan bir ürün türü kurarken (typebuild) ona ürün
--    ağacında bir adres verir. Model yalnız kurala göre çıkan adaylardan (core.product_class_suggest) seçebilir;
--    çekirdek seçimin aday listesinde olduğunu ve sınıfın etkin olduğunu denetler (model önerir, çekirdek karar
--    verir). Sınıf kapı değildir: türsüz ya da sınıfsız akış eskisi gibi çalışır.
--      tür düğümü attributes.product_class = 'gpc_10001674'
--
-- 3) Kamu birimi (kind='public_body', DETSİS): kurum DETSİS rozeti isteyince güven yöneticisi numaranın resmî
--    kayıttaki adını ve yolunu görür (core.public_body_lookup). Karar yine yöneticinindir.
--
-- 4) Resmî sınıflamalar (kind='classification', TÜİK: NACE, ISCO, ISCED, ICD, GTİP, COICOP, İBBS, kamu sektörü
--    ...): bir kodun adı ve yolu (core.classification_lookup) ve bir sınıflamada adla arama
--    (core.classification_search). Yalnız okur; hangi kaydın hangi koda bağlanacağına kural ya da kullanıcı karar
--    verir.
--
-- Çalıştırma (depo kökünden, 049'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/050_seed_use.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS nodes_qualification_idx ON core.nodes ((attributes ->> 'sector'))
  WHERE owner_id IS NULL AND kind = 'qualification';
CREATE INDEX IF NOT EXISTS nodes_product_class_parent_idx ON core.nodes ((attributes ->> 'parent'))
  WHERE owner_id IS NULL AND kind = 'product_class';

-- Metindeki her sözcük kökünün aday adında ne kadar geçtiği (0..1), sözcüklerin ortalaması. 037'deki meslek
-- kolu önerisinin ad kısmıyla aynı ölçü; 0.5 ve altı gösterilmez. Eşitlikte bütün adı metne en çok benzeyen önce.
-- ---------------------------------------------------------------------------
-- 1) Rol belgesi
CREATE OR REPLACE FUNCTION core.qualification_suggest(p_text text, p_limit integer DEFAULT 8)
RETURNS TABLE (key text, label text, code text, level integer, sector text, mandatory text, score numeric)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH q AS (SELECT DISTINCT w FROM unnest(core.tr_stems(left(p_text, 120))) w),
  n AS (SELECT count(*) AS c FROM q),
  o AS (SELECT o.name, o.attributes ->> 'label' AS label,
               array_to_string(core.tr_stems(o.attributes ->> 'label'), ' ') AS stems
          FROM core.nodes o
         WHERE o.owner_id IS NULL AND o.kind = 'qualification' AND o.status = 'active'),
  s AS (SELECT o.name, sum(extensions.word_similarity(q.w, o.stems))::numeric / max(n.c) AS score
          FROM o, q, n GROUP BY o.name)
  SELECT d.name, d.attributes ->> 'label', d.attributes ->> 'code', (d.attributes ->> 'level')::integer,
         d.attributes ->> 'sector', d.attributes ->> 'mandatory', round(s.score, 2)
    FROM s JOIN core.nodes d ON d.owner_id IS NULL AND d.kind = 'qualification' AND d.name = s.name
   WHERE s.score > 0.5
   ORDER BY 7 DESC, extensions.similarity(core.tr_fold(left(p_text, 120)), core.tr_fold(d.attributes ->> 'label')) DESC,
            d.attributes ->> 'label', (d.attributes ->> 'level')::integer DESC
   LIMIT least(greatest(coalesce(p_limit, 8), 1), 20)
$$;

-- Rolün belgelerini kullanıcı seçer (boş dizi: hepsini kaldırır). Yalnız kendi, iptal edilmemiş rolü; Kişisel
-- ve hassas rol bağlanmaz (037 gibi). Her anahtar sözlükte etkin bir belge olmalı; en çok 10. Olay yazılır.
-- Dönüş: {key, qualifications: [{key, label, code, level, sector, mandatory}]}.
CREATE OR REPLACE FUNCTION core.role_set_qualifications(p_role text, p_keys text[]) RETURNS jsonb
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_keys text[];
  v_info jsonb;
  v_n    integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF coalesce(p_role, '') !~ '^[a-z][a-z0-9_]{1,39}$' OR p_role = 'personal' THEN
    RAISE EXCEPTION 'gecersiz rol' USING ERRCODE = '22023';
  END IF;
  SELECT coalesce(array_agg(DISTINCT k ORDER BY k), '{}') INTO v_keys FROM unnest(coalesce(p_keys, '{}')) k;
  IF cardinality(v_keys) > 10 OR EXISTS (SELECT 1 FROM unnest(v_keys) k WHERE k !~ '^[a-z][a-z0-9_]{1,39}$') THEN
    RAISE EXCEPTION 'en cok 10 belge secilebilir' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM unnest(v_keys) k
              WHERE NOT EXISTS (SELECT 1 FROM core.nodes q WHERE q.owner_id IS NULL AND q.kind = 'qualification'
                                   AND q.status = 'active' AND q.name = k)) THEN
    RAISE EXCEPTION 'belge bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  UPDATE core.nodes r
     SET attributes = CASE WHEN cardinality(v_keys) = 0 THEN r.attributes - 'qualifications'
                           ELSE r.attributes || jsonb_build_object('qualifications', to_jsonb(v_keys)) END
   WHERE r.owner_id = v_me AND r.kind = 'role' AND r.name = p_role
     AND NOT coalesce((r.attributes ->> 'sensitive')::boolean, false)
     AND EXISTS (SELECT 1 FROM core.edges e
                  WHERE e.owner_id = v_me AND e.source_id = v_me AND e.target_id = r.id
                    AND e.role = 'holds_role' AND e.status IN ('active', 'proposed'));
  GET DIAGNOSTICS v_n = ROW_COUNT;
  IF v_n = 0 THEN
    RAISE EXCEPTION 'rol bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  SELECT coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
           'key', q.name, 'label', q.attributes ->> 'label', 'code', q.attributes ->> 'code',
           'level', q.attributes -> 'level', 'sector', q.attributes ->> 'sector',
           'mandatory', q.attributes ->> 'mandatory')) ORDER BY q.attributes ->> 'label'), '[]')
    INTO v_info
    FROM core.nodes q WHERE q.owner_id IS NULL AND q.kind = 'qualification' AND q.name = ANY (v_keys);

  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'inbound', 'role_qualifications_set',
          jsonb_build_object('role', p_role, 'qualifications', to_jsonb(v_keys)));
  RETURN jsonb_build_object('key', p_role, 'qualifications', v_info);
END $$;

-- ---------------------------------------------------------------------------
-- 2) Ürün sınıfı
-- Sınıfın üstten alta yolu ("Taşıtlar › Oto aksesuar ve bakım › Oto frenleri › Fren balataları"), en çok 6 düzey.
CREATE OR REPLACE FUNCTION core.product_class_path(p_key text) RETURNS text
LANGUAGE sql STABLE SET search_path = core, pg_catalog AS $$
  WITH RECURSIVE up AS (
    SELECT n.name, n.attributes ->> 'parent' AS parent, n.attributes ->> 'label' AS label, 1 AS d
      FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'product_class' AND n.name = p_key
    UNION ALL
    SELECT n.name, n.attributes ->> 'parent', n.attributes ->> 'label', up.d + 1
      FROM up JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'product_class' AND n.name = up.parent
     WHERE up.d < 6
  )
  -- GPC'de segment ile ailesi çoğu kez aynı adı taşır: art arda aynı ad bir kez yazılır.
  SELECT string_agg(label, ' › ' ORDER BY d DESC)
    FROM (SELECT label, d, lead(label) OVER (ORDER BY d) AS below FROM up) x
   WHERE below IS DISTINCT FROM label
$$;

-- Metinden aday ürün sınıfları: yalnız etkin ve en alt iki düzeyden (sınıf, tuğla). Ölçü 1'deki gibi; ad
-- tutmazsa üst sınıfın adı yarı ağırlıkla sayılır ("matkap" -> Elektrikli el aletleri altındaki matkaplar).
CREATE OR REPLACE FUNCTION core.product_class_suggest(p_text text, p_limit integer DEFAULT 8)
RETURNS TABLE (key text, code text, label text, level integer, path text, score numeric)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH q AS (SELECT DISTINCT w FROM unnest(core.tr_stems(left(p_text, 120))) w WHERE length(w) >= 3),
  n AS (SELECT count(*) AS c FROM q),
  -- Her sınıflamanın (GPC, CPA ...) kendi derinliği: en alt iki düzeyi.
  depth AS (SELECT attributes ->> 'scheme' AS scheme, max((attributes ->> 'level')::integer) AS m FROM core.nodes
             WHERE owner_id IS NULL AND kind = 'product_class' AND status = 'active' GROUP BY 1),
  o AS (SELECT c.name,
               array_to_string(core.tr_stems(c.attributes ->> 'label'), ' ') AS stems,
               array_to_string(core.tr_stems(p.attributes ->> 'label'), ' ') AS up_stems
          FROM core.nodes c
          LEFT JOIN core.nodes p ON p.owner_id IS NULL AND p.kind = 'product_class' AND p.name = c.attributes ->> 'parent'
          JOIN depth ON depth.scheme = c.attributes ->> 'scheme'
         WHERE c.owner_id IS NULL AND c.kind = 'product_class' AND c.status = 'active'
           AND (c.attributes ->> 'level')::integer >= depth.m - 1),
  s AS (SELECT o.name,
               sum(greatest(extensions.word_similarity(q.w, o.stems),
                            0.5 * extensions.word_similarity(q.w, coalesce(o.up_stems, ''))))::numeric / max(n.c) AS score
          FROM o, q, n GROUP BY o.name)
  SELECT d.name, d.attributes ->> 'code', d.attributes ->> 'label', (d.attributes ->> 'level')::integer,
         core.product_class_path(d.name), round(s.score, 2)
    FROM s JOIN core.nodes d ON d.owner_id IS NULL AND d.kind = 'product_class' AND d.name = s.name
   WHERE s.score > 0.5
   ORDER BY 6 DESC, extensions.similarity(core.tr_fold(left(p_text, 120)), core.tr_fold(d.attributes ->> 'label')) DESC,
            (d.attributes ->> 'level')::integer DESC, d.attributes ->> 'label'
   LIMIT least(greatest(coalesce(p_limit, 8), 1), 20)
$$;

-- Modelin yeni kurduğu türe ürün sınıfı: yalnız türü bu kullanıcı kurduysa (type_usage.created), tür henüz
-- sınıfsızsa ve sınıf etkinse. Seçimin aday listesinden geldiğini uygulama denetler; burada sözlük denetlenir.
CREATE OR REPLACE FUNCTION core.type_set_product_class(p_type text, p_class text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  v_n  integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.nodes c WHERE c.owner_id IS NULL AND c.kind = 'product_class'
                    AND c.status = 'active' AND c.name = p_class) THEN
    RAISE EXCEPTION 'urun sinifi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  UPDATE core.nodes t SET attributes = t.attributes || jsonb_build_object('product_class', p_class)
   WHERE t.owner_id IS NULL AND t.kind = 'type' AND t.name = p_type AND t.status = 'active'
     AND t.source = 'model' AND NOT t.attributes ? 'product_class'
     AND EXISTS (SELECT 1 FROM core.type_usage u WHERE u.type_id = t.id AND u.owner_id = v_me AND u.created);
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n > 0;
END $$;

-- ---------------------------------------------------------------------------
-- 3) Kamu birimi (DETSİS): kurum doğrulamasında güven yöneticisine numaranın resmî kayıttaki adı ve yolu
-- gösterilir. Yalnız bilgi verir; onay yine yöneticinindir. Kayıt yoksa (liste yüklenmemiş ya da numara
-- listede değil) NULL.
CREATE OR REPLACE FUNCTION core.public_body_lookup(p_code text) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = core, pg_catalog AS $$
  WITH RECURSIVE b AS (
    SELECT n.name, n.attributes AS a FROM core.nodes n
     WHERE n.owner_id IS NULL AND n.kind = 'public_body' AND n.status = 'active'
       AND n.attributes ->> 'code' = regexp_replace(coalesce(p_code, ''), '[^0-9]', '', 'g')
     LIMIT 1
  ), up AS (
    SELECT b.a ->> 'parent' AS parent, b.a ->> 'label' AS label, 0 AS d FROM b
    UNION ALL
    SELECT p.attributes ->> 'parent', p.attributes ->> 'label', up.d + 1
      FROM up JOIN core.nodes p ON p.owner_id IS NULL AND p.kind = 'public_body' AND p.name = up.parent
     WHERE up.d < 8
  )
  SELECT jsonb_strip_nulls(jsonb_build_object(
           'key', b.name, 'code', b.a ->> 'code', 'label', b.a ->> 'label', 'status', b.a ->> 'status',
           'hierarchy', b.a ->> 'hierarchy',
           'path', (SELECT string_agg(label, ' › ' ORDER BY d DESC) FROM up)))
    FROM b
$$;
CREATE INDEX IF NOT EXISTS nodes_public_body_code_idx ON core.nodes ((attributes ->> 'code'))
  WHERE owner_id IS NULL AND kind = 'public_body';

-- ---------------------------------------------------------------------------
-- 4) Resmî sınıflamalar: kod -> ad ve yol (en üstten). Sınıflamada yoksa NULL.
CREATE OR REPLACE FUNCTION core.classification_lookup(p_scheme text, p_code text) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = core, pg_catalog AS $$
  WITH RECURSIVE b AS (
    SELECT n.name, n.attributes AS a FROM core.nodes n
     WHERE n.owner_id IS NULL AND n.kind = 'classification' AND n.status = 'active'
       AND n.name = core.seed_code_key(jsonb_build_object('scheme', lower(btrim(coalesce(p_scheme, ''))),
                                                          'code', btrim(coalesce(p_code, ''))))
  ), up AS (
    SELECT b.a ->> 'parent' AS parent, b.a ->> 'label' AS label, 0 AS d FROM b
    UNION ALL
    SELECT p.attributes ->> 'parent', p.attributes ->> 'label', up.d + 1
      FROM up JOIN core.nodes p ON p.owner_id IS NULL AND p.kind = 'classification' AND p.name = up.parent
     WHERE up.d < 8
  )
  SELECT jsonb_strip_nulls(jsonb_build_object(
           'key', b.name, 'scheme', b.a ->> 'scheme', 'code', b.a ->> 'code', 'label', b.a ->> 'label',
           'label_en', b.a ->> 'label_en', 'level', (b.a ->> 'level')::integer,
           'path', (SELECT string_agg(label, ' › ' ORDER BY d DESC) FROM up)))
    FROM b
$$;

-- Bir sınıflamada adla arama: aranan metnin adda ne kadar geçtiği (pg_trgm word_similarity, Türkçe katlamayla);
-- 0.3 ve altı gösterilmez. Eşitlikte daha alt (ayrıntılı) düzey önce. En çok 50.
CREATE OR REPLACE FUNCTION core.classification_search(p_scheme text, p_text text, p_limit integer DEFAULT 10)
RETURNS TABLE (key text, code text, label text, level integer, score numeric)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH q AS (SELECT core.tr_fold(left(btrim(coalesce(p_text, '')), 120)) AS t)
  SELECT n.name, n.attributes ->> 'code', n.attributes ->> 'label', (n.attributes ->> 'level')::integer,
         round(extensions.word_similarity(q.t, core.tr_fold(n.attributes ->> 'label'))::numeric, 2)
    FROM core.nodes n, q
   WHERE n.owner_id IS NULL AND n.kind = 'classification' AND n.status = 'active'
     AND n.attributes ->> 'scheme' = lower(btrim(coalesce(p_scheme, ''))) AND length(q.t) >= 2
     AND extensions.word_similarity(q.t, core.tr_fold(n.attributes ->> 'label')) > 0.3
   ORDER BY 5 DESC, 4 DESC, 3
   LIMIT least(greatest(coalesce(p_limit, 10), 1), 50)
$$;
CREATE INDEX IF NOT EXISTS nodes_classification_scheme_idx ON core.nodes ((attributes ->> 'scheme'))
  WHERE owner_id IS NULL AND kind = 'classification';

REVOKE ALL ON FUNCTION core.classification_lookup(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.classification_search(text, text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.classification_lookup(text, text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.classification_search(text, text, integer) TO n3_app, n3_worker;
REVOKE ALL ON FUNCTION core.qualification_suggest(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.role_set_qualifications(text, text[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.product_class_path(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.product_class_suggest(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.type_set_product_class(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.qualification_suggest(text, integer) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.role_set_qualifications(text, text[]) TO n3_app;
GRANT EXECUTE ON FUNCTION core.product_class_path(text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.product_class_suggest(text, integer) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.type_set_product_class(text, text) TO n3_app;
REVOKE ALL ON FUNCTION core.public_body_lookup(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.public_body_lookup(text) TO n3_app;

COMMIT;
