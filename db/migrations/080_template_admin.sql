-- =============================================================================
-- 080 — Şablon yönetimi: katalog yöneticisi tür × işlem sorularını görür, onaylar, düzenler, ekler ve kapatır
-- (079'un devamı; Anayasa 1.2, 16.2).
--
--   * verified_at : soruya bir yönetici baktı ve onayladı. Boşsa ve source = 'model' ise ekranda
--                   "model önerdi, doğrulanmadı" yazar.
--   * Onay        : soru hemen herkese açılır (tutar ve hukuk soruları yalnız böyle açılır). Kullanımdan öğrenme sürer:
--                   onaylı soruyu kimse yanıtlamıyorsa yine düşer.
--   * Düzenleme   : soru yöneticinin olur (source = 'admin'), öne geçer ve kullanımla değişmez.
--   * Kapatma     : soru silinmez, archived olur. Aynı soru yeniden açılmaz, modelin kartından da çıkar; alt türde
--                   kapatılan soru üst türde açık kalabilir.
--   * İşlemin kendi sorusu (tanımı işlem sözlüğünde) buradan değişmez ve kapanmaz; katalog alanı yalnız kapatılır / açılır.
-- Tohumlar bu tablolara yazmaz: migration ve tohumlar yeniden çalışınca yöneticinin kararı aynen kalır.
--
-- Gizlilik: yönetici soruyu ve sayıları görür; kimin yanıtladığı ve cevabın kendisi dönmez. Her karar denetim izine yazılır.
--
-- Çalıştırma (depo klasöründen, 079'dan sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/080_template_admin.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.template_fields ADD COLUMN IF NOT EXISTS verified_at timestamptz;

-- 079'daki okuma + kapatılan sorular: uygulama onları modelin ve kataloğun kartından çıkarır (status = 'archived').
CREATE OR REPLACE FUNCTION core.template_get(p_types text[], p_action text)
RETURNS TABLE (field text, label text, comp jsonb, status text, source text, rare boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH t AS (
    SELECT n.id, x.pos FROM unnest(p_types) WITH ORDINALITY x(name, pos)
      JOIN core.nodes n ON n.owner_id IS NULL AND n.kind = 'type' AND n.name = x.name AND n.status = 'active'
     WHERE x.pos <= 8
  ), f AS (
    SELECT f.*, coalesce(t.pos, 1) AS pos
      FROM core.template_fields f
      JOIN core.nodes a ON a.id = f.action_id AND a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_action
      LEFT JOIN t ON t.id = f.type_id
     WHERE CASE WHEN f.type_id IS NULL THEN coalesce(cardinality(p_types), 0) = 0 ELSE t.id IS NOT NULL END
  ), s AS (
    SELECT f.id, count(u.*) AS shown, count(u.*) FILTER (WHERE u.answered) AS answered,
           count(u.*) FILTER (WHERE u.finished) AS finished, coalesce(bool_or(u.owner_id = core.current_owner()), false) AS mine
      FROM f LEFT JOIN core.template_use u ON u.field_id = f.id GROUP BY f.id
  ), v AS (
    SELECT DISTINCT ON (f.label_k) f.*, s.shown, s.answered, s.finished
      FROM f JOIN s ON s.id = f.id
     WHERE f.status IN ('active', 'archived') OR s.mine
     ORDER BY f.label_k, f.pos
  )
  SELECT v.field, v.label, v.comp, v.status, v.source,
         v.status <> 'archived' AND v.source <> 'admin' AND v.shown >= 5 AND v.answered * 5 < v.shown
    FROM v
   ORDER BY v.status = 'archived', v.source = 'admin' DESC, (v.answered + v.finished + 1.0) / (v.shown + 2.0) DESC,
            v.answered DESC, v.field
   LIMIT 100
$$;

-- Aramada Türkçe harf ve büyük/küçük harf farkı aranmaz (uygulama aranan metni aynı biçimde katlar).
CREATE OR REPLACE FUNCTION core.template_fold(p text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT lower(translate(coalesce(p, ''), 'İIÇĞÖŞÜçğıöşüâîû', 'iicgosucgiosuaiu'))
$$;

-- İşlemin kendi sorusu mu (tanımı işlem sözlüğünde).
CREATE OR REPLACE FUNCTION core.template_fixed(p_attrs jsonb, p_field text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(p_attrs -> 'steps') = 'array'
                                                         THEN p_attrs -> 'steps' ELSE '[]' END) s
                  WHERE s ->> 'id' = p_field AND rtrim(s ->> 'label') LIKE '%?')
$$;

-- Kararı yalnız yönetici verebilecek (kullanımla açılmayan) öneri mi.
CREATE OR REPLACE FUNCTION core.template_waits(p_f core.template_fields, p_a core.nodes) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT p_f.status = 'proposed' AND (p_f.hold IS NOT NULL OR p_a.attributes ->> 'risk' IS DISTINCT FROM 'normal')
$$;

CREATE OR REPLACE FUNCTION core.admin_templates_waiting() RETURNS integer
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN (SELECT count(*) FROM core.template_fields f JOIN core.nodes a ON a.id = f.action_id WHERE core.template_waits(f, a));
END $$;

-- Şablon listesi: tür × işlem başına sayılar. p_show: waiting | proposed | active | archived | all
CREATE OR REPLACE FUNCTION core.admin_templates(p_show text, p_q text, p_offset integer, p_limit integer DEFAULT 21)
RETURNS TABLE (type_key text, type_label text, action_key text, action_label text, risk text,
               waiting bigint, proposed bigint, active bigint, archived bigint, people bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_q text := nullif(btrim(core.template_fold(p_q)), '');
BEGIN
  PERFORM core.admin_need('catalog');
  IF p_show IS NULL OR p_show NOT IN ('waiting', 'proposed', 'active', 'archived', 'all') THEN
    RAISE EXCEPTION 'sablon: suzgec gecersiz' USING ERRCODE = '22023';
  END IF;
  RETURN QUERY
  WITH g AS (
    SELECT f.type_id, f.action_id,
           count(*) FILTER (WHERE core.template_waits(f, a)) AS waiting,
           count(*) FILTER (WHERE f.status = 'proposed') AS proposed,
           count(*) FILTER (WHERE f.status = 'active') AS active,
           count(*) FILTER (WHERE f.status = 'archived') AS archived,
           coalesce(bool_or(strpos(f.label_k, v_q) > 0), false) AS hit
      FROM core.template_fields f JOIN core.nodes a ON a.id = f.action_id
     GROUP BY f.type_id, f.action_id
  )
  SELECT t.name, t.attributes ->> 'label', a.name, a.attributes ->> 'label', a.attributes ->> 'risk',
         g.waiting, g.proposed, g.active, g.archived,
         (SELECT count(DISTINCT u.owner_id) FROM core.template_use u JOIN core.template_fields f ON f.id = u.field_id
           WHERE f.action_id = g.action_id AND f.type_id IS NOT DISTINCT FROM g.type_id) AS n
    FROM g JOIN core.nodes a ON a.id = g.action_id LEFT JOIN core.nodes t ON t.id = g.type_id
   WHERE CASE p_show WHEN 'waiting' THEN g.waiting > 0 WHEN 'proposed' THEN g.proposed > 0
                     WHEN 'active' THEN g.active > 0 WHEN 'archived' THEN g.archived > 0 ELSE true END
     AND (v_q IS NULL OR g.hit OR strpos(core.template_fold(t.attributes ->> 'label'), v_q) > 0
          OR strpos(core.template_fold(a.attributes ->> 'label'), v_q) > 0)
   ORDER BY g.waiting > 0 DESC, n DESC, t.name NULLS LAST, a.name
   OFFSET greatest(0, least(coalesce(p_offset, 0), 10000)) LIMIT greatest(1, least(coalesce(p_limit, 21), 51));
END $$;

-- Bir şablonun soruları: karar bekleyen önce. Sayılar kişi sayısıdır.
CREATE OR REPLACE FUNCTION core.admin_template_questions(p_type text, p_action text)
RETURNS TABLE (id uuid, field text, label text, comp jsonb, status text, source text, hold text, verified boolean,
               fixed boolean, waits boolean, shown bigint, answered bigint, finished bigint, updated_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT f.id, f.field, f.label, f.comp, f.status, f.source, f.hold, f.verified_at IS NOT NULL,
         core.template_fixed(a.attributes, f.field), core.template_waits(f, a), u.shown, u.answered, u.finished, f.updated_at
    FROM core.template_fields f
    JOIN core.nodes a ON a.id = f.action_id AND a.owner_id IS NULL AND a.kind = 'action' AND a.name = p_action
    LEFT JOIN core.nodes t ON t.id = f.type_id
    CROSS JOIN LATERAL (SELECT count(*) AS shown, count(*) FILTER (WHERE x.answered) AS answered,
                               count(*) FILTER (WHERE x.finished) AS finished
                          FROM core.template_use x WHERE x.field_id = f.id) u
   WHERE t.name IS NOT DISTINCT FROM p_type
   ORDER BY core.template_waits(f, a) DESC, array_position(ARRAY['proposed', 'active', 'archived'], f.status),
            f.source = 'admin' DESC, u.answered DESC, f.field;
END $$;

-- Yeni şablon için tür arama (kullanımla büyüyen türler dahil).
CREATE OR REPLACE FUNCTION core.admin_template_types(p_q text) RETURNS TABLE (key text, label text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_q text := nullif(btrim(core.template_fold(p_q)), '');
BEGIN
  PERFORM core.admin_need('catalog');
  RETURN QUERY
  SELECT n.name, coalesce(n.attributes ->> 'label', n.name) FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'type' AND n.status = 'active' AND v_q IS NOT NULL
     AND strpos(core.template_fold(coalesce(n.attributes ->> 'label', n.name)), v_q) > 0
   ORDER BY strpos(core.template_fold(coalesce(n.attributes ->> 'label', n.name)), v_q), length(n.attributes ->> 'label'), n.name
   LIMIT 12;
END $$;

-- Denetim izinde okunur ad: "Rengi ne? (Bisiklet · Satın al)"
CREATE OR REPLACE FUNCTION core.template_title(p_f core.template_fields) RETURNS text
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT p_f.label || ' (' || concat_ws(' · ', (SELECT coalesce(t.attributes ->> 'label', t.name) FROM core.nodes t WHERE t.id = p_f.type_id),
                                         (SELECT coalesce(a.attributes ->> 'label', a.name) FROM core.nodes a WHERE a.id = p_f.action_id)) || ')'
$$;

-- Onayla (herkese aç; kapatılanı yeniden açar) ya da kapat. p_seen: ekranda görülen sürüm; bu arada değiştiyse N3A01.
CREATE OR REPLACE FUNCTION core.admin_template_decide(p_id uuid, p_action text, p_seen timestamptz, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('catalog');
  v_f  core.template_fields;
BEGIN
  SELECT * INTO v_f FROM core.template_fields WHERE id = p_id FOR UPDATE;
  IF NOT FOUND OR p_action IS NULL OR p_action NOT IN ('approve', 'archive') THEN
    RAISE EXCEPTION 'soru bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_f.updated_at IS DISTINCT FROM p_seen THEN
    RAISE EXCEPTION 'soru degisti' USING ERRCODE = 'N3A01';
  END IF;
  IF (SELECT core.template_fixed(a.attributes, v_f.field) FROM core.nodes a WHERE a.id = v_f.action_id) THEN
    RAISE EXCEPTION 'sablon: islemin kendi sorusu' USING ERRCODE = '22023';
  END IF;
  UPDATE core.template_fields
     SET status = CASE p_action WHEN 'approve' THEN 'active' ELSE 'archived' END,
         verified_at = CASE p_action WHEN 'approve' THEN clock_timestamp() ELSE verified_at END, updated_at = clock_timestamp()
   WHERE id = p_id RETURNING * INTO v_f;
  PERFORM core.admin_write_log(v_me, 'template.' || p_action, 'template', p_id, nullif(btrim(p_reason), ''),
                               jsonb_build_object('key', core.template_title(v_f), 'hold', v_f.hold));
  RETURN v_f.status;
END $$;

-- Soru ekle (p_id boş) ya da düzenle. Yöneticinin sorusu hemen açıktır ve kullanımla değişmez.
--   p_item = {"field","label","label_k","comp","hold"?}; düzenlemede kimlik (field) değişmez: birikmiş cevaplar ona bağlıdır.
CREATE OR REPLACE FUNCTION core.admin_template_save(p_id uuid, p_type text, p_action text, p_item jsonb,
                                                    p_seen timestamptz, p_reason text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.admin_need('catalog');
  v_f      core.template_fields;
  v_type   uuid;
  v_action uuid;
  v_field  text := p_item ->> 'field';
  v_before text;
  v_n      integer := 2;
BEGIN
  IF jsonb_typeof(p_item) IS DISTINCT FROM 'object' OR core.has_hidden_chars(p_item::text)
     OR coalesce(p_item ->> 'label', '') ~* '(https?://|www\.|javascript:|<\s*[a-z/!?])' THEN
    RAISE EXCEPTION 'sablon: soru gecersiz' USING ERRCODE = '22023';
  END IF;
  PERFORM core.template_comp_check(p_item -> 'comp');
  IF p_id IS NOT NULL THEN
    SELECT * INTO v_f FROM core.template_fields WHERE id = p_id FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'soru bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    IF v_f.updated_at IS DISTINCT FROM p_seen THEN
      RAISE EXCEPTION 'soru degisti' USING ERRCODE = 'N3A01';
    END IF;
    IF v_f.source = 'catalog' THEN      -- tanımı katalogda ya da işlem sözlüğünde
      RAISE EXCEPTION 'sablon: katalog alani' USING ERRCODE = '22023';
    END IF;
    v_type := v_f.type_id; v_action := v_f.action_id; v_before := v_f.label;
  ELSE
    SELECT id INTO v_action FROM core.nodes
     WHERE owner_id IS NULL AND kind = 'action' AND name = p_action AND status IN ('active', 'proposed');
    IF NOT FOUND THEN
      RAISE EXCEPTION 'islem bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    IF p_type IS NOT NULL THEN
      SELECT id INTO v_type FROM core.nodes WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
      IF NOT FOUND THEN
        RAISE EXCEPTION 'tur bulunamadi' USING ERRCODE = 'P0002';
      END IF;
    END IF;
    IF (SELECT count(*) FROM core.template_fields f
         WHERE f.type_id IS NOT DISTINCT FROM v_type AND f.action_id = v_action AND f.source = 'admin') >= 20 THEN
      RAISE EXCEPTION 'sablon dolu' USING ERRCODE = '22023';
    END IF;
  END IF;
  IF EXISTS (SELECT 1 FROM core.template_fields f WHERE f.type_id IS NOT DISTINCT FROM v_type AND f.action_id = v_action
                AND f.label_k = p_item ->> 'label_k' AND f.id IS DISTINCT FROM p_id) THEN
    RAISE EXCEPTION 'sablon sorusu var' USING ERRCODE = '23505';
  END IF;
  IF p_id IS NOT NULL THEN
    UPDATE core.template_fields SET label = btrim(p_item ->> 'label'), label_k = p_item ->> 'label_k', comp = p_item -> 'comp',
           hold = p_item ->> 'hold', source = 'admin', status = 'active', verified_at = clock_timestamp(), updated_at = clock_timestamp()
     WHERE id = p_id RETURNING * INTO v_f;
  ELSE
    WHILE EXISTS (SELECT 1 FROM core.template_fields f WHERE f.type_id IS NOT DISTINCT FROM v_type
                     AND f.action_id = v_action AND f.field = v_field) LOOP
      v_field := left(p_item ->> 'field', 36) || '_' || v_n;
      v_n := v_n + 1;
    END LOOP;
    INSERT INTO core.template_fields (type_id, action_id, field, label, label_k, comp, status, source, hold, verified_at)
    VALUES (v_type, v_action, v_field, btrim(p_item ->> 'label'), p_item ->> 'label_k', p_item -> 'comp', 'active', 'admin',
            p_item ->> 'hold', clock_timestamp())
    RETURNING * INTO v_f;
  END IF;
  PERFORM core.admin_write_log(v_me, CASE WHEN p_id IS NULL THEN 'template.add' ELSE 'template.edit' END, 'template', v_f.id,
                               nullif(btrim(p_reason), ''), jsonb_strip_nulls(jsonb_build_object('key', core.template_title(v_f),
                               'before', nullif(v_before, v_f.label), 'hold', v_f.hold)));
  RETURN v_f.id;
END $$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['core.template_fold(text)', 'core.template_fixed(jsonb, text)', 'core.template_title(core.template_fields)',
                           'core.template_waits(core.template_fields, core.nodes)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
  END LOOP;
  FOREACH f IN ARRAY ARRAY['core.template_get(text[], text)', 'core.admin_templates_waiting()',
                           'core.admin_templates(text, text, integer, integer)', 'core.admin_template_questions(text, text)',
                           'core.admin_template_types(text)', 'core.admin_template_decide(uuid, text, timestamptz, text)',
                           'core.admin_template_save(uuid, text, text, jsonb, timestamptz, text)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO n3_app', f);
  END LOOP;
END $$;

RESET ROLE;
COMMIT;
