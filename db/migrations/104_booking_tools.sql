-- =============================================================================
-- 104 — Randevunun geri kalanı: saat değiştirme, işletmenin elle yazdığı randevu, iptal süresi, müşteriye sorular,
--       kişiye göre fiyat, çevrim içi görüşme bağlantısı ve takvim aboneliği.
--
--   1. Saat değiştirme. Müşteri yeni saat ister: bu yeni bir istektir (bookings.moves = eski randevu). İşletme onaylayınca
--      eski saat boşa çıkar; onaylamazsa eski randevu olduğu gibi durur. İşletme kendisi değiştirirse eski saat moved_from'da
--      kalır, müşteri görür ve süreye bakılmadan iptal edebilir.
--   2. Elle randevu (core.add_booking): telefonla ya da yüz yüze alınan iş. customer_id boştur (hesap yok); saati tutar,
--      deftere aday olur. Kampanya ve sonuç kaydı yalnız müşterinin istediği randevudadır.
--   3. Sayfanın randevu ayarına (listing attributes.booking) eklenenler, hepsi isteğe bağlı:
--        cancel_notice  onaylı randevu en geç kaç dakika kala iptal edilir ya da değiştirilir (yalnız müşteri için)
--        questions      [{"label", "required", "options"}] en çok 5; cevaplar bookings.contact.answers
--        online         çevrim içi verilen hizmetlerin adları
--        resources[].prices  {"hizmet": fiyat} kişinin kendi fiyatı
--        auto           kendiliğinden onay (Anayasa 3, v1.33): işletme açtıysa boş saate gelen istek hemen onaylanır (bookings.auto).
--                       Aynı müşterinin bu sayfada gelecekte 2 onaylı randevusu varsa sonraki elle onaylanır (takvim doldurulamaz).
--      Görüşme bağlantısı herkese açık kayıtta DURMAZ: işin kaydındadır (intents.constraints.booking.meet_url), yalnız
--      onaylı randevuya yazılır (bookings.meet_url).
--   4. Takvim aboneliği (core.calendar_feed): Google, Apple ve Outlook'un okuduğu .ics adresi. Anahtarın yalnız özeti saklanır
--      (auth_tokens, 'api_key', scope calendar.read); işletme her an kapatır.
--
-- Çalıştırma (103'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/104_booking_tools.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.bookings ALTER COLUMN customer_id DROP NOT NULL;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS moves uuid REFERENCES core.bookings(id) ON DELETE SET NULL;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS moved_from timestamptz;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS meet_url text;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS auto boolean NOT NULL DEFAULT false;
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_meet_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_meet_chk CHECK (meet_url IS NULL OR (meet_url ~ '^https://' AND length(meet_url) <= 300));
CREATE INDEX IF NOT EXISTS bookings_moves_idx ON core.bookings (moves) WHERE moves IS NOT NULL;
-- Cevaplar da iletişimle aynı kayıtta: sınır 2 KB'den 6 KB'ye
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
            WHERE conrelid = 'core.bookings'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%pg_column_size(contact)%' LOOP
    EXECUTE format('ALTER TABLE core.bookings DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_contact_chk CHECK (jsonb_typeof(contact) = 'object' AND pg_column_size(contact) < 6144);

-- Elle yazılan randevu: kampanya fiyatı uygulanmaz (fiyatı işletme yazdı), sonuç sorulmaz (karşı tarafın hesabı yok).
DROP TRIGGER IF EXISTS bookings_promo ON core.bookings;
CREATE TRIGGER bookings_promo BEFORE INSERT ON core.bookings
  FOR EACH ROW WHEN (NEW.customer_id IS NOT NULL) EXECUTE FUNCTION core.promo_apply_booking();
DROP TRIGGER IF EXISTS bookings_result ON core.bookings;
CREATE TRIGGER bookings_result AFTER INSERT OR UPDATE OF status ON core.bookings
  FOR EACH ROW WHEN (NEW.customer_id IS NOT NULL) EXECUTE FUNCTION core.result_from_booking();
-- Saati değişen onaylı randevunun defter günü de değişir.
DROP TRIGGER IF EXISTS bookings_cash ON core.bookings;
CREATE TRIGGER bookings_cash AFTER INSERT OR UPDATE OF status, starts_at ON core.bookings
  FOR EACH ROW EXECUTE FUNCTION core.cash_from_booking();

-- Bu aralık dolu mu? Kişi seçiliyse o kişi, değilse sayfanın aynı anda alabildiği kadar. p_pending: bekleyen istek de sayılır.
CREATE OR REPLACE FUNCTION core.booking_full(p_listing uuid, p_cfg jsonb, p_res text, p_from timestamptz, p_to timestamptz,
                                             p_skip uuid[], p_pending boolean) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT count(*) >= CASE WHEN p_res IS NOT NULL THEN 1 ELSE greatest(1, least(20, coalesce((p_cfg ->> 'capacity')::int, 1))) END
    FROM core.bookings x
   WHERE x.listing_id = p_listing AND x.kind = 'slot' AND x.id <> ALL (array_remove(p_skip, NULL))
     AND (x.status = 'confirmed' OR (p_pending AND core.booking_holds(x)))
     AND (p_res IS NULL OR x.resource ->> 'key' = p_res)
     AND x.starts_at < p_to AND x.ends_at > p_from
$$;

-- Müşteri bu randevudan çıkabilir mi (iptal ya da saat değişikliği)? İşletmenin değiştirdiği saat süreye bakmaz.
CREATE OR REPLACE FUNCTION core.booking_can_leave(b core.bookings, p_cfg jsonb) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF b.status NOT IN ('pending', 'confirmed') OR b.starts_at <= now() THEN
    RAISE EXCEPTION 'randevu iptal edilemez' USING ERRCODE = '22023';
  END IF;
  IF b.status = 'confirmed' AND b.moved_from IS NULL
     AND b.starts_at < now() + make_interval(mins => coalesce((p_cfg ->> 'cancel_notice')::int, 0)) THEN
    RAISE EXCEPTION 'iptal suresi gecti' USING ERRCODE = '22023';
  END IF;
END $$;

-- Çevrim içi hizmetin görüşme bağlantısı (işin kaydından; herkese açık sayfada yoktur).
CREATE OR REPLACE FUNCTION core.booking_meet(p_owner uuid, p_listing uuid, p_services jsonb) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT i.constraints #>> '{booking,meet_url}' FROM core.intents i
   WHERE i.owner_id = p_owner AND i.constraints ->> 'listing_id' = p_listing::text
     AND i.constraints #>> '{booking,meet_url}' ~ '^https://' AND jsonb_typeof(i.constraints #> '{booking,online}') = 'array'
     AND EXISTS (SELECT 1 FROM jsonb_array_elements(p_services) s
                  WHERE (i.constraints #> '{booking,online}') ? (s ->> 'name')
                     OR (i.constraints #> '{booking,online}') ? split_part(s ->> 'name', ' · ', 1))
   ORDER BY i.updated_at DESC LIMIT 1
$$;
CREATE OR REPLACE FUNCTION core.booking_meet_fill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  NEW.meet_url := core.booking_meet(NEW.owner_id, NEW.listing_id, NEW.services);
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_meet ON core.bookings;
CREATE TRIGGER bookings_meet BEFORE INSERT OR UPDATE OF status ON core.bookings
  FOR EACH ROW WHEN (NEW.status = 'confirmed' AND NEW.kind = 'slot') EXECUTE FUNCTION core.booking_meet_fill();

-- Sahip sayfasını kaydedince: gelecekteki onaylı randevular yeni bağlantıyı alır.
CREATE OR REPLACE FUNCTION core.booking_meet_sync(p_listing uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.bookings b SET meet_url = m.url
    FROM (SELECT x.id, core.booking_meet(x.owner_id, x.listing_id, x.services) AS url FROM core.bookings x
           WHERE x.listing_id = p_listing AND x.owner_id = core.current_owner() AND x.kind = 'slot'
             AND x.status = 'confirmed' AND x.ends_at > now()) m
   WHERE b.id = m.id AND b.meet_url IS DISTINCT FROM m.url
$$;

-- 011'deki istek + saat değişikliği (p_moves), sorular ve kişinin fiyatı.
DROP FUNCTION IF EXISTS core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text);
CREATE OR REPLACE FUNCTION core.request_booking(p_listing uuid, p_services jsonb, p_starts timestamptz,
                                                p_contact jsonb, p_intent uuid DEFAULT NULL,
                                                p_resource text DEFAULT NULL,
                                                p_moves uuid DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me      uuid := core.current_owner();
  l         core.nodes%ROWTYPE;
  v_cfg     jsonb;
  v_names   text[];
  v_svc     jsonb := '[]'::jsonb;
  v_minutes integer := 0;
  v_ends    timestamptz;
  v_cap     integer;
  v_busy    integer;
  v_id      uuid;
  v_intent  uuid;
  v_res     jsonb;
  v_pick    jsonb;
  v_any_ok  boolean := false;
  v_old     core.bookings%ROWTYPE;
  v_ans     jsonb := '[]'::jsonb;
  v_prices  jsonb;
  v_auto    boolean;
  q         jsonb;
  a         text;
  s         jsonb;
  n         text;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object'
     OR coalesce(p_contact ->> 'phone', '') !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_contact ->> 'name', '')) NOT BETWEEN 2 AND 60
     OR length(coalesce(p_contact ->> 'note', '')) > 280
     OR core.has_hidden_chars(p_contact::text) THEN
    RAISE EXCEPTION 'gecersiz iletisim' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_services) IS DISTINCT FROM 'array' OR jsonb_array_length(p_services) NOT BETWEEN 1 AND 5 THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  IF p_resource IS NOT NULL AND p_resource !~ '^[a-z0-9_]{1,40}$' THEN
    RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
  END IF;

  -- Sayfa kilitlenir: aynı sayfaya gelen istek/onaylar sırayla işlenir (çifte randevu olmaz).
  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND jsonb_typeof(attributes -> 'booking') = 'object'
     AND (attributes ->> 'expires_at')::timestamptz > now()
   FOR UPDATE;
  IF NOT FOUND OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'randevu sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'booking';

  -- Saat değişikliği: yalnız kendi, aynı sayfadaki, gelecekteki randevusu; onaylıysa işletmenin süresi içinde.
  IF p_moves IS NOT NULL THEN
    SELECT * INTO v_old FROM core.bookings WHERE id = p_moves AND customer_id = v_me AND listing_id = l.id AND kind = 'slot' FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    PERFORM core.booking_can_leave(v_old, v_cfg);
  END IF;

  -- İşletmenin soruları: soru metni sayfadan, cevap müşteriden. Zorunlu soru boş geçilmez, seçimli soruda yalnız sayfadaki seçenek.
  FOR q IN SELECT e FROM jsonb_array_elements(CASE WHEN jsonb_typeof(v_cfg -> 'questions') = 'array' THEN v_cfg -> 'questions' ELSE '[]' END) e LOOP
    SELECT btrim(e ->> 'a') INTO a
      FROM jsonb_array_elements(CASE WHEN jsonb_typeof(p_contact -> 'answers') = 'array' THEN p_contact -> 'answers' ELSE '[]' END) e
     WHERE e ->> 'q' = q ->> 'label' LIMIT 1;
    IF coalesce(a, '') = '' THEN
      IF coalesce((q ->> 'required')::boolean, false) THEN
        RAISE EXCEPTION 'soru cevapsiz: %', q ->> 'label' USING ERRCODE = '22023';
      END IF;
    ELSIF length(a) > 120 OR (jsonb_typeof(q -> 'options') = 'array' AND jsonb_array_length(q -> 'options') > 0 AND NOT (q -> 'options') ? a) THEN
      RAISE EXCEPTION 'soru cevabi gecersiz: %', q ->> 'label' USING ERRCODE = '22023';
    ELSE
      v_ans := v_ans || jsonb_build_array(jsonb_build_object('q', q ->> 'label', 'a', a));
    END IF;
    a := NULL;
  END LOOP;

  -- Hizmetler ve süreleri sayfanın kendi listesinden (istemciden gelen süre kullanılmaz)
  SELECT array_agg(DISTINCT x) INTO v_names FROM jsonb_array_elements_text(p_services) x;
  IF coalesce(array_length(v_names, 1), 0) <> jsonb_array_length(p_services) THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  FOREACH n IN ARRAY v_names LOOP
    SELECT e INTO s FROM jsonb_array_elements(v_cfg -> 'services') e WHERE e ->> 'name' = n LIMIT 1;
    IF s IS NULL THEN
      RAISE EXCEPTION 'hizmet bulunamadi: %', n USING ERRCODE = '22023';
    END IF;
    v_minutes := v_minutes + (s ->> 'minutes')::int;
    v_svc := v_svc || jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
               'name', s ->> 'name', 'minutes', (s ->> 'minutes')::int, 'price_try', s -> 'price_try')));
    s := NULL;
  END LOOP;
  IF v_minutes > 480 THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  v_ends := p_starts + make_interval(mins => v_minutes);

  -- Aynı kişi aynı sayfada en çok 2 bekleyen istek tutabilir (saat kapatma kötüye kullanımı)
  IF (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me
        AND b.status = 'pending' AND b.hold_until > now() AND b.id IS DISTINCT FROM p_moves) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  IF jsonb_typeof(v_cfg -> 'resources') = 'array' AND jsonb_array_length(v_cfg -> 'resources') > 0 THEN
    -- Kaynaklı sayfa: istenen (ya da sıradaki) kaynak bu işi yapıyor, bu saatte çalışıyor ve boş olmalı.
    FOR v_res IN SELECT r FROM jsonb_array_elements(v_cfg -> 'resources') r
                  WHERE p_resource IS NULL OR r ->> 'key' = p_resource LOOP
      CONTINUE WHEN NOT core.booking_res_can(v_res, v_names)
                 OR NOT core.booking_slot_ok(core.booking_res_cfg(v_cfg, v_res), p_starts, v_minutes);
      v_any_ok := true;
      IF NOT EXISTS (SELECT 1 FROM core.bookings b
                      WHERE b.listing_id = l.id AND b.id IS DISTINCT FROM p_moves AND b.id IS DISTINCT FROM v_old.moves AND core.booking_holds(b) AND b.resource ->> 'key' = v_res ->> 'key'
                        AND b.starts_at < v_ends AND b.ends_at > p_starts) THEN
        v_pick := jsonb_build_object('key', v_res ->> 'key', 'name', left(v_res ->> 'name', 40));
        v_prices := v_res -> 'prices';
        EXIT;
      END IF;
    END LOOP;
    IF NOT v_any_ok THEN
      RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
    END IF;
    IF v_pick IS NULL THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
    END IF;
  ELSE
    IF NOT core.booking_slot_ok(v_cfg, p_starts, v_minutes) THEN
      RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
    END IF;
    v_cap := greatest(1, least(20, coalesce((v_cfg ->> 'capacity')::int, 1)));
    SELECT count(*) INTO v_busy FROM core.bookings b
     WHERE b.listing_id = l.id AND b.id IS DISTINCT FROM p_moves AND b.id IS DISTINCT FROM v_old.moves AND core.booking_holds(b) AND b.starts_at < v_ends AND b.ends_at > p_starts;
    IF v_busy >= v_cap THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
    END IF;
  END IF;

  -- Kişinin kendi fiyatı varsa hizmetin fiyatı odur (işletme yazar)
  IF jsonb_typeof(v_prices) = 'object' THEN
    SELECT jsonb_agg(CASE WHEN jsonb_typeof(v_prices -> (e ->> 'name')) = 'number'
                          THEN e || jsonb_build_object('price_try', v_prices -> (e ->> 'name')) ELSE e END ORDER BY i)
      INTO v_svc FROM jsonb_array_elements(v_svc) WITH ORDINALITY x(e, i);
  END IF;

  -- Yerine geçtiği istek onaylanmamışsa kapanır; onaylı randevu, işletme yeni saati onaylayana kadar durur.
  IF p_moves IS NOT NULL THEN
    UPDATE core.bookings SET status = 'cancelled', decided_at = now()
     WHERE status = 'pending' AND (id = p_moves OR moves = p_moves) AND customer_id = v_me;
  END IF;

  -- Kendiliğinden onay yalnız işletmenin açık ayarıyla; sorularda ve saat denetiminde fark yoktur.
  v_auto := v_cfg -> 'auto' = 'true'::jsonb
            AND (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me AND b.kind = 'slot'
                    AND b.status = 'confirmed' AND b.starts_at > now() AND b.id IS DISTINCT FROM p_moves) < 2;

  INSERT INTO core.bookings (owner_id, listing_id, customer_id, customer_intent_id, services, starts_at, ends_at,
                             hold_until, contact, resource, auto, moves)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_svc, p_starts, v_ends,
          least(p_starts, now() + interval '24 hours'),
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', ''))
            || CASE WHEN v_ans = '[]'::jsonb THEN '{}'::jsonb ELSE jsonb_build_object('answers', v_ans) END, v_pick, coalesce(v_auto, false),
          CASE WHEN v_old.status = 'confirmed' THEN p_moves ELSE v_old.moves END)
  RETURNING id INTO v_id;

  SELECT id INTO v_intent FROM core.intents
   WHERE owner_id = l.owner_id AND constraints ->> 'listing_id' = l.id::text
     AND state NOT IN ('closed','failed','expired','cancelled')
   LIMIT 1;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (l.owner_id, v_intent, 'user', v_me, 'platform', 'inbound', 'booking_requested',
          jsonb_strip_nulls(jsonb_build_object('booking_id', v_id, 'listing_id', l.id, 'starts_at', p_starts,
                                               'services', v_svc, 'resource', v_pick, 'moves', p_moves, 'auto', nullif(v_auto, false))), false);
  INSERT INTO core.jobs (owner_id, intent_id, job_type, payload)
  VALUES (l.owner_id, v_intent, 'notify_owner', jsonb_build_object('booking_id', v_id));
  IF v_auto THEN
    PERFORM core.decide_booking_as(l.owner_id, l.owner_id, v_id, true);
  END IF;
  RETURN v_id;
