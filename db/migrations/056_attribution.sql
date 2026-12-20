-- =============================================================================
-- 056 — Kaynak takibi ve sonuç onayı (Anayasa 7.10 v1.9, 17.8, 17.9).
--
-- Üç şey ekler; hiçbiri belli bir sektöre ya da işlem türüne bağlı değildir:
--
--   1. Kaynak (atıf). Kişinin nereden geldiği: platformun reklamı (kampanya kodu n3c), platformun kendi
--      kampanyası, işletmenin kendi linki, dış bağlantı (utm / tanınan site), platform içi akış, doğrudan.
--      Uygulama, imzalı kaynak çerezinden okuduğu dokunuşu işlem başında `SET LOCAL app.touch` ile verir
--      (yalnız ziyaretçi izin verdiyse). Çekirdek kampanyayı veritabanından yeniden denetler; ücret doğurabilecek
--      tek sınıf `platform_ad`'dir ve yalnız platformun verdiği, o işletmeye ait, etkin bir kampanya kodundan çıkar.
--      utm değerleri herkesçe yazılabildiği için yalnız ölçümdür. Kişisel veri içermeyen günlük iniş sayacı
--      (core.touch_daily) ve kişi başına ilk dokunuş (core.acquisitions) reklam testinin hunisini besler.
--
--   2. Genel sonuç kaydı (core.results). Her işlem (randevu, kiralama, sipariş; yenileri yalnız
--      core.result_open / core.result_void çağırır) tek bir sonuç kaydı açar: sağlayıcı, müşteri, son dokunuş,
--      müşterinin bu sağlayıcı için yeni olup olmadığı, işlemin değeri (sağlayıcının kendi fiyatlarıyla) ve içeriği
--      (tür, usta/uzman, kalemler). Gelir-gider defterindeki cash_outcome_put deseniyle aynıdır.
--
--   3. Sonuç onayı (core.result_attest). İşlem zamanı gelince iki taraf ayrı ayrı "oldu / olmadı" der.
--      Kural (7.10, 20 Aralık 2026 kararı): iki tarafın onayı, ya da bir tarafın beyanı + karşı tarafın
--      hatırlatmaya rağmen süre içinde itiraz etmemesi. Sağlayıcı "olmadı", müşteri "oldu" derse çelişki:
--      yönetici gerekçeli karar verir, 14 günde karar çıkmazsa doğrulanmamış sayılır. Sağlayıcı "oldu ama eski
--      müşterim" diyebilir (tanıtım ücreti doğmaz). Cevaplar yalnız eklenir; her taraf yalnız kendi cevabını görür.
--      Kesin sonuç core.result_finalize'da yazılır; tanıtım ücretinin spend/release bağlantısı (057) oraya eklenir.
--
-- Yeni müşteri: sağlayıcıyla daha önce hiçbir sonucu olmamış kişi. Hesap kimliği ya da telefon numarasıyla
-- bakılır (onaylı ve saati geçmiş eski randevu, teslim edilmiş eski sipariş, iş emri, müşteri defterinde not,
-- doğrulanmış sonuç); işletmenin ekip üyesi yeni sayılmaz. Telefon eşlemesi yalnız "yeni değil" sonucunu
-- doğurabilir, hiçbir zaman ücret doğurmaz.
--
-- Çalıştırma (depo klasöründen, 052'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/054_attribution.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 1. Kampanyalar
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.campaigns (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  code         text NOT NULL UNIQUE CHECK (code ~ '^[a-z0-9]{6,16}$'),
  sponsor_id   uuid REFERENCES core.nodes(id) ON DELETE CASCADE,       -- NULL: platformun kendi kampanyası
  listing_id   uuid,                                                   -- NULL: sponsorun bütün sayfaları
  channel      text NOT NULL CHECK (channel IN ('instagram', 'facebook', 'google', 'youtube', 'tiktok', 'other')),
  label        text NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
  window_days  integer NOT NULL DEFAULT 7 CHECK (window_days BETWEEN 1 AND 30),
  starts_at    timestamptz NOT NULL DEFAULT now(),
  ends_at      timestamptz,
  status       text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'paused', 'ended')),
  accepted_at  timestamptz,                                            -- sponsorun şart onayı (L3)
  spend_kurus  bigint NOT NULL DEFAULT 0 CHECK (spend_kurus BETWEEN 0 AND 100000000000),   -- yöneticinin girdiği
  created_by   uuid,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at IS NULL OR ends_at > starts_at),
  CHECK (sponsor_id IS NOT NULL OR listing_id IS NULL),
  CHECK (sponsor_id IS NULL OR status = 'draft' OR accepted_at IS NOT NULL),
  FOREIGN KEY (listing_id, sponsor_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS campaigns_sponsor_idx ON core.campaigns (sponsor_id, created_at DESC) WHERE sponsor_id IS NOT NULL;
DROP TRIGGER IF EXISTS campaigns_touch ON core.campaigns;
CREATE TRIGGER campaigns_touch BEFORE UPDATE ON core.campaigns FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.campaigns ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.campaigns FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS campaigns_select ON core.campaigns;
CREATE POLICY campaigns_select ON core.campaigns FOR SELECT TO n3_app, n3_worker
  USING (sponsor_id = (SELECT core.current_owner()));
GRANT SELECT ON core.campaigns TO n3_app, n3_worker;

-- ---------------------------------------------------------------------------
-- 2. Dokunuş: uygulamanın verdiği (imzası doğrulanmış) çerez içeriğini çekirdeğin sınıfına çevirir.
--    Girdi biçimi (kısa anahtarlar, hepsi isteğe bağlı):
--      {"c": kampanya kodu, "k": "p" (işletmenin kendi paylaş linki), "s","m","n","t": utm source/medium/
--       campaign/content, "x": tıklama kimliği türü (g|f|t), "r": tanınan gelen site, "a": iniş anı (epoch sn)}
--    Çıktı: {"cls", "campaign_id"?, "channel"?, "utm"?, "click"?, "at"?, "stale"?}
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.touch_clean(p_v text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT NULLIF(left(regexp_replace(lower(coalesce(p_v, '')), '[^a-z0-9._-]', '', 'g'), 40), '')
$$;

-- Uygulamanın verdiği dokunuş (geçersizse NULL; hiçbir zaman hata vermez).
CREATE OR REPLACE FUNCTION core.touch_input() RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v text := current_setting('app.touch', true);
  j jsonb;
BEGIN
  IF v IS NULL OR v = '' OR length(v) > 1024 THEN
    RETURN NULL;
  END IF;
  BEGIN
    j := v::jsonb;
  EXCEPTION WHEN others THEN
    RETURN NULL;
  END;
  IF jsonb_typeof(j) IS DISTINCT FROM 'object' THEN
    RETURN NULL;
  END IF;
  RETURN j;
END $$;

CREATE OR REPLACE FUNCTION core.touch_resolve(p_touch jsonb, p_provider uuid, p_listing uuid, p_internal boolean DEFAULT false)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_at    timestamptz;
  v_code  text := CASE WHEN coalesce(p_touch ->> 'c', '') ~ '^[a-z0-9]{6,16}$' THEN p_touch ->> 'c' END;
  v_utm   jsonb;
  v_click text := CASE WHEN p_touch ->> 'x' IN ('g', 'f', 't') THEN p_touch ->> 'x' END;
  v_ref   text := CASE WHEN p_touch ->> 'r' IN ('instagram', 'facebook', 'google', 'youtube', 'tiktok', 'other')
                       THEN p_touch ->> 'r' END;
  c       core.campaigns%ROWTYPE;
  v_cls   text;
  v_stale boolean := false;
BEGIN
  IF p_touch IS NOT NULL AND jsonb_typeof(p_touch -> 'a') = 'number' THEN
    v_at := to_timestamp((p_touch ->> 'a')::numeric);
    IF v_at > now() + interval '5 minutes' OR v_at < now() - interval '60 days' THEN
      v_at := NULL;
    END IF;
  END IF;
  v_utm := jsonb_strip_nulls(jsonb_build_object(
             'source', core.touch_clean(p_touch ->> 's'), 'medium', core.touch_clean(p_touch ->> 'm'),
             'campaign', core.touch_clean(p_touch ->> 'n'), 'content', core.touch_clean(p_touch ->> 't')));
  IF v_utm = '{}'::jsonb THEN
    v_utm := NULL;
  END IF;

  IF v_code IS NOT NULL AND v_at IS NOT NULL THEN
    SELECT * INTO c FROM core.campaigns WHERE code = v_code;
  END IF;
  IF c.id IS NOT NULL THEN
    IF c.sponsor_id IS NULL THEN
      v_cls := 'platform_own';
    ELSIF c.sponsor_id = p_provider AND (c.listing_id IS NULL OR c.listing_id = p_listing)
          AND c.status IN ('active', 'ended') AND c.accepted_at IS NOT NULL AND c.accepted_at <= v_at
          AND c.starts_at <= v_at AND (c.ends_at IS NULL OR v_at < c.ends_at)
          AND v_at >= now() - make_interval(days => c.window_days) THEN
      v_cls := 'platform_ad';
    ELSE
      v_cls := 'external';     -- başka işletmenin reklamı ya da pencere dışı / etkin olmayan kampanya
      v_stale := c.sponsor_id = p_provider;
    END IF;
  ELSIF p_internal THEN
    v_cls := 'internal';
  ELSIF p_touch ->> 'k' = 'p' THEN
    v_cls := 'owner_link';
  ELSIF v_utm IS NOT NULL OR v_click IS NOT NULL OR v_ref IS NOT NULL THEN
    v_cls := 'external';
  ELSE
    v_cls := 'direct';
  END IF;
  RETURN jsonb_strip_nulls(jsonb_build_object(
    'cls', v_cls, 'campaign_id', c.id, 'channel', coalesce(c.channel, v_ref, v_utm ->> 'source'),
    'utm', v_utm, 'click', v_click, 'at', v_at, 'stale', CASE WHEN v_stale THEN true END));
END $$;

-- Günlük iniş sayacı: kişisel veri yok. Günde en çok 5.000 farklı satır; fazlası "diğer" satırına yazılır.
CREATE TABLE IF NOT EXISTS core.touch_daily (
  day          date NOT NULL,
  key          text NOT NULL CHECK (length(key) <= 200),
  campaign_id  uuid REFERENCES core.campaigns(id) ON DELETE SET NULL,
  cls          text NOT NULL,
  utm_source   text,
  utm_campaign text,
  landings     integer NOT NULL DEFAULT 0 CHECK (landings >= 0),
  PRIMARY KEY (day, key)
);
ALTER TABLE core.touch_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.touch_daily FORCE ROW LEVEL SECURITY;   -- politika yok: yalnız fonksiyonlarla

CREATE OR REPLACE FUNCTION core.touch_count(p_touch jsonb) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_code text := CASE WHEN coalesce(p_touch ->> 'c', '') ~ '^[a-z0-9]{6,16}$' THEN p_touch ->> 'c' END;
  v_cid  uuid;
  v_cls  text;
  v_src  text := core.touch_clean(p_touch ->> 's');
  v_cmp  text := core.touch_clean(p_touch ->> 'n');
  v_day  date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
  v_key  text;
BEGIN
  IF p_touch IS NULL OR jsonb_typeof(p_touch) <> 'object' THEN
    RETURN;
  END IF;
  IF v_code IS NOT NULL THEN
    SELECT id, CASE WHEN sponsor_id IS NULL THEN 'platform_own' ELSE 'platform_ad' END INTO v_cid, v_cls
      FROM core.campaigns WHERE code = v_code;
  END IF;
  v_cls := coalesce(v_cls, CASE WHEN p_touch ->> 'k' = 'p' THEN 'owner_link' ELSE 'external' END);
  IF v_cid IS NOT NULL THEN
    v_src := NULL; v_cmp := NULL;
  END IF;
  v_key := concat_ws('|', v_cls, v_cid::text, v_src, v_cmp);
  IF NOT EXISTS (SELECT 1 FROM core.touch_daily WHERE day = v_day AND key = v_key)
     AND (SELECT count(*) FROM core.touch_daily WHERE day = v_day) >= 5000 THEN
    v_key := 'other'; v_cid := NULL; v_cls := 'other'; v_src := NULL; v_cmp := NULL;
  END IF;
  INSERT INTO core.touch_daily (day, key, campaign_id, cls, utm_source, utm_campaign, landings)
  VALUES (v_day, v_key, v_cid, v_cls, v_src, v_cmp, 1)
  ON CONFLICT (day, key) DO UPDATE SET landings = core.touch_daily.landings + 1;
END $$;

-- ---------------------------------------------------------------------------
-- 3. Kazanım: kişi başına ilk dokunuş, misafir oturumu ve kayıt (telefon doğrulama) zamanı.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.acquisitions (
  person_id     uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  first_touch   jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(first_touch) = 'object' AND pg_column_size(first_touch) < 2048),
  guest_at      timestamptz,
  registered_at timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS acquisitions_guest_idx ON core.acquisitions (guest_at);
CREATE INDEX IF NOT EXISTS acquisitions_reg_idx ON core.acquisitions (registered_at) WHERE registered_at IS NOT NULL;
ALTER TABLE core.acquisitions ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.acquisitions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS acquisitions_select ON core.acquisitions;
CREATE POLICY acquisitions_select ON core.acquisitions FOR SELECT TO n3_app
  USING (person_id = (SELECT core.current_owner()));
GRANT SELECT ON core.acquisitions TO n3_app;

-- Oturumdaki kişi için kazanım adımı ('guest' | 'registered'). İlk dokunuş yalnız ilk kez yazılır.
CREATE OR REPLACE FUNCTION core.acquisition_note(p_stage text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_touch jsonb := core.touch_resolve(core.touch_input(), NULL, NULL);
BEGIN
  IF v_me IS NULL OR p_stage NOT IN ('guest', 'registered') THEN
    RETURN;
  END IF;
  INSERT INTO core.acquisitions (person_id, first_touch, guest_at, registered_at)
  VALUES (v_me, v_touch, CASE WHEN p_stage = 'guest' THEN now() END, CASE WHEN p_stage = 'registered' THEN now() END)
  ON CONFLICT (person_id) DO UPDATE
    SET first_touch   = CASE WHEN core.acquisitions.first_touch ->> 'cls' IN ('direct') OR core.acquisitions.first_touch = '{}'
                             THEN EXCLUDED.first_touch ELSE core.acquisitions.first_touch END,
        guest_at      = coalesce(core.acquisitions.guest_at, EXCLUDED.guest_at),
        registered_at = coalesce(core.acquisitions.registered_at, EXCLUDED.registered_at);
END $$;

-- Kişinin isteğiyle (tüm sohbet geçmişini silme): ilk dokunuş unutulur, zamanlar kalır (toplam sayım için).
CREATE OR REPLACE FUNCTION core.acquisition_forget() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.acquisitions SET first_touch = '{}'::jsonb WHERE person_id = core.current_owner();
$$;

-- ---------------------------------------------------------------------------
-- 4. Sonuç kaydı
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.results (
  id               uuid PRIMARY KEY DEFAULT uuidv7(),
  source           text NOT NULL CHECK (source ~ '^[a-z][a-z_]{0,29}$'),
  ref_id           uuid NOT NULL,
  provider_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  customer_id      uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id       uuid NOT NULL,
  perm             text NOT NULL DEFAULT 'booking.write' CHECK (perm ~ '^[a-z_]{1,20}\.write$'),   -- ekip üyesi izni
  contact_phone    text CHECK (contact_phone IS NULL OR contact_phone ~ '^\+[1-9][0-9]{7,14}$'),
  touch            jsonb NOT NULL DEFAULT '{"cls":"direct"}' CHECK (jsonb_typeof(touch) = 'object' AND pg_column_size(touch) < 2048),
  new_customer     boolean NOT NULL,
  value_kurus      bigint CHECK (value_kurus IS NULL OR value_kurus BETWEEN 0 AND 1000000000),
  content          jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(content) = 'object' AND pg_column_size(content) < 4096),
  armed_at         timestamptz,                    -- işlem onaylandı (randevu onayı, sipariş kabulü)
  opens_at         timestamptz,                    -- cevaplar bu andan sonra
  ends_at          timestamptz,                    -- hizmetin bittiği an (müşteri hatırlatması buna göre)
  due_at           timestamptz,                    -- cevap süresinin sonu
  dispute_until    timestamptz,
  provider_nudges  smallint NOT NULL DEFAULT 0,
  customer_nudges  smallint NOT NULL DEFAULT 0,
  provider_nudged_at timestamptz,
  customer_nudged_at timestamptz,
  state            text NOT NULL DEFAULT 'open'
                   CHECK (state IN ('open', 'disputed', 'confirmed', 'disputed_weak', 'no_show', 'unconfirmed', 'void')),
  verdict          text CHECK (verdict IS NULL OR verdict IN ('both', 'silent_customer', 'silent_provider', 'known',
                                                                'admin', 'answers', 'timeout', 'dispute_timeout', 'void')),
  known            boolean NOT NULL DEFAULT false,  -- sağlayıcı "eski müşterim" dedi
  decided_by       uuid,                            -- yönetici kararı
  decided_reason   text CHECK (decided_reason IS NULL OR length(decided_reason) BETWEEN 3 AND 300),
  settled_at       timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source, ref_id),
  CHECK (customer_id <> provider_id),
  CHECK ((state IN ('open', 'disputed')) = (settled_at IS NULL)),
  -- ertelenebilir: misafir birleşmesi (008) ve kuruma taşıma (040) sahibi işlem içinde değiştirir
  FOREIGN KEY (listing_id, provider_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
    DEFERRABLE INITIALLY IMMEDIATE
);
CREATE INDEX IF NOT EXISTS results_provider_idx ON core.results (provider_id, created_at DESC);
CREATE INDEX IF NOT EXISTS results_customer_idx ON core.results (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS results_known_idx ON core.results (provider_id, customer_id) WHERE state = 'confirmed';
CREATE INDEX IF NOT EXISTS results_known_phone_idx ON core.results (provider_id, contact_phone)
  WHERE state = 'confirmed' AND contact_phone IS NOT NULL;
CREATE INDEX IF NOT EXISTS results_open_idx ON core.results (due_at) WHERE state IN ('open', 'disputed');
CREATE INDEX IF NOT EXISTS results_created_idx ON core.results (created_at);
DROP TRIGGER IF EXISTS results_touch ON core.results;
CREATE TRIGGER results_touch BEFORE UPDATE ON core.results FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.results ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.results FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS results_select ON core.results;
CREATE POLICY results_select ON core.results FOR SELECT TO n3_app, n3_worker
  USING (provider_id = (SELECT core.current_owner()) OR customer_id = (SELECT core.current_owner()));
GRANT SELECT ON core.results TO n3_app, n3_worker;

-- Cevaplar: yalnız eklenir. Her taraf yalnız kendi cevabını görür (karşı tarafın cevabı onu etkilemesin).
CREATE TABLE IF NOT EXISTS core.result_attest (
  id         uuid PRIMARY KEY DEFAULT uuidv7(),
  seq        bigint GENERATED ALWAYS AS IDENTITY,   -- sira: ayni islemde birden cok cevap olsa da son cevap kesin
  result_id  uuid NOT NULL REFERENCES core.results(id) ON DELETE CASCADE,
  party      text NOT NULL CHECK (party IN ('provider', 'customer')),
  answer     text NOT NULL CHECK (answer IN ('done', 'done_known', 'not_done', 'not_served', 'withdrawn')),
  actor_id   uuid,                          -- kim dokundu (sahip, ekip üyesi, müşteri; sistem için NULL)
  via        text NOT NULL DEFAULT 'app' CHECK (via IN ('app', 'member', 'system')),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (party = 'provider' OR answer NOT IN ('done_known')),
  CHECK (party = 'customer' OR answer NOT IN ('not_served'))
);
CREATE INDEX IF NOT EXISTS result_attest_idx ON core.result_attest (result_id, party, seq DESC);
DROP TRIGGER IF EXISTS result_attest_append_only ON core.result_attest;
CREATE TRIGGER result_attest_append_only BEFORE UPDATE ON core.result_attest   -- silme yalnız kayıt silinince (cascade)
  FOR EACH ROW EXECUTE FUNCTION core.forbid_any_mutation();
ALTER TABLE core.result_attest ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.result_attest FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS result_attest_select ON core.result_attest;
CREATE POLICY result_attest_select ON core.result_attest FOR SELECT TO n3_app, n3_worker
  USING (EXISTS (SELECT 1 FROM core.results r WHERE r.id = result_id
                   AND ((party = 'provider' AND r.provider_id = (SELECT core.current_owner()))
                     OR (party = 'customer' AND r.customer_id = (SELECT core.current_owner())))));
GRANT SELECT ON core.result_attest TO n3_app, n3_worker;

-- Bir tarafın geçerli cevabı (son satır; geri alındıysa NULL).
CREATE OR REPLACE FUNCTION core.result_answer(p_result uuid, p_party text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT NULLIF((SELECT answer FROM core.result_attest
                  WHERE result_id = p_result AND party = p_party ORDER BY seq DESC LIMIT 1), 'withdrawn')
$$;

-- Telefon eşlemesi için dizinler (randevu ve sipariş iletişimi, iş emri müşterisi).
CREATE INDEX IF NOT EXISTS bookings_owner_phone_idx ON core.bookings (owner_id, (contact ->> 'phone'));
CREATE INDEX IF NOT EXISTS shop_orders_owner_phone_idx ON core.shop_orders (owner_id, (contact ->> 'phone'));
CREATE INDEX IF NOT EXISTS work_orders_owner_phone_idx ON core.work_orders (owner_id, customer_phone)
  WHERE customer_phone IS NOT NULL;

-- Bu kişi bu sağlayıcı için tanıdık mı (daha önce sonuç yaşamış, ekip üyesi ya da defterinde kayıtlı)?
CREATE OR REPLACE FUNCTION core.result_known(p_provider uuid, p_customer uuid, p_phone text, p_self uuid DEFAULT NULL)
RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT
    EXISTS (SELECT 1 FROM core.results r
             WHERE r.provider_id = p_provider AND r.state = 'confirmed' AND r.id IS DISTINCT FROM p_self
               AND (r.customer_id = p_customer OR (p_phone IS NOT NULL AND r.contact_phone = p_phone)))
    -- Sonuç kaydından önceki (eski) işlemler: onaylı ve saati geçmiş randevu, teslim edilmiş sipariş
    OR EXISTS (SELECT 1 FROM core.bookings b
                WHERE b.owner_id = p_provider AND b.status = 'confirmed' AND b.ends_at < now()
                  AND (b.customer_id = p_customer OR (p_phone IS NOT NULL AND b.contact ->> 'phone' = p_phone))
                  AND NOT EXISTS (SELECT 1 FROM core.results x WHERE x.source IN ('booking', 'rental') AND x.ref_id = b.id))
    OR EXISTS (SELECT 1 FROM core.shop_orders o
                WHERE o.owner_id = p_provider AND o.status = 'fulfilled'
                  AND (o.customer_id = p_customer OR (p_phone IS NOT NULL AND o.contact ->> 'phone' = p_phone))
                  AND NOT EXISTS (SELECT 1 FROM core.results x WHERE x.source = 'order' AND x.ref_id = o.id))
    OR (p_phone IS NOT NULL AND EXISTS (SELECT 1 FROM core.work_orders w
                WHERE w.owner_id = p_provider AND w.customer_phone = p_phone AND w.status <> 'cancelled'))
    OR EXISTS (SELECT 1 FROM core.customer_notes n
                WHERE n.owner_id = p_provider AND n.customer_id = p_customer AND n.forgotten_at IS NULL
                  AND (n.note IS NOT NULL OR n.tags <> '{}'))
    OR EXISTS (SELECT 1 FROM core.members m
                WHERE m.owner_id = p_provider AND m.member_id = p_customer AND m.status = 'active')
$$;

-- İşlem türünün çağırdığı tek giriş: sonuç kaydını açar (tekrar çağrıda bir şey yapmaz). Dışarı açılmaz.
-- Dokunuş, kaydı açan oturum müşterinin oturumuysa app.touch'tan okunur.
CREATE OR REPLACE FUNCTION core.result_open(p_source text, p_ref uuid, p_provider uuid, p_customer uuid, p_listing uuid,
                                            p_phone text, p_value_kurus bigint, p_content jsonb,
                                            p_perm text DEFAULT 'booking.write', p_internal boolean DEFAULT false)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id    uuid;
  v_touch jsonb;
  v_phone text := CASE WHEN coalesce(p_phone, '') ~ '^\+[1-9][0-9]{7,14}$' THEN p_phone END;
BEGIN
  SELECT id INTO v_id FROM core.results WHERE source = p_source AND ref_id = p_ref;
  IF FOUND THEN
    RETURN v_id;
  END IF;
  v_touch := core.touch_resolve(CASE WHEN core.current_owner() = p_customer THEN core.touch_input() END,
                                p_provider, p_listing, p_internal);
  INSERT INTO core.results (source, ref_id, provider_id, customer_id, listing_id, perm, contact_phone, touch,
                            new_customer, value_kurus, content)
  VALUES (p_source, p_ref, p_provider, p_customer, p_listing, coalesce(p_perm, 'booking.write'), v_phone, v_touch,
          NOT core.result_known(p_provider, p_customer, v_phone), p_value_kurus,
          coalesce(jsonb_strip_nulls(p_content), '{}'::jsonb))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- İşlem onaylandı: cevap penceresi kurulur (tekrar çağrıda pencere güncellenir, cevaplar korunur).
CREATE OR REPLACE FUNCTION core.result_arm(p_source text, p_ref uuid, p_opens timestamptz, p_ends timestamptz,
                                           p_days integer DEFAULT 7)
RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  UPDATE core.results
     SET armed_at = coalesce(armed_at, now()), opens_at = p_opens, ends_at = p_ends,
         due_at = greatest(p_ends, p_opens) + make_interval(days => greatest(1, least(coalesce(p_days, 7), 30)))
   WHERE source = p_source AND ref_id = p_ref AND state = 'open';
$$;

-- Kesin sonuç: durum yazılır, iki tarafa olay düşer. Tanıtım ücreti bağlantısı (057) buraya eklenir.
CREATE OR REPLACE FUNCTION core.result_finalize(p_result uuid, p_state text, p_verdict text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE r core.results%ROWTYPE;
BEGIN
  UPDATE core.results SET state = p_state, verdict = p_verdict, settled_at = now()
   WHERE id = p_result AND state IN ('open', 'disputed')
  RETURNING * INTO r;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  IF p_state <> 'void' THEN
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    SELECT x.who, 'system', 'platform', 'internal', 'result_settled',
           jsonb_build_object('result_id', r.id, 'source', r.source, 'ref_id', r.ref_id, 'state', p_state,
                              'verdict', p_verdict)
      FROM (VALUES (r.provider_id), (r.customer_id)) x(who);
  END IF;
  RETURN p_state;
END $$;

-- İşlem iptal / ret / süre dolumu: kayıt geçersiz olur (yalnız henüz kesinleşmemişse).
CREATE OR REPLACE FUNCTION core.result_void(p_source text, p_ref uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_id uuid;
BEGIN
  SELECT id INTO v_id FROM core.results WHERE source = p_source AND ref_id = p_ref AND state IN ('open', 'disputed');
  IF FOUND THEN
    PERFORM core.result_finalize(v_id, 'void', 'void');
  END IF;
END $$;

-- İki cevaptan sonuç. p_final: süre doldu (sessizlik artık bir anlam taşır).
--   Dönüş: {state, verdict} ya da kesinleşmediyse {state: 'open'|'disputed'}.
CREATE OR REPLACE FUNCTION core.result_eval(p_prov text, p_cust text, p_final boolean,
                                            p_prov_nudged boolean, p_cust_nudged boolean)
RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p_prov = 'done_known'                                       THEN '{"state":"confirmed","verdict":"known"}'
    WHEN p_prov = 'done' AND p_cust = 'done'                         THEN '{"state":"confirmed","verdict":"both"}'
    WHEN p_prov = 'done' AND p_cust IN ('not_done', 'not_served')    THEN '{"state":"disputed_weak","verdict":"answers"}'
    WHEN p_prov = 'not_done' AND p_cust = 'done'                     THEN '{"state":"disputed"}'
    WHEN p_prov = 'not_done' AND p_cust IN ('not_done', 'not_served') THEN '{"state":"no_show","verdict":"answers"}'
    WHEN NOT p_final                                                 THEN '{"state":"open"}'
    -- süre doldu: bir tarafın beyanı + hatırlatılmış karşı tarafın sessizliği (7.10, v1.9)
    WHEN p_prov = 'done' AND p_cust IS NULL AND p_cust_nudged        THEN '{"state":"confirmed","verdict":"silent_customer"}'
    WHEN p_cust = 'done' AND p_prov IS NULL AND p_prov_nudged        THEN '{"state":"confirmed","verdict":"silent_provider"}'
    WHEN p_prov = 'not_done' AND p_cust IS NULL                      THEN '{"state":"no_show","verdict":"timeout"}'
    WHEN p_cust IN ('not_done', 'not_served') AND p_prov IS NULL     THEN '{"state":"no_show","verdict":"timeout"}'
    WHEN (p_prov = 'done' AND p_cust IS NULL) OR (p_cust = 'done' AND p_prov IS NULL)
                                                                     THEN '{"state":"open","need_nudge":true}'
    ELSE '{"state":"unconfirmed","verdict":"timeout"}'
  END::jsonb
$$;

-- Kaydı cevaplara göre ilerletir (cevaptan sonra ve gece görevinde). Dönüş: güncel durum.
CREATE OR REPLACE FUNCTION core.result_step(p_result uuid, p_final boolean) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r   core.results%ROWTYPE;
  e   jsonb;
BEGIN
  SELECT * INTO r FROM core.results WHERE id = p_result FOR UPDATE;
  IF NOT FOUND OR r.state NOT IN ('open', 'disputed') THEN
    RETURN r.state;
  END IF;
  e := core.result_eval(core.result_answer(r.id, 'provider'), core.result_answer(r.id, 'customer'), p_final,
                        r.provider_nudges > 0, r.customer_nudges > 0);
  IF e ->> 'state' = 'disputed' THEN
    IF r.state = 'open' THEN
      UPDATE core.results SET state = 'disputed', dispute_until = greatest(coalesce(due_at, now()), now()) + interval '14 days'
       WHERE id = r.id;
      INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
      SELECT x.who, 'system', 'platform', 'internal', 'result_disputed',
             jsonb_build_object('result_id', r.id, 'source', r.source, 'ref_id', r.ref_id)
        FROM (VALUES (r.provider_id), (r.customer_id)) x(who);
    END IF;
    RETURN 'disputed';
  END IF;
  IF r.state = 'disputed' THEN       -- cevap geri alındı: çelişki kalktı
    UPDATE core.results SET state = 'open', dispute_until = NULL WHERE id = r.id;
  END IF;
  IF e ->> 'state' = 'open' THEN
    IF coalesce((e ->> 'need_nudge')::boolean, false) THEN
      -- sessiz taraf hiç hatırlatılmadı: önce hatırlat, süreyi 3 gün uzat (sessizlik ancak hatırlatmadan sonra onaydır)
      PERFORM core.result_nudge(r.id, CASE WHEN core.result_answer(r.id, 'provider') IS NULL THEN 'provider' ELSE 'customer' END);
      UPDATE core.results SET due_at = now() + interval '3 days' WHERE id = r.id;
    END IF;
    RETURN 'open';
  END IF;
  RETURN core.result_finalize(r.id, e ->> 'state', e ->> 'verdict');
END $$;

-- Hatırlatma: tarafa bildirim işi düşer, sayaç artar.
CREATE OR REPLACE FUNCTION core.result_nudge(p_result uuid, p_party text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE r core.results%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.results WHERE id = p_result;
  IF NOT FOUND OR r.state <> 'open' OR p_party NOT IN ('provider', 'customer') THEN
    RETURN;
  END IF;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (CASE WHEN p_party = 'provider' THEN r.provider_id ELSE r.customer_id END, 'result_nudge',
          jsonb_build_object('result_id', r.id, 'source', r.source, 'ref_id', r.ref_id, 'party', p_party));
  IF p_party = 'provider' THEN
    UPDATE core.results SET provider_nudges = provider_nudges + 1, provider_nudged_at = now() WHERE id = r.id;
  ELSE
    UPDATE core.results SET customer_nudges = customer_nudges + 1, customer_nudged_at = now() WHERE id = r.id;
  END IF;
END $$;

-- Cevap. Taraf oturumdan çıkar: sağlayıcı (ya da p_member ile izinli ekip üyesi) veya müşteri.
--   sağlayıcı: done | done_known | not_done      müşteri: done | not_done | not_served
--   withdrawn: kendi son cevabını 10 dakika içinde geri alır (kesinleşmemişse).
CREATE OR REPLACE FUNCTION core.result_attest(p_result uuid, p_answer text, p_member uuid DEFAULT NULL)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  r       core.results%ROWTYPE;
  m       core.members%ROWTYPE;
  v_party text;
  v_via   text := 'app';
  v_last  core.result_attest%ROWTYPE;
  v_other text;
  v_state text;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  SELECT * INTO r FROM core.results WHERE id = p_result FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_member IS NOT NULL THEN
    m := core.member_row(p_member, r.perm);
    IF m.owner_id <> r.provider_id OR m.listing_id <> r.listing_id THEN
      RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
    END IF;
    v_party := 'provider'; v_via := 'member';
  ELSIF v_me = r.provider_id THEN
    v_party := 'provider';
  ELSIF v_me = r.customer_id THEN
    v_party := 'customer';
  ELSE
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;

  IF r.state NOT IN ('open', 'disputed') THEN
    RAISE EXCEPTION 'sonuc kesinlesti' USING ERRCODE = '55000';
  END IF;
  IF r.armed_at IS NULL OR r.opens_at IS NULL OR now() < r.opens_at THEN
    RAISE EXCEPTION 'henuz cevaplanamaz' USING ERRCODE = '55000';
  END IF;
  SELECT * INTO v_last FROM core.result_attest
   WHERE result_id = r.id AND party = v_party ORDER BY seq DESC LIMIT 1;

  IF p_answer = 'withdrawn' THEN
    IF v_last.id IS NULL OR v_last.answer = 'withdrawn' OR v_last.created_at < now() - interval '10 minutes' THEN
      RAISE EXCEPTION 'cevap geri alinamaz' USING ERRCODE = '55000';
    END IF;
  ELSIF (v_party = 'provider' AND p_answer NOT IN ('done', 'done_known', 'not_done'))
     OR (v_party = 'customer' AND p_answer NOT IN ('done', 'not_done', 'not_served')) THEN
    RAISE EXCEPTION 'gecersiz cevap' USING ERRCODE = '22023';
  ELSIF v_last.id IS NOT NULL AND v_last.answer <> 'withdrawn' THEN
    RAISE EXCEPTION 'cevap verildi' USING ERRCODE = '55000';
  END IF;

  INSERT INTO core.result_attest (result_id, party, answer, actor_id, via)
  VALUES (r.id, v_party, p_answer, v_me, v_via);

  v_state := core.result_step(r.id, r.due_at IS NOT NULL AND now() >= r.due_at);
  -- Karşı taraf henüz cevap vermediyse hatırlatılır (sessizliğin onay sayılması için şart).
  v_other := CASE WHEN v_party = 'provider' THEN 'customer' ELSE 'provider' END;
  IF v_state = 'open' AND p_answer <> 'withdrawn' AND core.result_answer(r.id, v_other) IS NULL
     AND (SELECT CASE WHEN v_other = 'provider' THEN provider_nudges ELSE customer_nudges END
            FROM core.results WHERE id = r.id) = 0 THEN
    PERFORM core.result_nudge(r.id, v_other);
  END IF;
  RETURN jsonb_build_object('state', v_state, 'party', v_party, 'answer', p_answer);
END $$;

-- Sistem beyanı (örn. sipariş "teslim edildi" işaretlendi): sağlayıcının kendi işlem kaydındaki beyanıdır.
CREATE OR REPLACE FUNCTION core.result_system_attest(p_source text, p_ref uuid, p_party text, p_answer text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE r core.results%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.results WHERE source = p_source AND ref_id = p_ref AND state = 'open';
  IF NOT FOUND OR core.result_answer(r.id, p_party) IS NOT NULL THEN
    RETURN;
  END IF;
  INSERT INTO core.result_attest (result_id, party, answer, actor_id, via)
  VALUES (r.id, p_party, p_answer, core.current_owner(), 'system');
  PERFORM core.result_step(r.id, false);
END $$;

-- Gece görevi: süresi dolan bekleyen istekler geçersiz; hatırlatmalar; süre sonu; çelişki zaman aşımı.
CREATE OR REPLACE FUNCTION core.result_sweep(p_limit integer DEFAULT 2000) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  x       record;
  n_void  integer := 0;
  n_nudge integer := 0;
  n_final integer := 0;
  n_disp  integer := 0;
  v_lim   integer := greatest(1, least(coalesce(p_limit, 2000), 20000));
BEGIN
  -- 1) işletmenin hiç cevap vermediği, süresi dolan istekler
  FOR x IN SELECT r.source, r.ref_id FROM core.results r
             JOIN core.bookings b ON b.id = r.ref_id
            WHERE r.source IN ('booking', 'rental') AND r.state = 'open' AND r.armed_at IS NULL
              AND b.status = 'pending' AND b.hold_until <= now()
            LIMIT v_lim LOOP
    PERFORM core.result_void(x.source, x.ref_id);
    n_void := n_void + 1;
  END LOOP;
  FOR x IN SELECT r.source, r.ref_id FROM core.results r
             JOIN core.shop_orders o ON o.id = r.ref_id
            WHERE r.source = 'order' AND r.state = 'open' AND r.armed_at IS NULL
              AND o.status = 'pending' AND o.hold_until <= now()
            LIMIT v_lim LOOP
    PERFORM core.result_void(x.source, x.ref_id);
    n_void := n_void + 1;
  END LOOP;

  -- 2) hatırlatmalar: sağlayıcıya pencere açılınca, müşteriye hizmet bitiminden 2 saat sonra; ikincisi 48 saat sonra
  FOR x IN SELECT r.id,
                  core.result_answer(r.id, 'provider') AS pa, core.result_answer(r.id, 'customer') AS ca,
                  r.provider_nudges, r.provider_nudged_at, r.customer_nudges, r.customer_nudged_at, r.opens_at, r.ends_at
             FROM core.results r
            WHERE r.state = 'open' AND r.armed_at IS NOT NULL AND r.opens_at <= now() AND r.due_at > now()
              AND (r.provider_nudges < 2 OR r.customer_nudges < 2)
            LIMIT v_lim LOOP
    IF x.pa IS NULL AND ((x.provider_nudges = 0)
                         OR (x.provider_nudges = 1 AND x.provider_nudged_at <= now() - interval '48 hours')) THEN
      PERFORM core.result_nudge(x.id, 'provider');
      n_nudge := n_nudge + 1;
    END IF;
    IF x.ca IS NULL AND coalesce(x.ends_at, x.opens_at) + interval '2 hours' <= now()
       AND ((x.customer_nudges = 0)
            OR (x.customer_nudges = 1 AND x.customer_nudged_at <= now() - interval '48 hours')) THEN
      PERFORM core.result_nudge(x.id, 'customer');
      n_nudge := n_nudge + 1;
    END IF;
  END LOOP;

  -- 3) cevap süresi doldu
  FOR x IN SELECT id FROM core.results
            WHERE state = 'open' AND armed_at IS NOT NULL AND due_at <= now() LIMIT v_lim LOOP
    IF core.result_step(x.id, true) NOT IN ('open', 'disputed') THEN
      n_final := n_final + 1;
    END IF;
  END LOOP;

  -- 4) yönetici 14 günde karar vermediyse çelişki doğrulanmamış kapanır
  FOR x IN SELECT id FROM core.results WHERE state = 'disputed' AND dispute_until <= now() LIMIT v_lim LOOP
    PERFORM core.result_finalize(x.id, 'unconfirmed', 'dispute_timeout');
    n_disp := n_disp + 1;
  END LOOP;
  RETURN jsonb_build_object('voided', n_void, 'nudged', n_nudge, 'finalized', n_final, 'dispute_timeouts', n_disp);
END $$;

-- ---------------------------------------------------------------------------
-- 5. İşlem türlerinin bağlantısı (tetikleyiciler). Yeni tür yalnız result_open / result_arm / result_void çağırır.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.result_from_booking() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_src    text := CASE WHEN NEW.kind = 'rental' THEN 'rental' ELSE 'booking' END;
  v_total  numeric;
  v_priced boolean;
  v_type   text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT sum(CASE WHEN jsonb_typeof(s -> 'price_try') = 'number' THEN (s ->> 'price_try')::numeric END),
           bool_and(jsonb_typeof(s -> 'price_try') = 'number')
      INTO v_total, v_priced FROM jsonb_array_elements(NEW.services) s;
    SELECT attributes ->> 'type' INTO v_type FROM core.nodes WHERE id = NEW.listing_id;
    PERFORM core.result_open(v_src, NEW.id, NEW.owner_id, NEW.customer_id, NEW.listing_id, NEW.contact ->> 'phone',
              CASE WHEN v_priced THEN round(v_total * 100)::bigint END,
              jsonb_build_object('source', v_src, 'type_key', v_type, 'resource', NEW.resource ->> 'key',
                                 'items', (SELECT jsonb_agg(s ->> 'name') FROM jsonb_array_elements(NEW.services) s)),
              'booking.write', NEW.customer_intent_id IS NOT NULL);
  END IF;
  IF NEW.status = 'confirmed' AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'confirmed') THEN
    -- randevu: saatten 15 dk sonra cevap açılır; kiralama: başlangıç gününde
    PERFORM core.result_arm(v_src, NEW.id,
              CASE WHEN NEW.kind = 'rental' THEN NEW.starts_at ELSE NEW.starts_at + interval '15 minutes' END,
              NEW.ends_at, 7);
  ELSIF NEW.status IN ('declined', 'cancelled') AND TG_OP = 'UPDATE' AND OLD.status IS DISTINCT FROM NEW.status THEN
    PERFORM core.result_void(v_src, NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_result ON core.bookings;
CREATE TRIGGER bookings_result AFTER INSERT OR UPDATE OF status ON core.bookings
  FOR EACH ROW EXECUTE FUNCTION core.result_from_booking();

CREATE OR REPLACE FUNCTION core.result_from_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_type text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT attributes ->> 'type' INTO v_type FROM core.nodes WHERE id = NEW.listing_id;
    PERFORM core.result_open('order', NEW.id, NEW.owner_id, NEW.customer_id, NEW.listing_id, NEW.contact ->> 'phone',
              CASE WHEN NEW.total_try IS NOT NULL THEN NEW.total_try::bigint * 100 END,
              jsonb_build_object('source', 'order', 'type_key', v_type,
                                 'items', (SELECT jsonb_agg(i ->> 'name') FROM jsonb_array_elements(NEW.items) i)),
              'order.write', NEW.customer_intent_id IS NOT NULL);
  END IF;
  IF NEW.status = 'accepted' AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'accepted') THEN
    -- teslim günü belli değil: cevap kabulle açılır, süre 21 gün
    PERFORM core.result_arm('order', NEW.id, now(), now(), 21);
  ELSIF NEW.status = 'fulfilled' AND TG_OP = 'UPDATE' AND OLD.status IS DISTINCT FROM 'fulfilled' THEN
    -- "teslim edildi" işareti sağlayıcının beyanıdır; müşteriye 7 gün süre
    PERFORM core.result_arm('order', NEW.id, now(), now(), 7);
    PERFORM core.result_system_attest('order', NEW.id, 'provider', 'done');
  ELSIF NEW.status IN ('declined', 'cancelled') AND TG_OP = 'UPDATE' AND OLD.status IS DISTINCT FROM NEW.status THEN
    PERFORM core.result_void('order', NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS shop_orders_result ON core.shop_orders;
CREATE TRIGGER shop_orders_result AFTER INSERT OR UPDATE OF status ON core.shop_orders
  FOR EACH ROW EXECUTE FUNCTION core.result_from_order();

-- Misafir hesaba birleşince (008: düğüme merged_into yazılır) sonuç ve kazanım kayıtları da taşınır.
CREATE OR REPLACE FUNCTION core.result_follow_merge() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_to  uuid := (NEW.attributes ->> 'merged_into')::uuid;
  a     core.acquisitions%ROWTYPE;
BEGIN
  IF v_to IS NULL OR OLD.attributes ? 'merged_into' THEN
    RETURN NEW;
  END IF;
  UPDATE core.results SET customer_id = v_to WHERE customer_id = NEW.id AND provider_id <> v_to;
  UPDATE core.results SET provider_id = v_to WHERE provider_id = NEW.id AND customer_id <> v_to
     AND EXISTS (SELECT 1 FROM core.nodes l WHERE l.id = core.results.listing_id AND l.owner_id = v_to);
  SELECT * INTO a FROM core.acquisitions WHERE person_id = NEW.id;
  IF FOUND THEN
    INSERT INTO core.acquisitions (person_id, first_touch, guest_at, registered_at)
    VALUES (v_to, a.first_touch, a.guest_at, a.registered_at)
    ON CONFLICT (person_id) DO UPDATE
      SET first_touch = CASE WHEN core.acquisitions.guest_at IS NULL OR core.acquisitions.guest_at > EXCLUDED.guest_at
                             THEN EXCLUDED.first_touch ELSE core.acquisitions.first_touch END,
          guest_at = least(core.acquisitions.guest_at, EXCLUDED.guest_at),
          registered_at = coalesce(core.acquisitions.registered_at, EXCLUDED.registered_at);
    DELETE FROM core.acquisitions WHERE person_id = NEW.id;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS nodes_result_merge ON core.nodes;
CREATE TRIGGER nodes_result_merge AFTER UPDATE OF attributes ON core.nodes
  FOR EACH ROW WHEN (NEW.kind = 'person' AND NEW.attributes ? 'merged_into')
  EXECUTE FUNCTION core.result_follow_merge();

-- Kaynak kayıt el değiştirirse (misafir birleşmesi 008, kuruma taşıma 040) sonuç kaydının tarafları da izler.
CREATE OR REPLACE FUNCTION core.result_follow_owner() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.results
     SET provider_id = NEW.owner_id, customer_id = coalesce(NEW.customer_id, customer_id)
   WHERE ref_id = NEW.id
     AND source = ANY (CASE WHEN TG_TABLE_NAME = 'shop_orders' THEN ARRAY['order'] ELSE ARRAY['booking', 'rental'] END)
     AND (provider_id, customer_id) IS DISTINCT FROM (NEW.owner_id, coalesce(NEW.customer_id, customer_id));
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS bookings_result_owner ON core.bookings;
CREATE TRIGGER bookings_result_owner AFTER UPDATE OF owner_id, customer_id ON core.bookings
  FOR EACH ROW WHEN (OLD.owner_id IS DISTINCT FROM NEW.owner_id OR OLD.customer_id IS DISTINCT FROM NEW.customer_id)
  EXECUTE FUNCTION core.result_follow_owner();
DROP TRIGGER IF EXISTS shop_orders_result_owner ON core.shop_orders;
CREATE TRIGGER shop_orders_result_owner AFTER UPDATE OF owner_id, customer_id ON core.shop_orders
  FOR EACH ROW WHEN (OLD.owner_id IS DISTINCT FROM NEW.owner_id OR OLD.customer_id IS DISTINCT FROM NEW.customer_id)
  EXECUTE FUNCTION core.result_follow_owner();

-- ---------------------------------------------------------------------------
-- 6. Okuma: taraflar için kayıt + kendi cevabı (karşı tarafın cevabı görünmez)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.result_view(p_source text, p_refs uuid[])
RETURNS TABLE (id uuid, source text, ref_id uuid, party text, state text, verdict text, can_answer boolean,
               my_answer text, my_answer_at timestamptz, cls text, channel text, new_customer boolean, opens_at timestamptz,
               due_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT r.id, r.source, r.ref_id, p.party, r.state, r.verdict,
         r.state IN ('open', 'disputed') AND r.armed_at IS NOT NULL AND r.opens_at <= now()
           AND (core.result_answer(r.id, p.party) IS NULL),
         core.result_answer(r.id, p.party),
         (SELECT max(a.created_at) FROM core.result_attest a WHERE a.result_id = r.id AND a.party = p.party),
         CASE WHEN p.party = 'provider' THEN r.touch ->> 'cls' END,
         CASE WHEN p.party = 'provider' THEN r.touch ->> 'channel' END,
         CASE WHEN p.party = 'provider' THEN r.new_customer END,
         r.opens_at, r.due_at
    FROM core.results r
   CROSS JOIN LATERAL (SELECT CASE WHEN r.provider_id = core.current_owner() THEN 'provider' ELSE 'customer' END AS party) p
   WHERE r.source = p_source AND r.ref_id = ANY (p_refs)
     AND core.current_owner() IN (r.provider_id, r.customer_id)
$$;

-- Bekleyen cevaplarım (sağlayıcı ya da müşteri olarak).
CREATE OR REPLACE FUNCTION core.results_pending(p_limit integer DEFAULT 20)
RETURNS TABLE (id uuid, source text, ref_id uuid, party text, listing_id uuid, business text, opens_at timestamptz,
               due_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  -- isletme adi tanimi geregi iki tarafa da gorunen sayfa adidir (sayfa satiri RLS ile musteriye kapali olabilir)
  SELECT r.id, r.source, r.ref_id,
         CASE WHEN r.provider_id = core.current_owner() THEN 'provider' ELSE 'customer' END,
         r.listing_id, left(n.name, 120), r.opens_at, r.due_at
    FROM core.results r
    LEFT JOIN core.nodes n ON n.id = r.listing_id
   WHERE core.current_owner() IN (r.provider_id, r.customer_id)
     AND r.state IN ('open', 'disputed') AND r.armed_at IS NOT NULL AND r.opens_at <= now()
     AND core.result_answer(r.id, CASE WHEN r.provider_id = core.current_owner() THEN 'provider' ELSE 'customer' END) IS NULL
   ORDER BY r.due_at
   LIMIT greatest(1, least(coalesce(p_limit, 20), 100))
$$;

-- ---------------------------------------------------------------------------
-- 7. Yönetim: kampanyalar, huni, çelişkiler
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.admin_campaign_create(p_sponsor uuid, p_listing uuid, p_channel text, p_label text,
                                                      p_window integer DEFAULT 7, p_starts timestamptz DEFAULT now(),
                                                      p_ends timestamptz DEFAULT NULL)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_admin uuid := core.admin_need('finance');
  v_code  text;
  v_id    uuid;
BEGIN
  IF p_listing IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.nodes WHERE id = p_listing AND owner_id = p_sponsor
                                             AND kind = 'listing') THEN
    RAISE EXCEPTION 'sayfa sponsorun degil' USING ERRCODE = '22023';
  END IF;
  LOOP
    v_code := left(replace(gen_random_uuid()::text, '-', ''), 10);
    EXIT WHEN NOT EXISTS (SELECT 1 FROM core.campaigns WHERE code = v_code);
  END LOOP;
  INSERT INTO core.campaigns (code, sponsor_id, listing_id, channel, label, window_days, starts_at, ends_at, status,
                              created_by)
  VALUES (v_code, p_sponsor, p_listing, p_channel, btrim(p_label), coalesce(p_window, 7), coalesce(p_starts, now()),
          p_ends, CASE WHEN p_sponsor IS NULL THEN 'active' ELSE 'draft' END, v_admin)
  RETURNING id INTO v_id;
  PERFORM core.admin_write_log(v_admin, 'campaign.create', 'campaign', v_id, NULL,
                               jsonb_build_object('code', v_code, 'sponsor', p_sponsor, 'channel', p_channel));
  IF p_sponsor IS NOT NULL THEN   -- sponsor şartları kendisi onaylar
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (p_sponsor, 'system', 'platform', 'inbound', 'campaign_offered', jsonb_build_object('campaign_id', v_id));
  END IF;
  RETURN jsonb_build_object('id', v_id, 'code', v_code);
END $$;

CREATE OR REPLACE FUNCTION core.campaign_accept(p_campaign uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.current_owner();
  c    core.campaigns%ROWTYPE;
BEGIN
  SELECT * INTO c FROM core.campaigns WHERE id = p_campaign AND sponsor_id = v_me AND v_me IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kampanya bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF c.status <> 'draft' THEN
    RAISE EXCEPTION 'kampanya bu durumda onaylanamaz: %', c.status USING ERRCODE = '55000';
  END IF;
  UPDATE core.campaigns SET accepted_at = now(), status = 'active' WHERE id = c.id;
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload)
  VALUES (v_me, 'user', v_me, 'app', 'inbound', 'campaign_accepted',
          jsonb_build_object('campaign_id', c.id, 'window_days', c.window_days));
  RETURN 'active';
END $$;

CREATE OR REPLACE FUNCTION core.admin_campaign_set(p_campaign uuid, p_status text, p_spend_kurus bigint, p_reason text)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_admin uuid := core.admin_need('finance');
  c       core.campaigns%ROWTYPE;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) < 3 THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO c FROM core.campaigns WHERE id = p_campaign FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kampanya bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF p_status IS NOT NULL AND (p_status NOT IN ('active', 'paused', 'ended')
                               OR (p_status = 'active' AND c.sponsor_id IS NOT NULL AND c.accepted_at IS NULL)) THEN
    RAISE EXCEPTION 'gecersiz durum' USING ERRCODE = '22023';
  END IF;
  UPDATE core.campaigns
     SET status = coalesce(p_status, status),
         ends_at = CASE WHEN p_status = 'ended' AND ends_at IS NULL THEN now() ELSE ends_at END,
         spend_kurus = coalesce(p_spend_kurus, spend_kurus)
   WHERE id = c.id;
  PERFORM core.admin_write_log(v_admin, 'campaign.set', 'campaign', c.id, p_reason,
                               jsonb_strip_nulls(jsonb_build_object('status', p_status, 'spend_kurus', p_spend_kurus)));
END $$;

CREATE OR REPLACE FUNCTION core.admin_campaigns(p_limit integer DEFAULT 100)
RETURNS TABLE (id uuid, code text, sponsor text, channel text, label text, status text, window_days integer,
               starts_at timestamptz, ends_at timestamptz, spend_kurus bigint, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('finance');
  RETURN QUERY SELECT c.id, c.code, coalesce(n.name, 'Platform'), c.channel, c.label, c.status, c.window_days,
                      c.starts_at, c.ends_at, c.spend_kurus, c.created_at
                 FROM core.campaigns c LEFT JOIN core.nodes n ON n.id = c.sponsor_id
                ORDER BY c.created_at DESC LIMIT greatest(1, least(coalesce(p_limit, 100), 500));
END $$;

-- Huni: yalnız sayılar. Kayıt satırları ilk dokunuşa, işlem satırları son dokunuşa göre gruplanır.
CREATE OR REPLACE FUNCTION core.admin_campaign_funnel(p_from date, p_to date)
RETURNS TABLE (grp text, campaign_id uuid, label text, landings bigint, guests bigint, registered bigint,
               requests bigint, armed bigint, confirmed bigint, new_confirmed bigint, spend_kurus bigint)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_from timestamptz := (p_from::timestamp AT TIME ZONE 'Europe/Istanbul');
  v_to   timestamptz := ((p_to + 1)::timestamp AT TIME ZONE 'Europe/Istanbul');
BEGIN
  PERFORM core.admin_need('finance');
  IF p_to < p_from OR p_to - p_from > 370 THEN
    RAISE EXCEPTION 'tarih araligi gecersiz' USING ERRCODE = '22023';
  END IF;
  RETURN QUERY
  WITH t AS (
    SELECT CASE WHEN d.campaign_id IS NOT NULL THEN 'c:' || d.campaign_id
                WHEN d.utm_source IS NOT NULL OR d.utm_campaign IS NOT NULL
                  THEN 'u:' || coalesce(d.utm_source, '-') || '/' || coalesce(d.utm_campaign, '-')
                ELSE 'k:' || d.cls END AS g, d.campaign_id AS cid, sum(d.landings)::bigint AS n
      FROM core.touch_daily d WHERE d.day BETWEEN p_from AND p_to GROUP BY 1, 2),
  a AS (
    SELECT CASE WHEN q.first_touch ->> 'campaign_id' IS NOT NULL THEN 'c:' || (q.first_touch ->> 'campaign_id')
                WHEN q.first_touch #>> '{utm,source}' IS NOT NULL OR q.first_touch #>> '{utm,campaign}' IS NOT NULL
                  THEN 'u:' || coalesce(q.first_touch #>> '{utm,source}', '-') || '/' || coalesce(q.first_touch #>> '{utm,campaign}', '-')
                ELSE 'k:' || coalesce(q.first_touch ->> 'cls', 'direct') END AS g,
           (q.first_touch ->> 'campaign_id')::uuid AS cid,
           count(*) FILTER (WHERE q.guest_at >= v_from AND q.guest_at < v_to) AS guests,
           count(*) FILTER (WHERE q.registered_at >= v_from AND q.registered_at < v_to) AS registered
      FROM core.acquisitions q
     WHERE (q.guest_at >= v_from AND q.guest_at < v_to) OR (q.registered_at >= v_from AND q.registered_at < v_to)
     GROUP BY 1, 2),
  r AS (
    SELECT CASE WHEN x.touch ->> 'campaign_id' IS NOT NULL THEN 'c:' || (x.touch ->> 'campaign_id')
                WHEN x.touch #>> '{utm,source}' IS NOT NULL OR x.touch #>> '{utm,campaign}' IS NOT NULL
                  THEN 'u:' || coalesce(x.touch #>> '{utm,source}', '-') || '/' || coalesce(x.touch #>> '{utm,campaign}', '-')
                ELSE 'k:' || coalesce(x.touch ->> 'cls', 'direct') END AS g,
           (x.touch ->> 'campaign_id')::uuid AS cid,
           count(*) AS requests,
           count(*) FILTER (WHERE x.armed_at IS NOT NULL) AS armed,
           count(*) FILTER (WHERE x.state = 'confirmed' AND NOT x.known) AS confirmed,
           count(*) FILTER (WHERE x.state = 'confirmed' AND NOT x.known AND x.new_customer) AS new_confirmed
      FROM core.results x WHERE x.created_at >= v_from AND x.created_at < v_to
     GROUP BY 1, 2),
  g AS (SELECT t.g, t.cid FROM t UNION SELECT a.g, a.cid FROM a UNION SELECT r.g, r.cid FROM r)
  SELECT g.g, g.cid, coalesce(c.label || ' (' || c.code || ')', substr(g.g, 3)),
         coalesce((SELECT t.n FROM t WHERE t.g = g.g), 0)::bigint,
         coalesce((SELECT a.guests FROM a WHERE a.g = g.g), 0)::bigint,
         coalesce((SELECT a.registered FROM a WHERE a.g = g.g), 0)::bigint,
         coalesce((SELECT r.requests FROM r WHERE r.g = g.g), 0)::bigint,
         coalesce((SELECT r.armed FROM r WHERE r.g = g.g), 0)::bigint,
         coalesce((SELECT r.confirmed FROM r WHERE r.g = g.g), 0)::bigint,
         coalesce((SELECT r.new_confirmed FROM r WHERE r.g = g.g), 0)::bigint,
         c.spend_kurus
    FROM (SELECT DISTINCT ON (g) g, cid FROM g ORDER BY g, cid NULLS LAST) g
    LEFT JOIN core.campaigns c ON c.id = g.cid
   ORDER BY 4 DESC, 1;
END $$;

-- Çelişkiler: yönetici yalnız karar için gereken kadarını görür (iletişim bilgisi yok).
CREATE OR REPLACE FUNCTION core.admin_results_disputed(p_limit integer DEFAULT 50)
RETURNS TABLE (id uuid, source text, ref_id uuid, provider text, listing text, provider_answer text, customer_answer text,
               opens_at timestamptz, dispute_until timestamptz, value_kurus bigint, cls text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.admin_need('trust');
  RETURN QUERY SELECT r.id, r.source, r.ref_id, p.name, l.name, core.result_answer(r.id, 'provider'),
                      core.result_answer(r.id, 'customer'), r.opens_at, r.dispute_until, r.value_kurus, r.touch ->> 'cls'
                 FROM core.results r
                 JOIN core.nodes p ON p.id = r.provider_id
                 JOIN core.nodes l ON l.id = r.listing_id
                WHERE r.state = 'disputed'
                ORDER BY r.dispute_until LIMIT greatest(1, least(coalesce(p_limit, 50), 200));
END $$;

CREATE OR REPLACE FUNCTION core.admin_result_decide(p_result uuid, p_done boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_admin uuid := core.admin_need('trust');
  r       core.results%ROWTYPE;
  v_state text;
BEGIN
  IF length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gerekce zorunlu' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO r FROM core.results WHERE id = p_result FOR UPDATE;
  IF NOT FOUND OR r.state <> 'disputed' THEN
    RAISE EXCEPTION 'celiski bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_admin IN (r.provider_id, r.customer_id) THEN
    RAISE EXCEPTION 'kendi kaydina karar veremezsin' USING ERRCODE = '42501';
  END IF;
  UPDATE core.results SET decided_by = v_admin, decided_reason = btrim(p_reason) WHERE id = r.id;
  v_state := core.result_finalize(r.id, CASE WHEN p_done THEN 'confirmed' ELSE 'no_show' END, 'admin');
  PERFORM core.admin_write_log(v_admin, 'result.decide', 'result', r.id, btrim(p_reason),
                               jsonb_build_object('done', p_done));
  -- gerekçe iki tarafa bildirilir; itiraz şikayet yoluyla açıktır (017)
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
  SELECT x.who, 'system', 'platform', 'inbound', 'result_decided',
         jsonb_build_object('result_id', r.id, 'source', r.source, 'ref_id', r.ref_id, 'state', v_state,
                            'reason', btrim(p_reason))
    FROM (VALUES (r.provider_id), (r.customer_id)) x(who);
  RETURN v_state;
END $$;

-- ---------------------------------------------------------------------------
-- 8. Yetkiler
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.touch_clean(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.touch_input() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.touch_resolve(jsonb, uuid, uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.touch_count(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.acquisition_note(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.acquisition_forget() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_answer(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_known(uuid, uuid, text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_open(text, uuid, uuid, uuid, uuid, text, bigint, jsonb, text, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_arm(text, uuid, timestamptz, timestamptz, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_finalize(uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_void(text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_eval(text, text, boolean, boolean, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_step(uuid, boolean) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_nudge(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_attest(uuid, text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_system_attest(text, uuid, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_sweep(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_from_booking() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_from_order() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_follow_merge() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_follow_owner() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.result_view(text, uuid[]) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.results_pending(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_campaign_create(uuid, uuid, text, text, integer, timestamptz, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.campaign_accept(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_campaign_set(uuid, text, bigint, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_campaigns(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_campaign_funnel(date, date) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_results_disputed(integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_result_decide(uuid, boolean, text) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION core.touch_count(jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.acquisition_note(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.acquisition_forget() TO n3_app;
GRANT EXECUTE ON FUNCTION core.result_attest(uuid, text, uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.result_sweep(integer) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.result_view(text, uuid[]) TO n3_app;
GRANT EXECUTE ON FUNCTION core.results_pending(integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.campaign_accept(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_campaign_create(uuid, uuid, text, text, integer, timestamptz, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_campaign_set(uuid, text, bigint, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_campaigns(integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_campaign_funnel(date, date) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_results_disputed(integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_result_decide(uuid, boolean, text) TO n3_app;

RESET ROLE;
COMMIT;
