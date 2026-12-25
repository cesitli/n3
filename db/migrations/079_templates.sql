-- =============================================================================
-- 079 — Şablonlar: her tür × işlem için sorular kullanımla oluşur ve öğrenir (Anayasa 1.2, 16.2; 010 ve 031'in devamı).
--
-- Şablon = (tür, işlem) çiftinin soruları. Kodda ya da tohumda soru listesi yoktur: model bir soruyu ilk kez
-- sorduğunda, kullanıcı kartı yanıtlayınca soru burada kayıt olur.
--   * proposed : yalnız bu soruyu kendi kartında görmüş kullanıcıya şablon olarak döner.
--   * active   : 5 farklı kullanıcı yanıtlayınca ya da yönetici onaylayınca herkese döner.
--   * hold     : tutar, hukuk gibi konular ve normal riskli olmayan işlemler. Kanıtla açılmaz, yönetici onayı bekler
--                (sağlık ve kişisel bilgi soruları uygulamada hiç yazılmaz: app/agent/templates.py).
--   * catalog  : katalogdaki tür alanı ya da işlemin kendi sorusu. Tanımı orada durur; burada yalnız kullanımı sayılır.
-- Sıra: işi sonuca ulaştıran ve en çok yanıtlanan önce. En az 5 kişinin gördüğü ve %20'den azının yanıtladığı soru
-- düşer (silinmez; yanıt oranı yükselirse geri gelir). Yöneticinin kararı (source = 'admin') kullanımla değişmez.
--
-- Gizlilik: tablolar uygulamaya kapalıdır (RLS, ilke yok). Kimin yanıtladığı döndürülmez, cevabın kendisi hiç yazılmaz
-- (seçenek değerleri 010'dadır). Türü ya da işlemi bilinmeyen işte sessizce bir şey yapılmaz.
--
-- Çalıştırma (depo klasöründen, 078'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/079_templates.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.template_fields (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  type_id    uuid REFERENCES core.nodes(id) ON DELETE CASCADE,            -- NULL: tür bağlanmayan işlem (plan, belge)
  action_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  field      text NOT NULL CHECK (field ~ '^[a-z][a-z0-9_]{0,39}$'),
  label      text NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
  label_k    text NOT NULL CHECK (length(label_k) BETWEEN 1 AND 80),       -- katlanmış soru: aynı soru iki kez açılmaz
  comp       jsonb NOT NULL,                                              -- kart bileşeni (kimlik ve etiket hariç)
  status     text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'active', 'archived')),
  source     text NOT NULL DEFAULT 'model' CHECK (source IN ('model', 'catalog', 'admin')),
  hold       text CHECK (hold IN ('money', 'legal')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (type_id, action_id, field),
  UNIQUE NULLS NOT DISTINCT (type_id, action_id, label_k)
);
CREATE INDEX IF NOT EXISTS template_fields_action_idx ON core.template_fields (action_id);

CREATE TABLE IF NOT EXISTS core.template_use (
  field_id  uuid NOT NULL REFERENCES core.template_fields(id) ON DELETE CASCADE,
  owner_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  answered  boolean NOT NULL DEFAULT false,   -- son gösterimde yanıtladı mı
  finished  boolean NOT NULL DEFAULT false,   -- bu soruyu yanıtladığı bir iş sonuca ulaştı
  at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (field_id, owner_id)
);
CREATE INDEX IF NOT EXISTS template_use_owner_idx ON core.template_use (owner_id, at);

ALTER TABLE core.template_fields ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.template_fields FORCE ROW LEVEL SECURITY;
ALTER TABLE core.template_use ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.template_use FORCE ROW LEVEL SECURITY;

-- Bileşenin biçimi (sütun kuralı değil işlev: yönetici düzenlemesi de aynı kurala bakar). Konum, kişi seçimi, onay gibi
-- çekirdek bileşenleri şablona giremez.
CREATE OR REPLACE FUNCTION core.template_comp_check(p_comp jsonb) RETURNS void
LANGUAGE plpgsql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_type text := p_comp ->> 'type';
  v_opts jsonb := p_comp -> 'options';
BEGIN
  IF jsonb_typeof(p_comp) IS DISTINCT FROM 'object' OR pg_column_size(p_comp) > 4096
     OR core.has_hidden_chars(p_comp::text) OR p_comp::text ~* '(https?://|www\.|javascript:|<\s*[a-z/!?])'
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_comp) k
                 WHERE k NOT IN ('type', 'options', 'unit', 'min', 'max', 'step', 'max_len', 'max_select'))
     OR coalesce(v_type, '') NOT IN ('single_select', 'multi_select', 'number', 'range', 'date', 'date_range',
                                     'capacity_picker', 'text') THEN
    RAISE EXCEPTION 'sablon: soru bicimi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (v_type IN ('single_select', 'multi_select')) <> (v_opts IS NOT NULL) THEN
    RAISE EXCEPTION 'sablon: secenek yalniz secim sorusunda ve zorunlu' USING ERRCODE = '22023';
  END IF;
  IF v_opts IS NOT NULL AND (jsonb_typeof(v_opts) <> 'array' OR jsonb_array_length(v_opts) NOT BETWEEN 1 AND 10
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(v_opts) o
                 WHERE jsonb_typeof(o) <> 'string' OR length(btrim(o #>> '{}')) NOT BETWEEN 1 AND 60)) THEN
    RAISE EXCEPTION 'sablon: secenekler gecersiz' USING ERRCODE = '22023';
  END IF;
END $$;

-- Uygulama: yanıtlanan karttaki soruları yazar.
--   p_items = [{"field","label","label_k","comp","answered","catalog"?,"hold"?}, ...] (en çok 8)
-- Kullanıcı başına günde en çok 200 gözlem, şablon başına en çok 40 soru.
CREATE OR REPLACE FUNCTION core.template_observe(p_type text, p_action text, p_items jsonb) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_type   uuid;
  v_action core.nodes;
  v_f      core.template_fields;
  o        jsonb;
  v_n      integer := 0;
BEGIN
  IF v_me IS NULL OR jsonb_typeof(p_items) IS DISTINCT FROM 'array' OR jsonb_array_length(p_items) = 0 THEN
    RETURN 0;
  END IF;
  IF jsonb_array_length(p_items) > 8 OR core.has_hidden_chars(p_items::text) THEN
    RAISE EXCEPTION 'sablon: gecersiz gozlem' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_action FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'action' AND name = p_action AND status IN ('active', 'proposed');
  IF NOT FOUND THEN
    RETURN 0;
  END IF;
  IF p_type IS NOT NULL THEN
    SELECT id INTO v_type FROM core.nodes
     WHERE owner_id IS NULL AND kind = 'type' AND name = p_type AND status = 'active';
    IF NOT FOUND THEN
      RETURN 0;
    END IF;
  END IF;
  IF (SELECT count(*) FROM core.template_use WHERE owner_id = v_me AND at > now() - interval '1 day') >= 200 THEN
    RETURN 0;
  END IF;
  FOR o IN SELECT * FROM jsonb_array_elements(p_items) LOOP
    SELECT * INTO v_f FROM core.template_fields f
     WHERE f.type_id IS NOT DISTINCT FROM v_type AND f.action_id = v_action.id
       AND (f.label_k = o ->> 'label_k' OR f.field = o ->> 'field')
     ORDER BY f.label_k = o ->> 'label_k' DESC LIMIT 1;
    IF NOT FOUND THEN
      PERFORM core.template_comp_check(o -> 'comp');
      IF (SELECT count(*) FROM core.template_fields f
           WHERE f.type_id IS NOT DISTINCT FROM v_type AND f.action_id = v_action.id) >= 40 THEN
        CONTINUE;
      END IF;
      INSERT INTO core.template_fields (type_id, action_id, field, label, label_k, comp, status, source, hold)
      VALUES (v_type, v_action.id, o ->> 'field', btrim(o ->> 'label'), o ->> 'label_k', o -> 'comp',
              CASE WHEN coalesce((o ->> 'catalog')::boolean, false) THEN 'active' ELSE 'proposed' END,
              CASE WHEN coalesce((o ->> 'catalog')::boolean, false) THEN 'catalog' ELSE 'model' END, o ->> 'hold')
      ON CONFLICT DO NOTHING RETURNING * INTO v_f;
      IF v_f.id IS NULL THEN
        CONTINUE;      -- aynı anda başka biri açtı; bir sonraki kullanımda sayılır
      END IF;
    END IF;
    INSERT INTO core.template_use (field_id, owner_id, answered)
    VALUES (v_f.id, v_me, coalesce((o ->> 'answered')::boolean, false))
    ON CONFLICT (field_id, owner_id) DO UPDATE SET answered = EXCLUDED.answered, at = now();
    -- Kanıtla açılma: yalnız modelin önerdiği, beklemeye alınmamış soru ve normal riskli, açık işlem
    IF v_f.status = 'proposed' AND v_f.source = 'model' AND v_f.hold IS NULL
       AND v_action.status = 'active' AND v_action.attributes ->> 'risk' = 'normal'
       AND (SELECT count(*) FROM core.template_use u WHERE u.field_id = v_f.id AND u.answered) >= 5 THEN
      UPDATE core.template_fields SET status = 'active', updated_at = now() WHERE id = v_f.id;
    END IF;
    v_n := v_n + 1;
  END LOOP;
  RETURN v_n;
END $$;

-- Uygulama: bu kullanıcının görebileceği şablon (herkese açık sorular + kendi gördüğü öneriler). Kimlik dönmez.
--   p_types: işin türü ve üst türleri, yakından uzağa; aynı soru en yakın türden alınır.
--   rare: çok kişinin gördüğü ama az kişinin yanıtladığı soru (şablonda sorulmaz; katalog alanı da sona düşer)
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
     WHERE f.status <> 'archived'
       AND CASE WHEN f.type_id IS NULL THEN coalesce(cardinality(p_types), 0) = 0 ELSE t.id IS NOT NULL END
  ), s AS (
    SELECT f.id, count(u.*) AS shown, count(u.*) FILTER (WHERE u.answered) AS answered,
           count(u.*) FILTER (WHERE u.finished) AS finished, coalesce(bool_or(u.owner_id = core.current_owner()), false) AS mine
      FROM f LEFT JOIN core.template_use u ON u.field_id = f.id GROUP BY f.id
  ), v AS (
    SELECT DISTINCT ON (f.label_k) f.*, s.shown, s.answered, s.finished
      FROM f JOIN s ON s.id = f.id
     WHERE f.status = 'active' OR s.mine
     ORDER BY f.label_k, f.pos
  )
  SELECT v.field, v.label, v.comp, v.status, v.source,
         v.source <> 'admin' AND v.shown >= 5 AND v.answered * 5 < v.shown
    FROM v
   ORDER BY v.source = 'admin' DESC, (v.answered + v.finished + 1.0) / (v.shown + 2.0) DESC, v.answered DESC, v.field
   LIMIT 40
$$;

-- Sonuç sinyali: iş gerçekleşen bir sonuçla (anlaşma, yapılan plan, hazırlanan belge) kapanınca o işte yanıtlanan soruların işe yaradığı yazılır.
CREATE OR REPLACE FUNCTION core.template_finish() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.nodes n WHERE n.owner_id IS NULL AND n.kind = 'outcome'
                AND n.name = NEW.result ->> 'outcome' AND n.attributes ->> 'state' = 'closed'
                AND ((n.attributes ->> 'matched')::boolean OR (n.attributes ->> 'on_platform')::boolean)) THEN
    UPDATE core.template_use u SET finished = true
      FROM core.template_fields f
      JOIN core.nodes a ON a.id = f.action_id AND a.name = NEW.kind
      LEFT JOIN core.nodes t ON t.id = f.type_id
     WHERE u.field_id = f.id AND u.owner_id = NEW.owner_id AND u.answered AND NOT u.finished
       AND t.name IS NOT DISTINCT FROM CASE WHEN f.type_id IS NULL THEN NULL ELSE NEW.constraints ->> 'type' END
       AND f.field IN (SELECT x ->> 'id' FROM jsonb_array_elements(
             CASE WHEN jsonb_typeof(NEW.constraints -> 'answers') = 'array' THEN NEW.constraints -> 'answers' ELSE '[]' END) x);
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS intents_template_finish ON core.intents;
CREATE TRIGGER intents_template_finish AFTER UPDATE OF result ON core.intents
  FOR EACH ROW WHEN (NEW.result ? 'outcome' AND NOT coalesce(OLD.result ? 'outcome', false))
  EXECUTE FUNCTION core.template_finish();

REVOKE ALL ON core.template_fields, core.template_use FROM PUBLIC;
REVOKE ALL ON FUNCTION core.template_comp_check(jsonb), core.template_observe(text, text, jsonb),
                       core.template_get(text[], text), core.template_finish() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.template_observe(text, text, jsonb), core.template_get(text[], text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.template_finish() TO n3_app, n3_worker;

RESET ROLE;
COMMIT;
