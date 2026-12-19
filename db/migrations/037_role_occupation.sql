-- =============================================================================
-- 037 — Rol ↔ meslek kolu: kullanıcının rolü resmî meslek koluna bağlanır.
--
-- Rol (kind='role', kullanıcıya ait, roles.py) bugüne kadar yalnız bir addı ("Boyacı", "Kuaför").
-- 027 resmî meslek kollarını (kind='occupation', sahipsiz) sözlük olarak kurdu ve "rol ileride `occupation`
-- anahtarıyla bağlanabilir" dedi. Bu migration o bağı kurar:
--   rol düğümü attributes.occupation = '<027 anahtarı>'  (ör. esnaf_g09 Kadın kuaförlüğü)
--
-- Kural önerir, kullanıcı seçer (Anayasa 1.1, 6.1): core.occupation_suggest rol adından aday meslek kollarını
-- sıralar (model çağrısı yok, yalnız sözlük ve harf benzerliği). Bağı kullanıcı kurar (core.role_set_occupation);
-- öneri kendiliğinden yazılmaz. Meslek kolu kapı değildir: bağ olmadan da rol çalışır. Bağ, 029'daki
-- gereksinim setlerinin {"occupation": ...} / {"sector": ...} koşullarını ve ileride rehber eşleşmesini besler.
--
-- Sektör ya da meslek adı koda yazılmaz: aday listesi yalnız core.nodes içindeki etkin sözlükten gelir;
-- başka bir resmî sınıflama (aynı kind'larla, kendi scheme'iyle) eklendiğinde öneri onu da kapsar.
--
-- Çalıştırma (depo klasöründen, 027'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/037_role_occupation.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Türkçe katlama: büyük/küçük ve şapkalı harfler düz ASCII'ye (Kuaför -> kuafor, İnşaat -> insaat).
CREATE OR REPLACE FUNCTION core.tr_fold(p_text text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
  SELECT lower(translate(coalesce(p_text, ''), 'ÇĞİIÖŞÜÂÎÛçğıöşüâîû', 'cgiiosuaiucgiosuaiu'))
$$;

-- Meslek eklerini atan kaba kök: boyacı/boyacılık -> boya, tesisatçılığı -> tesisat, tamircisi -> tamir.
-- Kısa sözcüklere (5 harf ve altı) dokunmaz; kök 3 harften kısa kalırsa sözcük olduğu gibi kalır.
CREATE OR REPLACE FUNCTION core.tr_stems(p_text text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = core, pg_catalog AS $$
  SELECT coalesce(array_agg(s), '{}') FROM (
    SELECT CASE WHEN length(w) > 5
                 AND length(regexp_replace(w, '(ciligi|culugu|cilik|culuk|cisi|cusu|ligi|lugu|lik|luk|ci|cu)$', '')) >= 3
                THEN regexp_replace(w, '(ciligi|culugu|cilik|culuk|cisi|cusu|ligi|lugu|lik|luk|ci|cu)$', '')
                ELSE w END AS s
      FROM regexp_split_to_table(core.tr_fold(p_text), '[^a-z0-9]+') w
     WHERE length(w) >= 2
     LIMIT 8) q
$$;

-- Rol adından aday meslek kolları. Her sözcük için puan: meslek kolu adında (kök olarak) ne kadar geçiyor (0..1);
-- adda yoksa NACE tanımlarının en az altıda birinde sözcük başı olarak geçiyorsa 0.55 + kapsama payı (en çok 0.85).
-- Meslek kolunun puanı sözcük puanlarının ortalamasıdır; 0.5 ve altı gösterilmez (iki sözcükten biri tutmuyorsa yetmez). Uygulama RLS ile okur (sözlük herkese açık). Dönüş en çok p_limit (1..10) satır.
CREATE OR REPLACE FUNCTION core.occupation_suggest(p_text text, p_limit integer DEFAULT 5)
RETURNS TABLE (key text, label text, code text, sector_key text, sector_label text, score numeric)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  WITH q AS (SELECT w FROM unnest(core.tr_stems(left(p_text, 80))) w),
  n AS (SELECT count(*) AS c FROM q),
  o AS (SELECT o.name, o.attributes ->> 'label' AS label, o.attributes ->> 'code' AS code,
               o.attributes #>> '{parents,0}' AS parent,
               array_to_string(core.tr_stems(o.attributes ->> 'label'), ' ') AS stems,
               (SELECT array_agg(core.tr_fold(x.value #>> '{}')) FROM jsonb_each(o.attributes -> 'nace') x) AS naces
          FROM core.nodes o
         WHERE o.owner_id IS NULL AND o.kind = 'occupation' AND o.status = 'active'),
  w AS (SELECT o.name, q.w,
               extensions.word_similarity(q.w, o.stems)::numeric AS by_label,
               CASE WHEN length(q.w) < 4 THEN 0
                    ELSE (SELECT count(*) FROM unnest(o.naces) d WHERE d ~ ('\m' || q.w))::numeric
                         / greatest(cardinality(o.naces), 1) END AS by_nace
          FROM o, q),
  s AS (SELECT w.name, sum(greatest(w.by_label,
                                    CASE WHEN w.by_nace >= 1.0 / 6 THEN 0.55 + 0.3 * w.by_nace ELSE 0 END)) / n.c AS score
          FROM w, n GROUP BY w.name, n.c)
  SELECT o.name, o.label, o.code, sec.name, sec.attributes ->> 'label', round(s.score, 2)
    FROM s JOIN o ON o.name = s.name
    LEFT JOIN core.nodes sec ON sec.owner_id IS NULL AND sec.kind = 'sector' AND sec.status = 'active'
                            AND sec.name = o.parent
   WHERE s.score > 0.5
   ORDER BY 6 DESC, o.label
   LIMIT least(greatest(coalesce(p_limit, 5), 1), 10)
$$;

-- Rolün meslek kolunu kullanıcı seçer ya da kaldırır (p_occupation NULL). Yalnız kendi, iptal edilmemiş rolü;
-- meslek kolu sözlükte etkin olmalı. Hassas rol (ör. siyasi görev) ve Kişisel bağlanmaz. Olay yazılır.
-- Dönüş: {key, occupation: {key, label, code, sector_key, sector_label} | null}.
CREATE OR REPLACE FUNCTION core.role_set_occupation(p_role text, p_occupation text) RETURNS jsonb
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me   uuid := core.current_owner();
  v_occ  core.nodes;
  v_sec  core.nodes;
  v_info jsonb;
  v_n    integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '42501';
  END IF;
  IF coalesce(p_role, '') !~ '^[a-z][a-z0-9_]{1,39}$' OR p_role = 'personal' THEN
    RAISE EXCEPTION 'gecersiz rol' USING ERRCODE = '22023';
  END IF;
  IF p_occupation IS NOT NULL THEN
    SELECT * INTO v_occ FROM core.nodes
     WHERE owner_id IS NULL AND kind = 'occupation' AND name = p_occupation AND status = 'active';
    IF NOT FOUND THEN
      RAISE EXCEPTION 'meslek kolu bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    SELECT * INTO v_sec FROM core.nodes
     WHERE owner_id IS NULL AND kind = 'sector' AND name = v_occ.attributes #>> '{parents,0}';
    v_info := jsonb_build_object('key', v_occ.name, 'label', v_occ.attributes ->> 'label',
                                 'code', v_occ.attributes ->> 'code', 'sector_key', v_sec.name,
                                 'sector_label', v_sec.attributes ->> 'label');
  END IF;

  UPDATE core.nodes r
     SET attributes = CASE WHEN p_occupation IS NULL THEN r.attributes - 'occupation'
                           ELSE r.attributes || jsonb_build_object('occupation', p_occupation) END
   WHERE r.owner_id = v_me AND r.kind = 'role' AND r.name = p_role
     AND NOT coalesce((r.attributes ->> 'sensitive')::boolean, false)
     AND EXISTS (SELECT 1 FROM core.edges e
                  WHERE e.owner_id = v_me AND e.source_id = v_me AND e.target_id = r.id
                    AND e.role = 'holds_role' AND e.status IN ('active', 'proposed'));
  GET DIAGNOSTICS v_n = ROW_COUNT;
  IF v_n = 0 THEN
    RAISE EXCEPTION 'rol bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  VALUES (v_me, 'user', 'app', 'inbound', 'role_occupation_set',
          jsonb_build_object('role', p_role, 'occupation', p_occupation));
  RETURN jsonb_build_object('key', p_role, 'occupation', v_info);
END $$;

REVOKE ALL ON FUNCTION core.tr_fold(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.tr_stems(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.occupation_suggest(text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.role_set_occupation(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.tr_fold(text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.tr_stems(text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.occupation_suggest(text, integer) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.role_set_occupation(text, text) TO n3_app;

COMMIT;
