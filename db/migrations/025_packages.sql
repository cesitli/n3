-- =============================================================================
-- 025 — Abonelik ve paket: işletmenin müşterisine sattığı kullanım hakkının kaydı.
--
-- Bu bir PARA HAREKETİ ya da kredi DEĞİLDİR. Platform para tutmaz, tahsil etmez (Anayasa 7); platformun hizmet
-- kredisiyle karışmaz. Müşteri ödemeyi işletmeye kendisi yapar; burada yalnız "ne satıldı, ne kadar kullanıldı,
-- ne zamana kadar geçerli" tutulur.
--
-- Sektörden bağımsızdır: "10 seans pilates", "aylık bakım aboneliği", "5 yıkama kartı", "yıllık üyelik" aynı
-- yapıdır. Paket tanımı (core.package_plans): ad, kaç kullanım (boş: sınırsız), kaç gün geçerli (boş: süresiz),
-- işletmenin yazdığı fiyat. Fiyatı model tahmin etmez.
--
-- Satış (core.packages): tanımın o anki kopyası (sonradan tanım değişse de satılan paket değişmez), müşterinin
-- adı/numarası (isteğe bağlı), başlangıç ve bitiş günü. Kalan hak kullanım defterinden türetilir
-- (core.package_uses, yalnız eklenir; yanlış kullanım ters kayıtla geri alınır). Süreli paket "yenilenir":
-- aynı tanımla, öncekinin bittiği günden başlayan yeni bir satış (abonelik).
--
-- Sonuç: her satış/yenileme tutarı varsa gelir-gider defterine aday olur (023, kaynak 'package'); iptal
-- adayı düşürür. Müşteri bir durum bağlantısından kalan hakkını ve bitiş gününü görür (oturumsuz).
--
-- Erişim: sahip; "package.read" (görür) / "package.write" (tanım, satış, kullanım) izinli üye (016, 023
-- core.listing_access).
--
-- Çalıştırma (024'ten sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/025_packages.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.package_plans (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id  uuid NOT NULL,
  name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  uses        integer CHECK (uses IS NULL OR uses BETWEEN 1 AND 1000),          -- NULL: sınırsız kullanım
  days        integer CHECK (days IS NULL OR days BETWEEN 1 AND 1095),          -- NULL: süresiz
  price_kurus bigint CHECK (price_kurus IS NULL OR price_kurus BETWEEN 1 AND 1000000000),
  archived    boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (uses IS NOT NULL OR days IS NOT NULL),                                 -- ne sayı ne süre: paket değil
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS package_plans_listing_idx ON core.package_plans (listing_id) WHERE NOT archived;

CREATE TABLE IF NOT EXISTS core.packages (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id       uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  listing_id     uuid NOT NULL,
  plan_id        uuid REFERENCES core.package_plans(id) ON DELETE SET NULL,
  name           text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),             -- satış anındaki kopya
  uses           integer CHECK (uses IS NULL OR uses BETWEEN 1 AND 1000),
  days           integer CHECK (days IS NULL OR days BETWEEN 1 AND 1095),
  price_kurus    bigint CHECK (price_kurus IS NULL OR price_kurus BETWEEN 1 AND 1000000000),
  customer_name  text CHECK (customer_name IS NULL OR length(customer_name) BETWEEN 1 AND 60),
  customer_phone text CHECK (customer_phone IS NULL OR customer_phone ~ '^\+[1-9][0-9]{7,14}$'),
  starts_on      date NOT NULL,
  ends_on        date,                                                            -- NULL: süresiz
  renews         uuid REFERENCES core.packages(id) ON DELETE SET NULL,            -- yenilediği önceki paket
  token_hash     bytea UNIQUE CHECK (token_hash IS NULL OR octet_length(token_hash) = 32),
  cancelled_at   timestamptz,
  created_by     uuid,
  created_at     timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_on IS NULL OR ends_on >= starts_on),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS packages_listing_idx ON core.packages (listing_id, ends_on) WHERE cancelled_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS packages_one_renewal ON core.packages (renews) WHERE renews IS NOT NULL AND cancelled_at IS NULL;