END $$;

-- 016'daki karar + saat değişikliği: yeni saat onaylanınca eskisi boşa çıkar.
CREATE OR REPLACE FUNCTION core.decide_booking_as(p_business uuid, p_actor uuid, p_booking uuid, p_accept boolean)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  b       core.bookings%ROWTYPE;
  v_cfg   jsonb;
  v_rent  jsonb;
  v_busy  integer;
  v_units integer;
  v_new   text := CASE WHEN p_accept THEN 'confirmed' ELSE 'declined' END;
  d       date;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = p_business AND p_business IS NOT NULL;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes -> 'booking', attributes -> 'rental' INTO v_cfg, v_rent
    FROM core.nodes WHERE id = b.listing_id FOR UPDATE;
  SELECT * INTO b FROM core.bookings WHERE id = p_booking FOR UPDATE;
  IF b.status <> 'pending' THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez: %', b.status USING ERRCODE = '22023';
  END IF;
  IF p_accept THEN
    IF b.kind = 'rental' THEN
      IF b.ends_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      SELECT greatest(1, least(50, coalesce((e ->> 'units')::int, 1))) INTO v_units
        FROM jsonb_array_elements(coalesce(v_rent -> 'items', '[]'::jsonb)) e
       WHERE e ->> 'name' = b.services -> 0 ->> 'name' LIMIT 1;
      v_units := coalesce(v_units, 1);
      FOR d IN SELECT generate_series((b.starts_at AT TIME ZONE 'Europe/Istanbul')::date,
                                      ((b.ends_at AT TIME ZONE 'Europe/Istanbul')::date - 1), interval '1 day')::date LOOP
        SELECT count(*) INTO v_busy FROM core.bookings x
         WHERE x.listing_id = b.listing_id AND x.id <> b.id AND x.kind = 'rental' AND x.status = 'confirmed'
           AND x.services -> 0 ->> 'name' = b.services -> 0 ->> 'name'
           AND x.starts_at < (d + 1)::timestamp AT TIME ZONE 'Europe/Istanbul'
           AND x.ends_at > d::timestamp AT TIME ZONE 'Europe/Istanbul';
        IF v_busy >= v_units THEN
          RAISE EXCEPTION 'bu tarih dolu' USING ERRCODE = '23P01';
        END IF;
      END LOOP;
    ELSE
      IF b.starts_at <= now() THEN
        RAISE EXCEPTION 'randevu saati gecti' USING ERRCODE = '22023';
      END IF;
      IF core.booking_full(b.listing_id, v_cfg, b.resource ->> 'key', b.starts_at, b.ends_at, ARRAY[b.id, b.moves], false) THEN
        RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
      END IF;
      -- Saat değişikliği onaylandı: eski saat boşa çıkar (yenisi onaylanmadan önce, aynı işlemde)
      UPDATE core.bookings SET status = 'cancelled', decided_at = now()
       WHERE id = b.moves AND status = 'confirmed' AND customer_id = b.customer_id;
    END IF;
  END IF;
  UPDATE core.bookings SET status = v_new, decided_at = now() WHERE id = b.id;
  INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (b.customer_id,
          (SELECT id FROM core.intents WHERE id = b.customer_intent_id AND owner_id = b.customer_id),
          'user', p_actor, 'platform', 'inbound', 'booking_' || v_new,
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at));
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (b.customer_id, 'notify_owner', jsonb_build_object('booking_id', b.id));
  RETURN v_new;
