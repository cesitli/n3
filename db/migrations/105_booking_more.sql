-- =============================================================================
-- 105 — Randevuda birden çok kişi, tekrar, bekleme listesi, ek hizmetler ve saat / fiyat kuralları.
--
--   Sayfanın randevu ayarına (listing attributes.booking) eklenenler, hepsi isteğe bağlı; yoksa davranış 104'teki gibidir:
--     services[].seats   grup hizmeti: aynı saatte en çok kaç kişi (bookings.party toplamı). Aynı hizmetin aynı saatteki
--                        kişileri tek seanstır, takvimde tek yer tutar. Grup hizmeti başka hizmetle birlikte alınmaz.
--     services[].when    {"days", "from", "to"} hizmet yalnız bu gün ve saatlerde verilir
--     extras             [{"name", "price_try", "minutes", "only"}] randevuya eklenen küçük işler; services dizisine "extra" ile yazılır
--     special            [{"date", "open", "close"}] o güne özel saat (kapalı gün "off" yine geçerlidir)
--     gap                iki randevu arasında boş kalacak dakika
--     rates              [{"days", "from", "to", "percent"}] o saatlerde fiyat farkı (işletme yazar)
--     repeat_max         düzenli randevu: bir kerede en çok kaç randevu (0: kapalı); hepsi aynı bookings.series
--     waitlist           dolu güne bekleme listesi
--     deposit            {"kind": "try" | "percent", "value"} kapora. Doğrudan işletmenin kendi hesabına ödenir; platform parayı tutmaz,
--                        ödemeyi görmez (Anayasa 7.17). IBAN ve alıcı adı herkese açık kayıtta DURMAZ: işin kaydındadır
--                        (intents.constraints.booking.deposit_account), yalnız onaylı randevuya yazılır (bookings.deposit).
--   Sıra: kampanya (063) hizmetin fiyatına uygulanır, sonra saat farkı, sonra kişi sayısı. Ek hizmete kampanya uygulanmaz.
--   Bekleme listesi (core.booking_waits) saat tutmaz ve söz vermez: yer açılınca müşteri "Randevularım"da, işletme takvimde görür.
--
-- Çalıştırma (104'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/105_booking_more.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS party integer NOT NULL DEFAULT 1;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS series uuid;
ALTER TABLE core.bookings ADD COLUMN IF NOT EXISTS deposit jsonb;   -- {"amount_try", "iban", "holder", "paid_at"}
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_deposit_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_deposit_chk CHECK (deposit IS NULL OR (jsonb_typeof(deposit) = 'object' AND pg_column_size(deposit) < 1024));
ALTER TABLE core.bookings DROP CONSTRAINT IF EXISTS bookings_party_chk;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_party_chk CHECK (party BETWEEN 1 AND 50);
CREATE INDEX IF NOT EXISTS bookings_series_idx ON core.bookings (series) WHERE series IS NOT NULL;
-- En çok 5 hizmet + 5 ek hizmet
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
            WHERE conrelid = 'core.bookings'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%jsonb_array_length(services)%' LOOP
    EXECUTE format('ALTER TABLE core.bookings DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
ALTER TABLE core.bookings ADD CONSTRAINT bookings_services_chk CHECK (jsonb_typeof(services) = 'array' AND jsonb_array_length(services) BETWEEN 1 AND 10);

-- 019'daki kural + o güne özel saat.
CREATE OR REPLACE FUNCTION core.booking_slot_ok(p_cfg jsonb, p_starts timestamptz, p_minutes integer) RETURNS boolean
LANGUAGE plpgsql STABLE AS $$
DECLARE
  t      timestamp := p_starts AT TIME ZONE 'Europe/Istanbul';
  m0     integer := extract(hour FROM t)::int * 60 + extract(minute FROM t)::int;
  m1     integer := m0 + p_minutes;
  v_open integer := split_part(p_cfg ->> 'open', ':', 1)::int * 60 + split_part(p_cfg ->> 'open', ':', 2)::int;
  v_close integer := split_part(p_cfg ->> 'close', ':', 1)::int * 60 + split_part(p_cfg ->> 'close', ':', 2)::int;
  v_step integer := coalesce((p_cfg ->> 'step')::int, 30);
  b0 integer; b1 integer;
  v_day jsonb;   -- o güne özel saat
BEGIN
  IF jsonb_typeof(p_cfg -> 'special') = 'array' THEN
    SELECT e INTO v_day FROM jsonb_array_elements(p_cfg -> 'special') e WHERE e ->> 'date' = to_char(t, 'YYYY-MM-DD') LIMIT 1;
    IF v_day IS NOT NULL THEN
      v_open := split_part(v_day ->> 'open', ':', 1)::int * 60 + split_part(v_day ->> 'open', ':', 2)::int;
      v_close := split_part(v_day ->> 'close', ':', 1)::int * 60 + split_part(v_day ->> 'close', ':', 2)::int;
    END IF;
  END IF;
  IF extract(second FROM t) <> 0 OR (v_day IS NULL AND NOT (p_cfg -> 'days') @> to_jsonb(extract(isodow FROM t)::int)) THEN
    RETURN false;
  END IF;
  IF jsonb_typeof(p_cfg -> 'off') = 'array' AND (p_cfg -> 'off') ? to_char(t, 'YYYY-MM-DD') THEN
    RETURN false;
  END IF;
  IF m0 < v_open OR m1 > v_close OR (m0 - v_open) % v_step <> 0 THEN
    RETURN false;
  END IF;
  IF v_day IS NULL AND p_cfg ? 'break' AND jsonb_typeof(p_cfg -> 'break') = 'object' THEN
    b0 := split_part(p_cfg #>> '{break,from}', ':', 1)::int * 60 + split_part(p_cfg #>> '{break,from}', ':', 2)::int;
    b1 := split_part(p_cfg #>> '{break,to}', ':', 1)::int * 60 + split_part(p_cfg #>> '{break,to}', ':', 2)::int;
    IF m0 < b1 AND m1 > b0 THEN
      RETURN false;
    END IF;
  END IF;
  IF p_starts < now() + make_interval(mins => coalesce((p_cfg ->> 'min_notice')::int, 60))
     OR p_starts > now() + make_interval(days => coalesce((p_cfg ->> 'horizon_days')::int, 14)) THEN
    RETURN false;
  END IF;
  RETURN true;
END $$;

-- Seçilen hizmetlerin hepsi bu gün ve saatte veriliyor mu (services[].when).
CREATE OR REPLACE FUNCTION core.booking_svc_ok(p_cfg jsonb, p_names text[], p_starts timestamptz, p_minutes integer) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT NOT EXISTS (
    SELECT 1 FROM jsonb_array_elements(p_cfg -> 'services') e,
           LATERAL (SELECT p_starts AT TIME ZONE 'Europe/Istanbul' AS t) x,
           LATERAL (SELECT extract(hour FROM x.t)::int * 60 + extract(minute FROM x.t)::int AS m0, extract(isodow FROM x.t)::int AS dow) y
     WHERE e ->> 'name' = ANY (p_names) AND jsonb_typeof(e -> 'when') = 'object'
       AND ((jsonb_typeof(e #> '{when,days}') = 'array' AND NOT (e #> '{when,days}') @> to_jsonb(y.dow))
         OR (e #>> '{when,from}' IS NOT NULL AND y.m0 < extract(epoch FROM (e #>> '{when,from}')::time)::int / 60)
         OR (e #>> '{when,to}' IS NOT NULL AND y.m0 + p_minutes > extract(epoch FROM (e #>> '{when,to}')::time)::int / 60)))
$$;

-- Ek hizmet bu hizmetlerle alınabilir mi ("only" boşsa hepsiyle; seçenekli hizmette ana ad yeterli).
CREATE OR REPLACE FUNCTION core.booking_extra_ok(p_extra jsonb, p_names text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT jsonb_typeof(p_extra -> 'only') IS DISTINCT FROM 'array' OR jsonb_array_length(p_extra -> 'only') = 0
      OR EXISTS (SELECT 1 FROM unnest(p_names) n WHERE (p_extra -> 'only') ? n OR (p_extra -> 'only') ? split_part(n, ' · ', 1))
$$;

-- Bu saatin fiyat farkı (yüzde); uyan ilk satır.
CREATE OR REPLACE FUNCTION core.booking_rate(p_cfg jsonb, p_starts timestamptz) RETURNS integer
LANGUAGE sql STABLE AS $$
  SELECT coalesce((
    SELECT greatest(-90, least(200, (e ->> 'percent')::int))
      FROM jsonb_array_elements(CASE WHEN jsonb_typeof(p_cfg -> 'rates') = 'array' THEN p_cfg -> 'rates' ELSE '[]' END) WITH ORDINALITY r(e, i),
           LATERAL (SELECT p_starts AT TIME ZONE 'Europe/Istanbul' AS t) x
     WHERE (jsonb_typeof(e -> 'days') IS DISTINCT FROM 'array' OR jsonb_array_length(e -> 'days') = 0 OR (e -> 'days') @> to_jsonb(extract(isodow FROM x.t)::int))
       AND x.t::time >= (e ->> 'from')::time AND x.t::time < (e ->> 'to')::time
     ORDER BY i LIMIT 1), 0)
$$;

-- Bu randevu da yazılırsa yer aşılır mı? Aynı grup hizmetinin aynı saatteki kişileri tek seans sayılır (seats dolunca yenisi).
-- p_group: yazılacak randevu grup hizmetiyse adı. gap: iki randevu arası boşluk.
CREATE OR REPLACE FUNCTION core.booking_over(p_listing uuid, p_cfg jsonb, p_res text, p_from timestamptz, p_to timestamptz,
                                             p_skip uuid[], p_pending boolean, p_group text, p_party integer) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH g AS (SELECT e ->> 'name' AS n, (e ->> 'seats')::int AS k FROM jsonb_array_elements(coalesce(p_cfg -> 'services', '[]')) e
              WHERE coalesce((e ->> 'seats')::int, 1) > 1),
  c AS (SELECT make_interval(mins => coalesce((p_cfg ->> 'gap')::int, 0)) AS gap,
               CASE WHEN p_res IS NOT NULL THEN 1 ELSE greatest(1, least(20, coalesce((p_cfg ->> 'capacity')::int, 1))) END AS cap),
  x AS (SELECT b.starts_at AS s, b.party AS p, g.n, g.k
          FROM core.bookings b CROSS JOIN c LEFT JOIN g ON g.n = b.services -> 0 ->> 'name'
         WHERE b.listing_id = p_listing AND b.kind = 'slot' AND b.id <> ALL (array_remove(p_skip, NULL))
           AND (b.status = 'confirmed' OR (p_pending AND core.booking_holds(b)))
           AND (p_res IS NULL OR b.resource ->> 'key' = p_res)
           AND b.starts_at < p_to + c.gap AND b.ends_at > p_from - c.gap
        UNION ALL
        SELECT p_from, p_party, g.n, g.k FROM (SELECT 1) one LEFT JOIN g ON g.n = p_group)
  SELECT (SELECT count(*) FROM x WHERE n IS NULL)
       + coalesce((SELECT sum(ceil(t.p::numeric / t.k)) FROM (SELECT sum(p) AS p, max(k) AS k FROM x WHERE n IS NOT NULL GROUP BY n, s) t), 0)
       > (SELECT cap FROM c)
$$;

-- 104'teki imza (onay ve taşıma bunu çağırır): grup ve kişi sayısı, p_skip'in başındaki randevunun kendisinden.
CREATE OR REPLACE FUNCTION core.booking_full(p_listing uuid, p_cfg jsonb, p_res text, p_from timestamptz, p_to timestamptz,
                                             p_skip uuid[], p_pending boolean) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT core.booking_over(p_listing, p_cfg, p_res, p_from, p_to, p_skip, p_pending, b.services -> 0 ->> 'name', coalesce(b.party, 1))
    FROM (SELECT 1) one LEFT JOIN core.bookings b ON b.id = p_skip[1]
$$;

-- Müsaitlik için dolu aralıklar: 011'deki booking_busy + grup hizmetinin adı ve kişi sayısı. Kim aldığı dönmez.
CREATE OR REPLACE FUNCTION core.booking_busy_seats(p_listing uuid, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (starts_at timestamptz, ends_at timestamptz, resource text, item text, party integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT b.starts_at, b.ends_at, b.resource ->> 'key',
         (SELECT e ->> 'name' FROM jsonb_array_elements(l.attributes -> 'booking' -> 'services') e
           WHERE e ->> 'name' = b.services -> 0 ->> 'name' AND coalesce((e ->> 'seats')::int, 1) > 1 LIMIT 1), b.party
    FROM core.bookings b JOIN core.nodes l ON l.id = b.listing_id
   WHERE b.listing_id = p_listing AND l.visibility = 'public' AND l.status = 'active'
     AND core.booking_holds(b) AND b.starts_at < p_to AND b.ends_at > p_from AND p_to - p_from <= interval '200 days'
$$;

-- Randevunun tutarı: kampanyadan SONRA çalışır (ad sırası). Ek hizmete kampanya uygulanmaz; saat farkı, sonra kişi sayısı.
CREATE OR REPLACE FUNCTION core.booking_price() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  s     jsonb;
  v_out jsonb := '[]'::jsonb;
  v_pct numeric;
BEGIN
  FOR s IN SELECT e FROM jsonb_array_elements(NEW.services) WITH ORDINALITY x(e, i) ORDER BY i LOOP
    IF s -> 'extra' = 'true'::jsonb AND s ? 'promo' THEN
      s := (s || jsonb_build_object('price_try', s -> 'list_price_try')) - 'promo' - 'list_price_try';
    END IF;
    IF jsonb_typeof(s -> 'price_try') = 'number' THEN
      v_pct := (100 + coalesce((s ->> 'rate')::int, 0)) / 100.0;
      s := s || jsonb_build_object('price_try', (round((s ->> 'price_try')::int * v_pct) * NEW.party)::int);
      IF jsonb_typeof(s -> 'list_price_try') = 'number' THEN
        s := s || jsonb_build_object('list_price_try', (round((s ->> 'list_price_try')::int * v_pct) * NEW.party)::int);
      END IF;
    END IF;
    v_out := v_out || jsonb_build_array(s);
  END LOOP;
  NEW.services := v_out;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_zprice ON core.bookings;
CREATE TRIGGER bookings_zprice BEFORE INSERT ON core.bookings
  FOR EACH ROW WHEN (NEW.kind = 'slot') EXECUTE FUNCTION core.booking_price();

-- 104'teki istek + kişi sayısı, ek hizmetler, hizmete özel saat, saat farkı, tekrar (p_opts: {"party", "extras", "series"}).
DROP FUNCTION IF EXISTS core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text, uuid);
CREATE OR REPLACE FUNCTION core.request_booking(p_listing uuid, p_services jsonb, p_starts timestamptz,
                                                p_contact jsonb, p_intent uuid DEFAULT NULL,
                                                p_resource text DEFAULT NULL,
                                                p_moves uuid DEFAULT NULL,
                                                p_opts jsonb DEFAULT '{}')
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
  v_party   integer := 1;
  v_seats   integer;
  v_group   text;       -- grup hizmetinin adı (aynı saatteki kişiler aynı seansta)
  v_series  uuid;
  v_repeat  integer;
  v_rate    integer;
  v_extras  jsonb := '[]'::jsonb;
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

  -- Seçenekler (105): kişi sayısı, ek hizmetler, tekrarın kimliği
  IF jsonb_typeof(coalesce(p_opts, '{}')) <> 'object' OR coalesce(p_opts ->> 'party', '1') !~ '^[0-9]{1,2}$'
     OR (p_opts ? 'extras' AND (jsonb_typeof(p_opts -> 'extras') <> 'array' OR jsonb_array_length(p_opts -> 'extras') > 5)) THEN
    RAISE EXCEPTION 'gecersiz secenek' USING ERRCODE = '22023';
  END IF;
  v_party := coalesce((p_opts ->> 'party')::int, 1);
  v_series := (p_opts ->> 'series')::uuid;
  IF v_series IS NOT NULL THEN
    v_repeat := coalesce((v_cfg ->> 'repeat_max')::int, 0);
    IF (SELECT count(*) FROM core.bookings b WHERE b.series = v_series AND b.customer_id = v_me AND b.listing_id = l.id) >= v_repeat THEN
      RAISE EXCEPTION 'tekrar kapali' USING ERRCODE = '22023';
    END IF;
    v_cfg := v_cfg || jsonb_build_object('horizon_days', 190);   -- düzenli randevu sayfanın gün sınırını aşar, sayısı sınırlıdır
  END IF;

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
  -- Grup hizmeti tek başına alınır; kişi sayısı yalnız onda birden çok olur
  SELECT e ->> 'name', (e ->> 'seats')::int INTO v_group, v_seats FROM jsonb_array_elements(v_cfg -> 'services') e
   WHERE e ->> 'name' = ANY (v_names) AND coalesce((e ->> 'seats')::int, 1) > 1 LIMIT 1;
  IF v_group IS NOT NULL AND array_length(v_names, 1) > 1 THEN
    RAISE EXCEPTION 'grup hizmeti tek alinir' USING ERRCODE = '22023';
  END IF;
  IF v_party NOT BETWEEN 1 AND coalesce(v_seats, 1) THEN
    RAISE EXCEPTION 'kisi sayisi gecersiz' USING ERRCODE = '22023';
  END IF;
  -- Ek hizmetler: adı, fiyatı, süresi sayfadan
  FOR n IN SELECT DISTINCT x FROM jsonb_array_elements_text(coalesce(p_opts -> 'extras', '[]')) x LOOP
    SELECT e INTO s FROM jsonb_array_elements(coalesce(v_cfg -> 'extras', '[]')) e
     WHERE e ->> 'name' = n AND core.booking_extra_ok(e, v_names) LIMIT 1;
    IF s IS NULL THEN
      RAISE EXCEPTION 'ek hizmet bulunamadi: %', n USING ERRCODE = '22023';
    END IF;
    v_minutes := v_minutes + coalesce((s ->> 'minutes')::int, 0);
    v_extras := v_extras || jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
                  'name', s ->> 'name', 'minutes', coalesce((s ->> 'minutes')::int, 0), 'price_try', s -> 'price_try', 'extra', true)));
    s := NULL;
  END LOOP;
  IF v_minutes > 480 THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;
  v_ends := p_starts + make_interval(mins => v_minutes);

  -- Aynı kişi aynı sayfada en çok 2 bekleyen istek tutabilir (saat kapatma kötüye kullanımı)
  IF (SELECT count(*) FROM core.bookings b WHERE b.listing_id = l.id AND b.customer_id = v_me
        AND b.status = 'pending' AND b.hold_until > now() AND b.id IS DISTINCT FROM p_moves
        AND (v_series IS NULL OR b.series IS DISTINCT FROM v_series)) >= 2 THEN
    RAISE EXCEPTION 'bekleyen isteginiz var' USING ERRCODE = '54000';
  END IF;

  IF NOT core.booking_svc_ok(v_cfg, v_names, p_starts, v_minutes) THEN
    RAISE EXCEPTION 'bu saat randevuya acik degil' USING ERRCODE = '22023';
  END IF;

  IF jsonb_typeof(v_cfg -> 'resources') = 'array' AND jsonb_array_length(v_cfg -> 'resources') > 0 THEN
    -- Kaynaklı sayfa: istenen (ya da sıradaki) kaynak bu işi yapıyor, bu saatte çalışıyor ve boş olmalı.
    FOR v_res IN SELECT r FROM jsonb_array_elements(v_cfg -> 'resources') r
                  WHERE p_resource IS NULL OR r ->> 'key' = p_resource
                  -- aynı seansı başlamış olan önce: grup iki kişiye bölünmez
                  ORDER BY (v_group IS NOT NULL AND EXISTS (SELECT 1 FROM core.bookings b WHERE b.listing_id = l.id AND core.booking_holds(b)
                            AND b.starts_at = p_starts AND b.resource ->> 'key' = r ->> 'key' AND b.services -> 0 ->> 'name' = v_group)) DESC LOOP
      CONTINUE WHEN NOT core.booking_res_can(v_res, v_names)
                 OR NOT core.booking_slot_ok(core.booking_res_cfg(v_cfg, v_res), p_starts, v_minutes);
      v_any_ok := true;
      IF NOT core.booking_over(l.id, v_cfg, v_res ->> 'key', p_starts, v_ends, ARRAY[p_moves, v_old.moves], true, v_group, v_party) THEN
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
    IF core.booking_over(l.id, v_cfg, NULL, p_starts, v_ends, ARRAY[p_moves, v_old.moves], true, v_group, v_party) THEN
      RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
    END IF;
  END IF;

  -- Kişinin kendi fiyatı varsa hizmetin fiyatı odur (işletme yazar)
  IF jsonb_typeof(v_prices) = 'object' THEN
    SELECT jsonb_agg(CASE WHEN jsonb_typeof(v_prices -> (e ->> 'name')) = 'number'
                          THEN e || jsonb_build_object('price_try', v_prices -> (e ->> 'name')) ELSE e END ORDER BY i)
      INTO v_svc FROM jsonb_array_elements(v_svc) WITH ORDINALITY x(e, i);
  END IF;

  -- Saate göre fiyat farkı ve ek hizmetler (fiyatı booking_price tetikleyicisi, kampanyadan sonra hesaplar)
  v_rate := core.booking_rate(v_cfg, p_starts);
  IF v_rate <> 0 THEN
    SELECT jsonb_agg(CASE WHEN jsonb_typeof(e -> 'price_try') = 'number' THEN e || jsonb_build_object('rate', v_rate) ELSE e END ORDER BY i)
      INTO v_svc FROM jsonb_array_elements(v_svc) WITH ORDINALITY x(e, i);
  END IF;
  v_svc := v_svc || v_extras;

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
                             hold_until, contact, resource, auto, moves, party, series)
  VALUES (l.owner_id, l.id, v_me, p_intent, v_svc, p_starts, v_ends,
          least(p_starts, now() + interval '24 hours'),
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone',
                             'note', coalesce(p_contact ->> 'note', ''))
            || CASE WHEN v_ans = '[]'::jsonb THEN '{}'::jsonb ELSE jsonb_build_object('answers', v_ans) END, v_pick, coalesce(v_auto, false),
          CASE WHEN v_old.status = 'confirmed' THEN p_moves ELSE v_old.moves END,
          v_party, coalesce(v_series, v_old.series))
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

-- 104'teki elle randevu + kişi sayısı.
DROP FUNCTION IF EXISTS core.add_booking(uuid, jsonb, timestamptz, jsonb, text);
CREATE OR REPLACE FUNCTION core.add_booking(p_listing uuid, p_services jsonb, p_starts timestamptz, p_contact jsonb,
                                            p_resource text DEFAULT NULL, p_party integer DEFAULT 1) RETURNS uuid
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
  v_group   text;
  v_seats   integer;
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
  IF jsonb_array_length(p_services) = 1 THEN
    SELECT e ->> 'name', (e ->> 'seats')::int INTO v_group, v_seats FROM jsonb_array_elements(coalesce(v_cfg -> 'services', '[]')) e
     WHERE e ->> 'name' = p_services -> 0 ->> 'name' AND coalesce((e ->> 'seats')::int, 1) > 1 LIMIT 1;
  END IF;
  IF p_party NOT BETWEEN 1 AND coalesce(v_seats, 1) THEN
    RAISE EXCEPTION 'kisi sayisi gecersiz' USING ERRCODE = '22023';
  END IF;
  -- Ekipli sayfada saat kişiye yazılır: kimin takviminin dolduğu bilinmeden kayıt olmaz
  IF jsonb_typeof(v_cfg -> 'resources') = 'array' AND jsonb_array_length(v_cfg -> 'resources') > 0 THEN
    SELECT jsonb_build_object('key', e ->> 'key', 'name', left(e ->> 'name', 40)) INTO v_res
      FROM jsonb_array_elements(v_cfg -> 'resources') e WHERE e ->> 'key' = p_resource LIMIT 1;
    IF v_res IS NULL THEN
      RAISE EXCEPTION 'gecersiz kaynak' USING ERRCODE = '22023';
    END IF;
  END IF;
  IF core.booking_over(l.id, v_cfg, v_res ->> 'key', p_starts, p_starts + make_interval(mins => v_minutes), '{}', true, v_group, p_party) THEN
    RAISE EXCEPTION 'bu saat dolu' USING ERRCODE = '23P01';
  END IF;
  INSERT INTO core.bookings (owner_id, listing_id, services, starts_at, ends_at, status, hold_until, contact, resource, decided_at, party)
  VALUES (v_me, l.id, v_svc, p_starts, p_starts + make_interval(mins => v_minutes), 'confirmed', now(),
          jsonb_strip_nulls(jsonb_build_object('name', p_contact ->> 'name', 'phone', nullif(p_contact ->> 'phone', ''),
                                               'note', coalesce(p_contact ->> 'note', ''))), v_res, now(), p_party)
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- --- Kapora ---------------------------------------------------------------------------------------------
-- Onaylı randevunun kaporası: tutar sayfadaki kuraldan, hesap işin kaydından. Tutar randevunun bedelini aşmaz.
CREATE OR REPLACE FUNCTION core.booking_deposit(b core.bookings) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH d AS (SELECT n.attributes #> '{booking,deposit}' AS rule, i.constraints #> '{booking,deposit_account}' AS acc
               FROM core.nodes n JOIN core.intents i ON i.owner_id = n.owner_id AND i.constraints ->> 'listing_id' = n.id::text
              WHERE n.id = b.listing_id AND n.owner_id = b.owner_id AND i.constraints #>> '{booking,deposit_account,iban}' ~ '^TR[0-9]{24}$'
              ORDER BY i.updated_at DESC LIMIT 1),
  t AS (SELECT CASE WHEN bool_and(jsonb_typeof(e -> 'price_try') = 'number') THEN sum((e ->> 'price_try')::int) END AS total
          FROM jsonb_array_elements(b.services) e),
  a AS (SELECT d.acc, CASE d.rule ->> 'kind' WHEN 'percent' THEN ceil(t.total * (d.rule ->> 'value')::numeric / 100)::int
                                             WHEN 'try' THEN least((d.rule ->> 'value')::int, coalesce(t.total, (d.rule ->> 'value')::int)) END AS amount FROM d, t)
  SELECT jsonb_build_object('amount_try', a.amount, 'iban', a.acc ->> 'iban', 'holder', a.acc ->> 'holder') FROM a WHERE a.amount > 0
$$;
-- Saat değişikliğinde ödenmiş kapora yeni saate geçer.
CREATE OR REPLACE FUNCTION core.booking_deposit_fill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  NEW.deposit := coalesce((SELECT o.deposit FROM core.bookings o WHERE o.id = NEW.moves AND o.deposit ? 'paid_at'), core.booking_deposit(NEW));
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_deposit ON core.bookings;
CREATE TRIGGER bookings_deposit BEFORE UPDATE OF status ON core.bookings
  FOR EACH ROW WHEN (NEW.status = 'confirmed' AND OLD.status = 'pending' AND NEW.kind = 'slot' AND NEW.customer_id IS NOT NULL)
  EXECUTE FUNCTION core.booking_deposit_fill();

-- Sahip hesabını değiştirince: gelecekteki, kaporası gelmemiş onaylı randevular yeni hesabı gösterir. Tutar randevu
-- onaylanırken söylenen tutardır, sonradan değişmez; kapora kapatılırsa kalkar.
CREATE OR REPLACE FUNCTION core.booking_deposit_sync(p_listing uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.bookings b SET deposit = CASE WHEN m.d IS NOT NULL THEN m.d || jsonb_build_object('amount_try', b.deposit -> 'amount_try') END
    FROM (SELECT x.id, core.booking_deposit(x) AS d FROM core.bookings x
           WHERE x.listing_id = p_listing AND x.owner_id = core.current_owner() AND x.status = 'confirmed' AND x.starts_at > now()
             AND x.deposit IS NOT NULL AND NOT x.deposit ? 'paid_at') m
   WHERE b.id = m.id
$$;

-- Parayı alan işaretler: yalnız işletme. Platform ödemeyi görmez, doğrulamaz.
CREATE OR REPLACE FUNCTION core.deposit_paid(p_booking uuid, p_paid boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  b core.bookings%ROWTYPE;
BEGIN
  SELECT * INTO b FROM core.bookings WHERE id = p_booking AND owner_id = core.current_owner() FOR UPDATE;
  IF NOT FOUND OR b.deposit IS NULL THEN
    RAISE EXCEPTION 'randevu bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF b.status <> 'confirmed' THEN
    RAISE EXCEPTION 'randevu bu durumda degistirilemez' USING ERRCODE = '22023';
  END IF;
  IF p_paid = (b.deposit ? 'paid_at') THEN
    RETURN;
  END IF;
  UPDATE core.bookings SET deposit = CASE WHEN p_paid THEN b.deposit || jsonb_build_object('paid_at', now()) ELSE b.deposit - 'paid_at' END WHERE id = b.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (b.customer_id, 'user', b.owner_id, 'platform', 'inbound', 'booking_deposit',
          jsonb_build_object('booking_id', b.id, 'starts_at', b.starts_at, 'paid', p_paid));
END $$;

-- --- Bekleme listesi ------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.booking_waits (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id  uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  services    text[] NOT NULL CHECK (cardinality(services) BETWEEN 1 AND 5),
  party       integer NOT NULL DEFAULT 1 CHECK (party BETWEEN 1 AND 50),
  day         date NOT NULL,
  resource    text CHECK (resource ~ '^[a-z0-9_]{1,40}$'),
  contact     jsonb NOT NULL CHECK (jsonb_typeof(contact) = 'object' AND pg_column_size(contact) < 1024),
  created_at  timestamptz NOT NULL DEFAULT now(),
  closed_at   timestamptz
);
CREATE INDEX IF NOT EXISTS booking_waits_listing_idx ON core.booking_waits (listing_id, day) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS booking_waits_customer_idx ON core.booking_waits (customer_id, day) WHERE closed_at IS NULL;
ALTER TABLE core.booking_waits ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.booking_waits FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS booking_waits_select ON core.booking_waits;
CREATE POLICY booking_waits_select ON core.booking_waits FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()) OR customer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.booking_waits TO n3_app, n3_worker;

CREATE OR REPLACE FUNCTION core.join_wait(p_listing uuid, p_services text[], p_day date, p_contact jsonb,
                                          p_resource text DEFAULT NULL, p_party integer DEFAULT 1) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  l       core.nodes%ROWTYPE;
  v_cfg   jsonb;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_id    uuid;
BEGIN
  SELECT * INTO l FROM core.nodes
   WHERE id = p_listing AND kind = 'listing' AND visibility = 'public' AND status = 'active'
     AND jsonb_typeof(attributes -> 'booking') = 'object' AND (attributes ->> 'expires_at')::timestamptz > now() FOR UPDATE;
  IF NOT FOUND OR v_me IS NULL OR l.owner_id = v_me THEN
    RAISE EXCEPTION 'randevu sayfasi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_cfg := l.attributes -> 'booking';
  IF v_cfg -> 'waitlist' IS DISTINCT FROM 'true'::jsonb THEN
    RAISE EXCEPTION 'bekleme listesi kapali' USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_contact) IS DISTINCT FROM 'object' OR coalesce(p_contact ->> 'phone', '') !~ '^\+905[0-9]{9}$'
     OR length(coalesce(p_contact ->> 'name', '')) NOT BETWEEN 2 AND 60 OR core.has_hidden_chars(p_contact::text) THEN
    RAISE EXCEPTION 'gecersiz iletisim' USING ERRCODE = '22023';
  END IF;
  IF p_day IS NULL OR p_day < v_today OR p_day > v_today + coalesce((v_cfg ->> 'horizon_days')::int, 14)
     OR coalesce(cardinality(p_services), 0) NOT BETWEEN 1 AND 5
     OR EXISTS (SELECT 1 FROM unnest(p_services) n WHERE NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_cfg -> 'services') e WHERE e ->> 'name' = n))
     OR (p_resource IS NOT NULL AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(v_cfg -> 'resources', '[]')) e WHERE e ->> 'key' = p_resource)) THEN
    RAISE EXCEPTION 'gecersiz hizmet' USING ERRCODE = '22023';
  END IF;
  -- Geçmiş ve kapanmış kayıtlar bir ay sonra silinir (numara gereksiz yere durmaz)
  DELETE FROM core.booking_waits WHERE listing_id = l.id AND (day < v_today - 30 OR closed_at < now() - interval '30 days');
  UPDATE core.booking_waits SET services = p_services, party = p_party, resource = p_resource,
         contact = jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone')
   WHERE listing_id = l.id AND customer_id = v_me AND day = p_day AND closed_at IS NULL RETURNING id INTO v_id;
  IF v_id IS NOT NULL THEN
    RETURN v_id;
  END IF;
  IF (SELECT count(*) FROM core.booking_waits WHERE listing_id = l.id AND customer_id = v_me AND closed_at IS NULL AND day >= v_today) >= 3 THEN
    RAISE EXCEPTION 'bekleme siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.booking_waits (owner_id, listing_id, customer_id, services, party, day, resource, contact)
  VALUES (l.owner_id, l.id, v_me, p_services, p_party, p_day, p_resource,
          jsonb_build_object('name', p_contact ->> 'name', 'phone', p_contact ->> 'phone')) RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Müşteri vazgeçer ya da işletme listeden çıkarır.
CREATE OR REPLACE FUNCTION core.leave_wait(p_id uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH u AS (UPDATE core.booking_waits SET closed_at = now()
              WHERE id = p_id AND closed_at IS NULL AND core.current_owner() IN (owner_id, customer_id) RETURNING 1)
  SELECT EXISTS (SELECT 1 FROM u)
$$;

-- Randevuyu alan kişinin o günkü bekleme kaydı kapanır.
CREATE OR REPLACE FUNCTION core.booking_wait_done() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.booking_waits SET closed_at = now() WHERE listing_id = NEW.listing_id AND customer_id = NEW.customer_id AND closed_at IS NULL
     AND day = (NEW.starts_at AT TIME ZONE 'Europe/Istanbul')::date;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS bookings_wait_done ON core.bookings;
CREATE TRIGGER bookings_wait_done AFTER INSERT ON core.bookings
  FOR EACH ROW WHEN (NEW.customer_id IS NOT NULL AND NEW.kind = 'slot') EXECUTE FUNCTION core.booking_wait_done();

-- Sayfa el değiştirince ya da misafir hesabına geçince (008: merged_into) bekleme kaydı da gider.
CREATE OR REPLACE FUNCTION core.booking_waits_follow() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  IF NEW.kind = 'listing' THEN
    UPDATE core.booking_waits SET owner_id = NEW.owner_id WHERE listing_id = NEW.id;
  ELSE
    UPDATE core.booking_waits SET customer_id = (NEW.attributes ->> 'merged_into')::uuid WHERE customer_id = NEW.id;
  END IF;
  DELETE FROM core.booking_waits WHERE owner_id = customer_id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS nodes_waits_owner ON core.nodes;
CREATE TRIGGER nodes_waits_owner AFTER UPDATE OF owner_id ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'listing' AND OLD.owner_id IS DISTINCT FROM NEW.owner_id) EXECUTE FUNCTION core.booking_waits_follow();
DROP TRIGGER IF EXISTS nodes_waits_merge ON core.nodes;
CREATE TRIGGER nodes_waits_merge AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.attributes ? 'merged_into' AND NOT OLD.attributes ? 'merged_into') EXECUTE FUNCTION core.booking_waits_follow();

REVOKE ALL ON FUNCTION core.booking_over(uuid, jsonb, text, timestamptz, timestamptz, uuid[], boolean, text, integer),
  core.booking_full(uuid, jsonb, text, timestamptz, timestamptz, uuid[], boolean), core.booking_busy_seats(uuid, timestamptz, timestamptz),
  core.booking_price(), core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text, uuid, jsonb),
  core.add_booking(uuid, jsonb, timestamptz, jsonb, text, integer), core.join_wait(uuid, text[], date, jsonb, text, integer), core.leave_wait(uuid),
  core.booking_wait_done(), core.booking_waits_follow(), core.booking_deposit(core.bookings), core.booking_deposit_fill(),
  core.booking_deposit_sync(uuid), core.deposit_paid(uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.booking_busy_seats(uuid, timestamptz, timestamptz), core.request_booking(uuid, jsonb, timestamptz, jsonb, uuid, text, uuid, jsonb),
  core.add_booking(uuid, jsonb, timestamptz, jsonb, text, integer), core.join_wait(uuid, text[], date, jsonb, text, integer), core.leave_wait(uuid),
  core.booking_deposit_sync(uuid), core.deposit_paid(uuid, boolean) TO n3_app;
COMMIT;