CREATE TABLE IF NOT EXISTS core.package_uses (
  id          uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id    uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,
  package_id  uuid NOT NULL REFERENCES core.packages(id) ON DELETE CASCADE,
  delta       integer NOT NULL CHECK (delta IN (-1, 1)),                          -- −1 kullanım, +1 geri alma
  reverses    uuid UNIQUE REFERENCES core.package_uses(id) ON DELETE CASCADE,
  note        text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 120),
  actor_id    uuid,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK ((reverses IS NULL) = (delta = -1))
);
CREATE INDEX IF NOT EXISTS package_uses_idx ON core.package_uses (package_id, created_at DESC);
DROP TRIGGER IF EXISTS package_uses_append_only ON core.package_uses;
CREATE TRIGGER package_uses_append_only BEFORE UPDATE ON core.package_uses
  FOR EACH ROW EXECUTE FUNCTION core.forbid_update();   -- 020

ALTER TABLE core.package_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.package_plans FORCE ROW LEVEL SECURITY;
ALTER TABLE core.packages ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.packages FORCE ROW LEVEL SECURITY;
ALTER TABLE core.package_uses ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.package_uses FORCE ROW LEVEL SECURITY;
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['package_plans', 'packages', 'package_uses'] LOOP
    EXECUTE format('DROP POLICY IF EXISTS %1$s_select ON core.%1$s', t);
    EXECUTE format('CREATE POLICY %1$s_select ON core.%1$s FOR SELECT TO n3_app, n3_worker USING (owner_id = (SELECT core.current_owner()))', t);
  END LOOP;
END $$;
GRANT SELECT ON core.package_plans, core.packages, core.package_uses TO n3_app, n3_worker;   -- yazma yalnız fonksiyonlarla