END $$;

-- İki taraf da gelecekteki randevuyu iptal edebilir. Müşteri onaylı randevuda işletmenin süresine uyar.
CREATE OR REPLACE FUNCTION core.cancel_booking(p_booking uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  b       core.bookings%ROWTYPE;
  v_cfg   jsonb;
  v_other uuid;
BEGIN
  SELECT * INTO b FROM core.bookings
   WHERE id = p_booking AND v_me IS NOT NULL AND v_me IN (owner_id, customer_id) FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_me <> b.owner_id THEN
    SELECT attributes -> CASE WHEN b.kind = 'rental' THEN 'rental' ELSE 'booking' END INTO v_cfg FROM core.nodes WHERE id = b.listing_id;
  END IF;
  PERFORM core.booking_can_leave(b, v_cfg);
  UPDATE core.bookings SET status = 'cancelled', decided_at = now() WHERE id = b.id OR (moves = b.id AND status = 'pending');
  v_other := CASE WHEN v_me = b.owner_id THEN b.customer_id ELSE b.owner_id END;
  IF v_other IS NOT NULL THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (v_other, 'user', v_me, 'platform', 'inbound', 'booking_cancelled',
            jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at,
                               'by', CASE WHEN v_me = b.owner_id THEN 'business' ELSE 'customer' END));
  END IF;
  RETURN 'cancelled';