-- Bir paketin anlık durumu: kalan hak, durum (active, used_up, expired, cancelled, upcoming).
CREATE OR REPLACE FUNCTION core.pkg_state(p core.packages, OUT used integer, OUT remaining integer, OUT state text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
BEGIN
  SELECT coalesce(-sum(u.delta), 0)::int INTO used FROM core.package_uses u WHERE u.package_id = p.id;
  remaining := CASE WHEN p.uses IS NULL THEN NULL ELSE p.uses - used END;
  state := CASE WHEN p.cancelled_at IS NOT NULL THEN 'cancelled'
                WHEN p.ends_on IS NOT NULL AND p.ends_on < v_today THEN 'expired'
                WHEN p.starts_on > v_today THEN 'upcoming'
                WHEN remaining IS NOT NULL AND remaining <= 0 THEN 'used_up'
                ELSE 'active' END;
END $$;

-- Tanım ekle / değiştir (satılmış paketler etkilenmez). p_id NULL: yeni.
CREATE OR REPLACE FUNCTION core.pkg_plan_put(p_listing uuid, p_id uuid, p_name text, p_uses integer, p_days integer,
                                             p_price bigint) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid := core.listing_access(p_listing, 'package.write');
  v_id    uuid;
BEGIN
  IF p_uses IS NULL AND p_days IS NULL THEN
    RAISE EXCEPTION 'kullanim sayisi ya da sure gerekli' USING ERRCODE = '22023';
  END IF;
  IF p_id IS NULL THEN
    IF (SELECT count(*) FROM core.package_plans x WHERE x.listing_id = p_listing AND NOT x.archived) >= 30 THEN
      RAISE EXCEPTION 'paket tanimi siniri' USING ERRCODE = '54000';
    END IF;
    INSERT INTO core.package_plans (owner_id, listing_id, name, uses, days, price_kurus)
    VALUES (v_owner, p_listing, btrim(p_name), p_uses, p_days, p_price) RETURNING id INTO v_id;
  ELSE
    UPDATE core.package_plans x SET name = btrim(p_name), uses = p_uses, days = p_days, price_kurus = p_price
     WHERE x.id = p_id AND x.listing_id = p_listing AND NOT x.archived RETURNING x.id INTO v_id;
    IF v_id IS NULL THEN
      RAISE EXCEPTION 'paket tanimi bulunamadi' USING ERRCODE = 'P0002';
    END IF;
  END IF;
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION core.pkg_plan_archive(p_plan uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_listing uuid;
BEGIN
  SELECT listing_id INTO v_listing FROM core.package_plans WHERE id = p_plan AND NOT archived;
  IF v_listing IS NULL THEN
    RAISE EXCEPTION 'paket tanimi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.listing_access(v_listing, 'package.write');
  UPDATE core.package_plans SET archived = true WHERE id = p_plan;
END $$;

-- Ortak satış (dışarı açılmaz): tanımın kopyası, bitiş günü, deftere aday.
CREATE OR REPLACE FUNCTION core.pkg_insert(pl core.package_plans, p_name text, p_phone text, p_start date, p_renews uuid)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_id uuid;
BEGIN
  IF (SELECT count(*) FROM core.packages x WHERE x.listing_id = pl.listing_id AND x.created_at > now() - interval '1 day') >= 300 THEN
    RAISE EXCEPTION 'gunluk satis siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.packages (owner_id, listing_id, plan_id, name, uses, days, price_kurus, customer_name, customer_phone,
                             starts_on, ends_on, renews, created_by)
  VALUES (pl.owner_id, pl.listing_id, pl.id, pl.name, pl.uses, pl.days, pl.price_kurus, nullif(btrim(p_name), ''), p_phone,
          p_start, CASE WHEN pl.days IS NOT NULL THEN p_start + pl.days - 1 END, p_renews, core.current_owner())
  RETURNING id INTO v_id;
  PERFORM core.cash_outcome_put('package', v_id, pl.owner_id, pl.listing_id, 'income', pl.price_kurus, 'Paket satışı',
    pl.name || coalesce(' · ' || nullif(btrim(p_name), ''), ''), (now() AT TIME ZONE 'Europe/Istanbul')::date);
  RETURN v_id;
END $$;

-- Sat: tanımdan, müşteriye (adı/numarası isteğe bağlı), başlangıç günü bugün ya da ileri/geri en çok 60 gün.
CREATE OR REPLACE FUNCTION core.pkg_sell(p_plan uuid, p_customer_name text, p_customer_phone text, p_start date)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  pl      core.package_plans%ROWTYPE;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
BEGIN
  SELECT * INTO pl FROM core.package_plans x WHERE x.id = p_plan AND NOT x.archived;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'paket tanimi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.listing_access(pl.listing_id, 'package.write');
  p_start := coalesce(p_start, v_today);
  IF p_start < v_today - 60 OR p_start > v_today + 60 THEN
    RAISE EXCEPTION 'tarih gecersiz' USING ERRCODE = '22023';
  END IF;
  RETURN core.pkg_insert(pl, p_customer_name, p_customer_phone, p_start, NULL);
END $$;

-- Erişilebilen paket (kilitli). İzin yoksa "bulunamadı".
CREATE OR REPLACE FUNCTION core.pkg_row(p_id uuid, p_perm text) RETURNS core.packages
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE p core.packages%ROWTYPE;
BEGIN
  SELECT * INTO p FROM core.packages x WHERE x.id = p_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'paket bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  BEGIN
    PERFORM core.listing_access(p.listing_id, p_perm);
  EXCEPTION WHEN insufficient_privilege OR no_data_found THEN
    RAISE EXCEPTION 'paket bulunamadi' USING ERRCODE = 'P0002';
  END;
  RETURN p;
END $$;

-- Kullanım: bir hak düşer. Bitmiş, süresi geçmiş, başlamamış ya da iptal pakette olmaz.
CREATE OR REPLACE FUNCTION core.pkg_use(p_id uuid, p_note text DEFAULT NULL, OUT use_id uuid, OUT remaining integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  p core.packages%ROWTYPE := core.pkg_row(p_id, 'package.write');
  s record;
BEGIN
  SELECT * INTO s FROM core.pkg_state(p);
  IF s.state <> 'active' THEN
    RAISE EXCEPTION 'paket kullanilamaz: %', s.state USING ERRCODE = '55000';
  END IF;
  IF (SELECT count(*) FROM core.package_uses u WHERE u.package_id = p_id AND u.created_at > now() - interval '1 day') >= 50 THEN
    RAISE EXCEPTION 'gunluk kullanim siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.package_uses (owner_id, package_id, delta, note, actor_id)
  VALUES (p.owner_id, p_id, -1, nullif(btrim(p_note), ''), core.current_owner()) RETURNING id INTO use_id;
  remaining := CASE WHEN s.remaining IS NULL THEN NULL ELSE s.remaining - 1 END;
END $$;

-- Yanlış kullanımı geri al (ters kayıt, bir kez).
CREATE OR REPLACE FUNCTION core.pkg_unuse(p_use uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  u core.package_uses%ROWTYPE;
  p core.packages%ROWTYPE;
BEGIN
  SELECT * INTO u FROM core.package_uses x WHERE x.id = p_use;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kullanim bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  p := core.pkg_row(u.package_id, 'package.write');
  IF u.reverses IS NOT NULL OR EXISTS (SELECT 1 FROM core.package_uses r WHERE r.reverses = u.id) THEN
    RAISE EXCEPTION 'zaten geri alindi' USING ERRCODE = '55000';
  END IF;
  INSERT INTO core.package_uses (owner_id, package_id, delta, reverses, actor_id)
  VALUES (p.owner_id, p.id, 1, u.id, core.current_owner());
  RETURN (SELECT remaining FROM core.pkg_state(p));
END $$;

-- Yenile (abonelik): süreli pakette, aynı tanımın bugünkü haliyle, öncekinin bittiği günün ertesinden
-- (süresi geçmişse bugünden) başlayan yeni satış. Bir paket bir kez yenilenir.
CREATE OR REPLACE FUNCTION core.pkg_renew(p_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  p  core.packages%ROWTYPE := core.pkg_row(p_id, 'package.write');
  pl core.package_plans%ROWTYPE;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
BEGIN
  IF p.cancelled_at IS NOT NULL OR p.ends_on IS NULL THEN
    RAISE EXCEPTION 'yalniz sureli paket yenilenir' USING ERRCODE = '55000';
  END IF;
  IF EXISTS (SELECT 1 FROM core.packages x WHERE x.renews = p.id AND x.cancelled_at IS NULL) THEN
    RAISE EXCEPTION 'zaten yenilendi' USING ERRCODE = '55000';
  END IF;
  SELECT * INTO pl FROM core.package_plans x WHERE x.id = p.plan_id AND NOT x.archived;
  IF NOT FOUND THEN   -- tanım kaldırılmışsa satılan paketin kopyasıyla
    pl := ROW(NULL, p.owner_id, p.listing_id, p.name, p.uses, p.days, p.price_kurus, false, now())::core.package_plans;
  END IF;
  RETURN core.pkg_insert(pl, p.customer_name, p.customer_phone, greatest(p.ends_on + 1, v_today), p.id);
END $$;

-- İptal: kalan hak kullanılamaz; satış deftere yazılmadıysa aday düşer (yazıldıysa işletme ters kayıtla düzeltir).
CREATE OR REPLACE FUNCTION core.pkg_cancel(p_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE p core.packages%ROWTYPE := core.pkg_row(p_id, 'package.write');
BEGIN
  IF p.cancelled_at IS NOT NULL THEN
    RAISE EXCEPTION 'zaten iptal' USING ERRCODE = '55000';
  END IF;
  UPDATE core.packages SET cancelled_at = now() WHERE id = p_id;
  PERFORM core.cash_outcome_void('package', p_id);
END $$;

-- Müşteri bağlantısı (yenisi eskisini geçersiz kılar). Paylaşım metni için işletme ve paket adı, müşteri numarası döner.
DROP FUNCTION IF EXISTS core.pkg_link(uuid, bytea);
CREATE FUNCTION core.pkg_link(p_id uuid, p_token_hash bytea, OUT business text, OUT name text, OUT phone text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE p core.packages%ROWTYPE := core.pkg_row(p_id, 'package.write');
BEGIN
  IF p.cancelled_at IS NOT NULL THEN
    RAISE EXCEPTION 'iptal edilmis paket' USING ERRCODE = '55000';
  END IF;
  UPDATE core.packages SET token_hash = p_token_hash WHERE id = p_id;
  SELECT n.name INTO business FROM core.nodes n WHERE n.id = p.listing_id;
  name := p.name; phone := p.customer_phone;
END $$;

-- Liste: tanımlar ve satılan paketler (etkin + son 60 günde biten/iptal), durumlarıyla.
CREATE OR REPLACE FUNCTION core.pkg_plans(p_listing uuid) RETURNS SETOF core.package_plans
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.listing_access(p_listing, 'package.read');
  RETURN QUERY SELECT * FROM core.package_plans x WHERE x.listing_id = p_listing AND NOT x.archived ORDER BY x.created_at;
END $$;

CREATE OR REPLACE FUNCTION core.pkg_list(p_listing uuid, p_limit integer DEFAULT 300)
RETURNS TABLE (id uuid, plan_id uuid, name text, uses integer, days integer, price_kurus bigint, customer_name text,
               customer_phone text, starts_on date, ends_on date, renewed boolean, linked boolean, used integer,
               remaining integer, state text, last_used timestamptz, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  PERFORM core.listing_access(p_listing, 'package.read');
  RETURN QUERY
  SELECT p.id, p.plan_id, p.name, p.uses, p.days, p.price_kurus, p.customer_name, p.customer_phone, p.starts_on, p.ends_on,
         EXISTS (SELECT 1 FROM core.packages r WHERE r.renews = p.id AND r.cancelled_at IS NULL), p.token_hash IS NOT NULL,
         s.used, s.remaining, s.state,
         (SELECT max(u.created_at) FROM core.package_uses u WHERE u.package_id = p.id AND u.delta = -1), p.created_at
    FROM core.packages p CROSS JOIN LATERAL core.pkg_state(p) s
   WHERE p.listing_id = p_listing
     AND (s.state IN ('active', 'upcoming')
          OR greatest(p.created_at, p.cancelled_at, (p.ends_on + 1)::timestamptz,
                      (SELECT max(u.created_at) FROM core.package_uses u WHERE u.package_id = p.id)) > now() - interval '60 days')
   ORDER BY s.state = 'active' DESC, p.ends_on NULLS LAST, p.created_at DESC
   LIMIT greatest(1, least(p_limit, 1000));
END $$;

CREATE OR REPLACE FUNCTION core.pkg_uses(p_id uuid)
RETURNS TABLE (id uuid, delta integer, note text, reversed boolean, created_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE p core.packages%ROWTYPE := core.pkg_row(p_id, 'package.read');
BEGIN
  RETURN QUERY SELECT u.id, u.delta, u.note, EXISTS (SELECT 1 FROM core.package_uses r WHERE r.reverses = u.id), u.created_at
    FROM core.package_uses u WHERE u.package_id = p.id ORDER BY u.created_at DESC LIMIT 200;
END $$;

-- Müşteri (bağlantıyla; oturumsuz): işletme, paket, kalan hak, geçerlilik, kullanım günleri. Numara görünmez.
CREATE OR REPLACE FUNCTION core.pkg_peek(p_token_hash bytea)
RETURNS TABLE (business text, name text, uses integer, used integer, remaining integer, starts_on date, ends_on date,
               state text, used_on date[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, p.name, p.uses, s.used, s.remaining, p.starts_on, p.ends_on, s.state,
         ARRAY(SELECT (u.created_at AT TIME ZONE 'Europe/Istanbul')::date FROM core.package_uses u
                WHERE u.package_id = p.id AND u.delta = -1
                  AND NOT EXISTS (SELECT 1 FROM core.package_uses r WHERE r.reverses = u.id)
                ORDER BY u.created_at DESC LIMIT 50)
    FROM core.packages p JOIN core.nodes n ON n.id = p.listing_id CROSS JOIN LATERAL core.pkg_state(p) s
   WHERE p.token_hash = p_token_hash AND p_token_hash IS NOT NULL AND p.cancelled_at IS NULL
$$;

REVOKE ALL ON FUNCTION core.pkg_state(core.packages), core.pkg_insert(core.package_plans, text, text, date, uuid),
  core.pkg_row(uuid, text), core.pkg_plan_put(uuid, uuid, text, integer, integer, bigint), core.pkg_plan_archive(uuid),
  core.pkg_sell(uuid, text, text, date), core.pkg_use(uuid, text), core.pkg_unuse(uuid), core.pkg_renew(uuid),
  core.pkg_cancel(uuid), core.pkg_link(uuid, bytea), core.pkg_plans(uuid), core.pkg_list(uuid, integer),
  core.pkg_uses(uuid), core.pkg_peek(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.pkg_plan_put(uuid, uuid, text, integer, integer, bigint), core.pkg_plan_archive(uuid),
  core.pkg_sell(uuid, text, text, date), core.pkg_use(uuid, text), core.pkg_unuse(uuid), core.pkg_renew(uuid),
  core.pkg_cancel(uuid), core.pkg_link(uuid, bytea), core.pkg_plans(uuid), core.pkg_list(uuid, integer),
  core.pkg_uses(uuid), core.pkg_peek(bytea) TO n3_app;

COMMIT;