END $$;

-- Sahip: kendi takvimine randevu yazar (telefonla gelen, kapıdan giren, toplantı). Çalışma saatine bakmaz, çakışmaya bakar.
CREATE OR REPLACE FUNCTION core.add_booking(p_listing uuid, p_services jsonb, p_starts timestamptz, p_contact jsonb,
                                            p_resource text DEFAULT NULL) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me      uuid := core.current_owner();
  l         core.nodes%ROWTYPE;
  v_cfg     jsonb;
  v_svc     jsonb;
  v_minutes integer;
  v_res     jsonb;
  v_id      uuid;
BEGIN
  SELECT * INTO l FROM core.nodes WHERE id = p_listing AND owner_id = v_me AND v_me IS NOT NULL AND kind = 'listing'
     AND jsonb_typeof(attributes -> 'booking') = 'object' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'booking';
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object' OR length(coalesce(p_contact ->> 'name', '')) NOT BETWEEN 2 AND 60
     OR coalesce(p_contact ->> 'phone', '') !~ '^(\+905[0-9]{9})?$' OR length(coalesce(p_contact ->> 'note', '')) > 280
     OR core.has_hidden_chars(p_contact::text) THEN
    RAISE EXCEPTION 'gecersiz iletisim' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_services) IS DISTINCT FROM 'array' OR jsonb_array_length(p_services) NOT BETWEEN 1 AND 5
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(p_services) e
                 WHERE length(coalesce(e ->> 'name', '')) NOT BETWEEN 1 AND 80 OR coalesce(e ->> 'minutes', '') !~ '^[0-9]{1,3}$'
                    OR (e ? 'price_try' AND coalesce(e ->> 'price_try', '') !~ '^[0-9]{1,7}$')) THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  SELECT sum((e ->> 'minutes')::int),
         jsonb_agg(jsonb_strip_nulls(jsonb_build_object('name', e ->> 'name', 'minutes', (e ->> 'minutes')::int, 'price_try', (e ->> 'price_try')::int)))
    INTO v_minutes, v_svc FROM jsonb_array_elements(p_services) e;
  IF v_minutes NOT BETWEEN 5 AND 480 OR extract(second FROM p_starts) <> 0
     OR p_starts < now() - interval '7 days' OR p_starts > now() + interval '366 days' THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  -- Ekipli sayfada saat kişiye yazılır: kimin takviminin dolduğu bilinmeden kayıt olmaz
  IF jsonb_typeof(v_cfg -> 'resources') = 'array' AND jsonb_array_length(v_cfg -> 'resources') > 0 THEN
    SELECT jsonb_build_object('key', e ->> 'key', 'name', left(e ->> 'name', 40)) INTO v_res
      FROM jsonb_array_elements(v_cfg -> 'resources') e WHERE e ->> 'key' = p_resource LIMIT 1;
    IF v_res IS NULL THEN
      RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
    END IF;
  END IF;
  IF core.booking_full(l.id, v_cfg, v_res ->> 'key', p_starts, p_starts + make_interval(mins => v_minutes), '{}', true) THEN
    RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
  END IF;
  INSERT INTO core.bookings (owner_id, listing_id, services, starts_at, ends_at, status, hold_until, contact, resource, decided_at)
  VALUES (v_me, l.id, v_svc, p_starts, p_starts + make_interval(mins => v_minutes), 'confirmed', now(),
          jsonb_strip_nulls(jsonb_build_object('name', p_contact ->> 'name', 'phone', nullif(p_contact ->> 'phone', ''),
                                               'note', coalesce(p_contact ->> 'note', ''))), v_res, now())
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Sahip: onaylı randevunun saatini (ve kişisini) değiştirir. Müşteri eski ve yeni saati görür, isterse iptal eder.
CREATE OR REPLACE FUNCTION core.move_booking(p_booking uuid, p_starts timestamptz, p_resource text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me   uuid := core.current_owner();
  b      core.bookings%ROWTYPE;
  v_cfg  jsonb;
  v_res  jsonb;
  v_ends timestamptz;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = v_me AND v_me IS NOT NULL AND kind = 'slot';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  SELECT attributes -> 'booking' INTO v_cfg FROM core.nodes WHERE id = b.listing_id FOR UPDATE;
  SELECT * INTO b FROM core.bookings WHERE id = p_booking FOR UPDATE;
  IF b.status <> 'confirmed' OR b.starts_at <= now() THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF p_starts IS NULL OR extract(second FROM p_starts) <> 0 OR p_starts <= now() OR p_starts > now() + interval '366 days' THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  v_res := b.resource;
  IF p_resource IS NOT NULL AND p_resource IS DISTINCT FROM b.resource ->> 'key' THEN
    SELECT jsonb_build_object('key', e ->> 'key', 'name', left(e ->> 'name', 40)) INTO v_res
      FROM jsonb_array_elements(coalesce(v_cfg -> 'resources', '[]')) e WHERE e ->> 'key' = p_resource LIMIT 1;
    IF v_res IS NULL THEN
      RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
    END IF;
  END IF;
  IF p_starts = b.starts_at AND v_res IS NOT DISTINCT FROM b.resource THEN
    RETURN;
  END IF;
  v_ends := p_starts + (b.ends_at - b.starts_at);
  IF core.booking_full(b.listing_id, v_cfg, v_res ->> 'key', p_starts, v_ends, ARRAY[b.id], true) THEN
    RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
  END IF;
  UPDATE core.bookings SET status = 'cancelled', decided_at = now() WHERE moves = b.id AND status = 'pending';
  UPDATE core.bookings SET starts_at = p_starts, ends_at = v_ends, resource = v_res,
         moved_from = CASE WHEN customer_id IS NULL OR p_starts = b.starts_at THEN moved_from ELSE b.starts_at END
   WHERE id = b.id;
  IF b.customer_id IS NOT NULL THEN
    PERFORM core.result_arm('booking', b.id, p_starts + interval '15 minutes', v_ends, 7);
    INSERT INTO core.events (owner_id, intent_id, actor_kind, actor_node_id, channel, direction, kind, payload)
    VALUES (b.customer_id, (SELECT id FROM core.intents WHERE id = b.customer_intent_id AND owner_id = b.customer_id),
            'user', v_me, 'platform', 'inbound', 'booking_moved',
            jsonb_build_object('booking_id', b.id, 'from', b.starts_at, 'starts_at', p_starts));
    INSERT INTO core.jobs (owner_id, job_type, payload)
    VALUES (b.customer_id, 'notify_owner', jsonb_build_object('booking_id', b.id));
  END IF;
END $$;

-- Sayfa el değiştirince (misafir hesaba geçer, kurum üstlenir) müşterisiz randevular ve takvim aboneliği sayfayla gider.
CREATE OR REPLACE FUNCTION core.booking_follow_page() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.bookings SET owner_id = NEW.owner_id WHERE listing_id = NEW.id AND owner_id = OLD.owner_id AND customer_id IS NULL;
  UPDATE core.auth_tokens SET owner_id = NEW.owner_id
   WHERE owner_id = OLD.owner_id AND token_type = 'api_key' AND meta ->> 'calendar' = NEW.id::text;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS nodes_booking_follow ON core.nodes;
CREATE TRIGGER nodes_booking_follow AFTER UPDATE OF owner_id ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'listing' AND OLD.owner_id IS DISTINCT FROM NEW.owner_id) EXECUTE FUNCTION core.booking_follow_page();

-- Takvim aboneliği: anahtarı bilen (işletmenin takvim uygulaması) o sayfanın onaylı randevularını okur. Müşterinin numarası
-- hiç dönmez; adı yalnız işletme bağlantıyı "adlarıyla" açtıysa döner.
CREATE OR REPLACE FUNCTION core.calendar_feed(p_token text)
RETURNS TABLE (page text, id uuid, services jsonb, resource text, customer text, starts_at timestamptz, ends_at timestamptz,
               kind text, changed_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH t AS (SELECT owner_id, (meta ->> 'calendar')::uuid AS listing_id, coalesce((meta ->> 'names')::boolean, false) AS names
               FROM core.auth_tokens
              WHERE token_hash = sha256(convert_to(p_token, 'UTF8')) AND token_type = 'api_key' AND 'calendar.read' = ANY (scopes)
                AND revoked_at IS NULL AND expires_at > now())
  SELECT n.name, b.id, b.services, b.resource ->> 'name', CASE WHEN t.names THEN b.contact ->> 'name' END, b.starts_at, b.ends_at,
         b.kind, b.updated_at
    FROM t JOIN core.nodes n ON n.id = t.listing_id AND n.owner_id = t.owner_id
    LEFT JOIN core.bookings b ON b.listing_id = t.listing_id AND b.owner_id = t.owner_id AND b.status = 'confirmed'
          AND b.starts_at BETWEEN now() - interval '60 days' AND now() + interval '366 days'
   ORDER BY b.starts_at LIMIT 2000
$$;

REVOKE ALL ON FUNCTION core.booking_full(uuid, jsonb, text, timestamptz, timestamptz, uuid[], boolean), core.booking_can_leave(core.bookings, jsonb),
  core.booking_meet(uuid, uuid, jsonb), core.booking_meet_fill(), core.booking_meet_sync(uuid),
  core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text, uuid), core.decide_booking_as(uuid, uuid, uuid, boolean),
  core.cancel_booking(uuid), core.add_booking(uuid, jsonb, timestamptz, jsonb, text), core.move_booking(uuid, timestamptz, text),
  core.booking_follow_page(), core.calendar_feed(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.booking_meet_sync(uuid), core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text, uuid),
  core.cancel_booking(uuid), core.add_booking(uuid, jsonb, timestamptz, jsonb, text), core.move_booking(uuid, timestamptz, text),
  core.calendar_feed(text) TO n3_app;
COMMIT;
