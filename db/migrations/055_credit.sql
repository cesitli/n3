-- =============================================================================
-- 055 — Hizmet kredisi defteri ve ödeme kaydı (Anayasa 7).
--
-- Tasarım: "Kredi defteri ve ödeme altyapısı: tasarım notu". Özet:
--   * 1 kredi = 1 TL, KDV dahil; tutarlar kuruş (integer). Her ödeme bir kredi yüklemesidir; "kartla öde" de
--     tam tutarda yükleme + aynı anda harcamadır. Fatura yüklemede kesilir (KDV K. 10/b), sonraki hareketler
--     yeni belge doğurmaz.
--   * Defter yalnız eklenir. Bakiye, blokaj durumu ve parti kalanı satırlardan türetilir.
--   * Parti (lot): her başarılı yükleme. Her satır bir partiye bağlıdır; harcama ve blokaj partilere sırayla
--     dağılır (önce süresi en erken dolan, sonra en eski).
--   * İşlem (op): bir eylem = bir op_id, birden çok satır olabilir. Tekrar koruması işlem düzeyinde.
--   * Blokaj tam olarak bir kez kapanır: harcanır (aynı partide release + spend çifti) ya da çözülür. Süresi
--     geçmiş blokaj harcanamaz (Anayasa 10.3).
--   * Fiyatlar (sahipsiz `price` düğümleri) ve politika (`credit_policy`) veridir; tohum `proposed` yüklenir,
--     iki ayrı finans yöneticisi açar (6.2, 7.9). Tutarı çağıran değil fiyat kuralı belirler: sabit, değerin
--     yüzdesi (alt/üst sınırlı) ya da içeriğe göre (tür, kaynak, usta/uzman). İçerik (basis) kayıttan okunur.
--   * Tanıtım yetkisi (`credit_mandate`, hesabın kendi düğümü): sonuç başına tanıtımda (17.8) işletme her
--     blokajı tek tek onaylamaz; L3 onayı kampanya açılırken bir kez alınır (kalem, fiyat sürümü, aylık bütçe).
--   * Yetkiler: uygulama defter ve ödeme tablolarına yazamaz. Yükleme ve ödeme sonucu yalnız işçi; blokajı
--     harcama/çözme (`credit_hold`, `credit_settle`, `credit_refund`) hiçbir uygulama rolüne verilmez, yalnız
--     SECURITY DEFINER çekirdek fonksiyonlar çağırır.
--
-- 003'teki taslak defter (credit_ledger + credit_spend/release/topup) kullanılmıyordu; boşsa kaldırılıp yeni
-- kurallarla kurulur. Doluysa migration durur. Tablo adı ve owner_id/intent_id korunur (008 ve 040 bakar).
--
-- Hata kodları (SQLSTATE): N3K01 yetersiz kredi, N3K02 geçerli tanıtım yetkisi yok ya da aylık bütçe doldu,
--   N3K03 fiyat aktif değil, N3K04 fiyat değişti (kullanıcının gördüğü tutar güncel değil), N3K05 hesap
--   doğrulanmamış, N3K06 üst sınır aşıldı, N3K07 kredi yükleme kapalı (politika aktif değil).
--
-- Çalıştırma (depo klasöründen, 052'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/055_credit.sql
-- =============================================================================
\set ON_ERROR_STOP on
\set credit `cat db/seed/credit.json`
BEGIN;
-- Ödeme bildirimi rolü: yalnız ödeme sonucu, karta iade sonucu ve fatura durumu. API süreci ödeme kuruluşunun
-- imzalı bildirimini doğruladıktan sonra bu rolle bağlanır (N3_PAYMENTS_DATABASE_URL; giriş:
-- db/roles/create_payments_login.sql). n3_worker'ın diğer yetkilerini taşımaz.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'n3_payments') THEN
    CREATE ROLE n3_payments NOLOGIN NOBYPASSRLS;
  END IF;
END $$;
GRANT USAGE ON SCHEMA core, extensions TO n3_payments;
ALTER ROLE n3_payments SET search_path = core, extensions, pg_catalog;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- ---------------------------------------------------------------------------
-- 0. Taslak defteri kaldır (yalnız boşsa ve eski biçimdeyse)
-- ---------------------------------------------------------------------------
DO $$
BEGIN
  IF to_regclass('core.credit_ledger') IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'core.credit_ledger'::regclass
                                                  AND attname = 'lot_id' AND NOT attisdropped) THEN
    IF EXISTS (SELECT 1 FROM core.credit_ledger) THEN
      RAISE EXCEPTION '055: taslak core.credit_ledger bos degil; elle karar gerekir';
    END IF;
    DROP FUNCTION IF EXISTS core.credit_spend(integer, text, text, uuid, boolean);
    DROP FUNCTION IF EXISTS core.credit_release(uuid);
    DROP FUNCTION IF EXISTS core.credit_topup(uuid, integer, text);
    DROP VIEW IF EXISTS core.credit_balances;
    DROP TABLE core.credit_ledger;
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 1. Ödeme kaydı: ödeme kuruluşu denemesi, durumu ve faturası (değişen durum; defter yalnız eklenir)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.payments (
  id             uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id       uuid NOT NULL REFERENCES core.nodes(id),          -- hesap (kişi ya da kurum); yasal saklama: CASCADE yok
  actor_id       uuid,                                             -- işi yapan kişi (kurum adına)
  psp            text NOT NULL CHECK (psp ~ '^[a-z][a-z0-9_]{1,19}$'),
  merchant_oid   text NOT NULL UNIQUE CHECK (merchant_oid ~ '^[A-Za-z0-9]{8,64}$'),
  amount_kurus   integer NOT NULL CHECK (amount_kurus > 0),
  currency       text NOT NULL DEFAULT 'TRY' CHECK (currency = 'TRY'),
  purpose        text NOT NULL CHECK (purpose IN ('topup', 'topup_spend')),
  spend          jsonb CHECK (spend IS NULL OR jsonb_typeof(spend) = 'object'),
  status         text NOT NULL DEFAULT 'created'
                 CHECK (status IN ('created', 'succeeded', 'failed', 'expired', 'review')),
  psp_ref        text CHECK (psp_ref IS NULL OR length(psp_ref) BETWEEN 1 AND 200),
  paid_kurus     integer CHECK (paid_kurus IS NULL OR paid_kurus >= 0),
  failure        text CHECK (failure IS NULL OR length(failure) <= 300),
  spend_result   text CHECK (spend_result IS NULL OR length(spend_result) <= 200),
  lot_id         uuid,                                             -- başarıda açılan parti
  billing        jsonb NOT NULL CHECK (jsonb_typeof(billing) = 'object' AND pg_column_size(billing) < 4096),
  vat_rate       numeric(5,4) NOT NULL CHECK (vat_rate >= 0 AND vat_rate < 1),
  net_kurus      integer,
  vat_kurus      integer,
  invoice_status text NOT NULL DEFAULT 'none' CHECK (invoice_status IN ('none', 'pending', 'issued', 'failed')),
  invoice_no     text,
  invoice_uuid   uuid,
  invoiced_at    timestamptz,
  refunded_kurus integer NOT NULL DEFAULT 0 CHECK (refunded_kurus >= 0),
  terms_version  text NOT NULL CHECK (length(terms_version) BETWEEN 1 AND 40),
  expires_at     timestamptz NOT NULL,
  settled_at     timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  CHECK (purpose <> 'topup_spend' OR spend IS NOT NULL),
  CHECK (refunded_kurus <= amount_kurus),
  CHECK (status <> 'succeeded' OR (lot_id IS NOT NULL AND paid_kurus IS NOT NULL AND net_kurus IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS payments_owner_idx ON core.payments (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS payments_open_idx ON core.payments (expires_at) WHERE status = 'created';
CREATE INDEX IF NOT EXISTS payments_invoice_idx ON core.payments (settled_at) WHERE invoice_status IN ('pending', 'failed');
DROP TRIGGER IF EXISTS payments_touch ON core.payments;
CREATE TRIGGER payments_touch BEFORE UPDATE ON core.payments
  FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
ALTER TABLE core.payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.payments FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS payments_select ON core.payments;
CREATE POLICY payments_select ON core.payments FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));

-- ---------------------------------------------------------------------------
-- 2. Defter: yalnız eklenir
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.credit_ledger (
  id              uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id        uuid NOT NULL REFERENCES core.nodes(id),         -- hesap; yasal saklama: CASCADE yok
  op_id           uuid NOT NULL,                                   -- bir eylem = bir işlem
  lot_id          uuid NOT NULL,                                   -- parti (topup satırında kendi id'si)
  entry_kind      text NOT NULL CHECK (entry_kind IN ('topup', 'hold', 'release', 'spend', 'refund',
                                                      'card_refund', 'expire', 'adjust')),
  amount_kurus    integer NOT NULL CHECK (amount_kurus <> 0),
  actor_id        uuid,                                            -- işi yapan kişi; sistemse NULL
  price_key       text CHECK (price_key IS NULL OR price_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  price_version   integer,
  ref_kind        text CHECK (ref_kind IS NULL OR ref_kind ~ '^[a-z][a-z0-9_]{1,39}$'),
  ref_id          uuid,
  intent_id       uuid,                                            -- denetim izi: bilerek FK yok
  ref_op_id       uuid,                                            -- release/spend -> blokaj, refund -> harcama, adjust -> iade
  hold_expires_at timestamptz,
  lot_expires_at  timestamptz,                                     -- yalnız topup
  payment_id      uuid REFERENCES core.payments(id),
  idem_key        text CHECK (idem_key IS NULL OR length(idem_key) BETWEEN 1 AND 200),
  reason          text CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 300),
  created_at      timestamptz NOT NULL DEFAULT now(),
  -- Yön: yükleme/çözülme/iade artı; harcama/blokaj/karta iade/süre dolumu eksi; düzeltme iki yönlü.
  CHECK (CASE entry_kind
           WHEN 'topup'       THEN amount_kurus > 0
           WHEN 'release'     THEN amount_kurus > 0
           WHEN 'refund'      THEN amount_kurus > 0
           WHEN 'spend'       THEN amount_kurus < 0
           WHEN 'hold'        THEN amount_kurus < 0
           WHEN 'card_refund' THEN amount_kurus < 0
           WHEN 'expire'      THEN amount_kurus < 0
           ELSE true END),
  CHECK (entry_kind <> 'topup' OR (lot_id = id AND payment_id IS NOT NULL)),
  CHECK (entry_kind <> 'hold' OR hold_expires_at IS NOT NULL),
  CHECK (entry_kind NOT IN ('release', 'refund') OR ref_op_id IS NOT NULL),
  CHECK (entry_kind <> 'card_refund' OR payment_id IS NOT NULL),
  CHECK (entry_kind <> 'adjust' OR reason IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS credit_ledger_owner_idx ON core.credit_ledger (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS credit_ledger_lot_idx ON core.credit_ledger (lot_id);
CREATE INDEX IF NOT EXISTS credit_ledger_op_idx ON core.credit_ledger (op_id);
CREATE INDEX IF NOT EXISTS credit_ledger_idem_idx ON core.credit_ledger (owner_id, idem_key) WHERE idem_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS credit_ledger_ref_idx ON core.credit_ledger (owner_id, price_key, ref_kind, ref_id)
  WHERE entry_kind = 'hold';
CREATE INDEX IF NOT EXISTS credit_ledger_hold_exp_idx ON core.credit_ledger (hold_expires_at) WHERE entry_kind = 'hold';
CREATE INDEX IF NOT EXISTS credit_ledger_closes_idx ON core.credit_ledger (ref_op_id) WHERE ref_op_id IS NOT NULL;
-- Aynı ödeme iki kez kredi üretmez.
CREATE UNIQUE INDEX IF NOT EXISTS credit_ledger_topup_once ON core.credit_ledger (payment_id) WHERE entry_kind = 'topup';
-- Bir blokaj her partide en çok bir kez çözülür ve bir kez harcanır; bir harcama bir kez iade edilir.
CREATE UNIQUE INDEX IF NOT EXISTS credit_ledger_close_once ON core.credit_ledger (ref_op_id, lot_id, entry_kind)
  WHERE entry_kind IN ('release', 'spend', 'refund') AND ref_op_id IS NOT NULL;
DROP TRIGGER IF EXISTS credit_ledger_append_only ON core.credit_ledger;
CREATE TRIGGER credit_ledger_append_only BEFORE UPDATE OR DELETE ON core.credit_ledger
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
ALTER TABLE core.credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.credit_ledger FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS credit_ledger_select ON core.credit_ledger;
CREATE POLICY credit_ledger_select ON core.credit_ledger FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));

REVOKE ALL ON core.credit_ledger, core.payments FROM n3_app, n3_worker;
GRANT SELECT ON core.credit_ledger, core.payments TO n3_app, n3_worker;

-- ---------------------------------------------------------------------------
-- 3. Para düğümleri yalnız çekirdek fonksiyonlarla yazılır (fiyat, politika, tanıtım yetkisi)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.guard_credit_nodes() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF current_user <> 'n3_admin'
     AND ((TG_OP IN ('UPDATE', 'DELETE') AND OLD.kind IN ('price', 'credit_policy', 'credit_mandate'))
       OR (TG_OP IN ('INSERT', 'UPDATE') AND NEW.kind IN ('price', 'credit_policy', 'credit_mandate'))) THEN
    RAISE EXCEPTION 'para dugumleri yalniz cekirdek fonksiyonlarla yazilir' USING ERRCODE = '42501';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS nodes_guard_credit ON core.nodes;
CREATE TRIGGER nodes_guard_credit BEFORE INSERT OR UPDATE OR DELETE ON core.nodes
  FOR EACH ROW EXECUTE FUNCTION core.guard_credit_nodes();

-- Tohum: fiyat kalemleri (tutarsız, proposed) ve politika (proposed). Var olan tutar ve durum korunur.
CREATE OR REPLACE FUNCTION core.credit_seed(p_doc jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_ver text := p_doc #>> '{source,version}';
  v_n   integer := 0;
  r     record;
BEGIN
  IF coalesce(v_ver, '') = '' OR jsonb_typeof(p_doc -> 'prices') <> 'object' OR jsonb_typeof(p_doc -> 'policy') <> 'object' THEN
    RAISE EXCEPTION 'kredi tohumu: surum, fiyatlar ve politika zorunlu' USING ERRCODE = '22023';
  END IF;
  FOR r IN SELECT key, value FROM jsonb_each(p_doc -> 'prices') LOOP
    IF r.key !~ '^[a-z][a-z0-9_]{1,39}$' OR length(btrim(coalesce(r.value ->> 'label', ''))) NOT BETWEEN 1 AND 60
       OR coalesce((r.value ->> 'hold_ttl_hours')::int, 0) NOT BETWEEN 1 AND 2160
       OR jsonb_typeof(coalesce(r.value -> 'mandate', 'false')) <> 'boolean' THEN
      RAISE EXCEPTION 'kredi tohumu: % kalemi gecersiz', r.key USING ERRCODE = '22023';
    END IF;
    INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
    VALUES (NULL, 'price', r.key, 'private', 'proposed', 'seed',
            jsonb_build_object('label', r.value ->> 'label', 'description', r.value ->> 'description',
                               'hold_ttl_hours', (r.value ->> 'hold_ttl_hours')::int, 'version', 0,
                               'mandate', coalesce((r.value ->> 'mandate')::boolean, false),
                               'source_version', v_ver))
    ON CONFLICT (kind, name) WHERE owner_id IS NULL DO UPDATE
      SET attributes = core.nodes.attributes
                       || jsonb_build_object('label', EXCLUDED.attributes ->> 'label',
                                             'description', EXCLUDED.attributes ->> 'description',
                                             'mandate', EXCLUDED.attributes -> 'mandate',
                                             'source_version', v_ver);
    v_n := v_n + 1;
  END LOOP;
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  VALUES (NULL, 'credit_policy', 'default', 'private', 'proposed', 'seed',
          jsonb_build_object('rules', p_doc -> 'policy', 'version', 0, 'source_version', v_ver))
  ON CONFLICT (kind, name) WHERE owner_id IS NULL DO NOTHING;
  RETURN v_n;
END $$;
REVOKE ALL ON FUNCTION core.credit_seed(jsonb) FROM PUBLIC;
SELECT core.credit_seed(:'credit'::jsonb);

-- ---------------------------------------------------------------------------
-- 4. İç yardımcılar (uygulamaya verilmez)
-- ---------------------------------------------------------------------------

-- Hesap kilidi: aynı hesaba aynı anda iki para işlemi olmaz (işlemle biter, PgBouncer işlem modu uyumlu).
CREATE OR REPLACE FUNCTION core.credit_lock(p_owner uuid) RETURNS void
LANGUAGE sql SET search_path = core, extensions, pg_catalog AS $$
  SELECT pg_advisory_xact_lock(hashtextextended('credit:' || p_owner::text, 0))
$$;

-- Aktif politika kuralları (yoksa NULL: yükleme kapalı).
CREATE OR REPLACE FUNCTION core.credit_rules() RETURNS jsonb
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT attributes -> 'rules' FROM core.nodes
   WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default' AND status = 'active'
$$;

-- Fiyat kuralı biçimi (fiyat düğümünde attributes.rule):
--   {"kind":"fixed","amount_kurus":N}
--   {"kind":"percent","bps":1..10000,"min_kurus":a,"max_kurus":b}   değerin yüzdesi; değer yoksa alt sınır
--   {"kind":"by_key","field":"type_key|source|resource","amounts":{"anahtar":N,...},"default_kurus":N|null}
-- Temel (basis), çağıran çekirdek fonksiyonun kayıttan okuduğu içeriktir (istemciden gelmez):
--   {"value_kurus":N|null,"source":"booking|order|...","type_key":"..","resource":"..","items":[".."]}
CREATE OR REPLACE FUNCTION core.credit_rule_valid(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p) = 'object' AND CASE p ->> 'kind'
    WHEN 'fixed' THEN jsonb_typeof(p -> 'amount_kurus') = 'number'
                      AND (p ->> 'amount_kurus')::numeric BETWEEN 1 AND 10000000
                      AND (SELECT count(*) FROM jsonb_object_keys(p)) = 2
    WHEN 'percent' THEN jsonb_typeof(p -> 'bps') = 'number' AND (p ->> 'bps')::numeric BETWEEN 1 AND 10000
                      AND jsonb_typeof(p -> 'min_kurus') = 'number' AND jsonb_typeof(p -> 'max_kurus') = 'number'
                      AND (p ->> 'min_kurus')::numeric >= 1
                      AND (p ->> 'max_kurus')::numeric BETWEEN (p ->> 'min_kurus')::numeric AND 10000000
                      AND (SELECT count(*) FROM jsonb_object_keys(p)) = 4
    WHEN 'by_key' THEN coalesce(p ->> 'field', '') IN ('type_key', 'source', 'resource')
                      AND jsonb_typeof(p -> 'amounts') = 'object'
                      AND (SELECT count(*) FROM jsonb_object_keys(p -> 'amounts')) BETWEEN 1 AND 500
                      AND NOT EXISTS (SELECT 1 FROM jsonb_each(p -> 'amounts') e
                                       WHERE e.key !~ '^[a-z0-9][a-z0-9_.:-]{0,79}$' OR jsonb_typeof(e.value) <> 'number'
                                          OR (e.value #>> '{}')::numeric NOT BETWEEN 1 AND 10000000)
                      AND (jsonb_typeof(p -> 'default_kurus') = 'null'
                           OR (jsonb_typeof(p -> 'default_kurus') = 'number'
                               AND (p ->> 'default_kurus')::numeric BETWEEN 1 AND 10000000))
                      AND (SELECT count(*) FROM jsonb_object_keys(p)) = 4
    ELSE false END
$$;

-- Aktif fiyat kuralından tutar (tam kuruş), sürüm, etiket, blokaj süresi. Kural yoksa ya da temel uymazsa N3K03.
CREATE OR REPLACE FUNCTION core.credit_price_calc(p_key text, p_basis jsonb DEFAULT NULL,
  OUT amount_kurus integer, OUT version integer, OUT label text, OUT hold_ttl_hours integer)
LANGUAGE plpgsql STABLE SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r jsonb;
  v numeric;
BEGIN
  SELECT n.attributes -> 'rule', (n.attributes ->> 'version')::int, n.attributes ->> 'label',
         (n.attributes ->> 'hold_ttl_hours')::int
    INTO r, version, label, hold_ttl_hours
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p_key AND n.status = 'active';
  IF r IS NULL OR NOT coalesce(core.credit_rule_valid(r), false) THEN
    RAISE EXCEPTION 'fiyat aktif degil: %', p_key USING ERRCODE = 'N3K03';
  END IF;
  IF p_basis IS NOT NULL AND jsonb_typeof(p_basis) <> 'object' THEN
    RAISE EXCEPTION 'gecersiz fiyat temeli' USING ERRCODE = '22023';
  END IF;
  CASE r ->> 'kind'
    WHEN 'fixed' THEN
      amount_kurus := (r ->> 'amount_kurus')::int;
    WHEN 'percent' THEN
      IF jsonb_typeof(p_basis -> 'value_kurus') = 'number' AND (p_basis ->> 'value_kurus')::numeric >= 0 THEN
        v := round((p_basis ->> 'value_kurus')::numeric * (r ->> 'bps')::numeric / 10000);
        amount_kurus := least(greatest(v, (r ->> 'min_kurus')::numeric), (r ->> 'max_kurus')::numeric)::int;
      ELSE
        amount_kurus := (r ->> 'min_kurus')::int;               -- değer yoksa alt sınır
      END IF;
    WHEN 'by_key' THEN
      amount_kurus := coalesce((r -> 'amounts' ->> (p_basis ->> (r ->> 'field')))::int,
                               (r ->> 'default_kurus')::int);
  END CASE;
  IF amount_kurus IS NULL OR amount_kurus <= 0 THEN
    RAISE EXCEPTION 'bu icerik icin fiyat yok: %', p_key USING ERRCODE = 'N3K03';
  END IF;
END $$;

-- Hesap kredi işlemi yapabilir mi? Kişi: doğrulanmış telefon (15.3). Kurum: etkin ve işi yapan kişi doğrulanmış.
CREATE OR REPLACE FUNCTION core.credit_account_ok(p_owner uuid, p_actor uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT EXISTS (
    SELECT 1 FROM core.nodes n
     WHERE n.id = p_owner AND n.owner_id = n.id AND n.status = 'active'
       AND NOT coalesce((n.attributes ->> 'guest')::boolean, false)
       AND ((n.kind = 'person' AND EXISTS (SELECT 1 FROM core.identities i
                                            WHERE i.owner_id = n.id AND i.kind = 'phone' AND i.verified_at IS NOT NULL))
         OR (n.kind = 'org' AND (p_actor IS NULL
               OR EXISTS (SELECT 1 FROM core.identities i
                           WHERE i.owner_id = p_actor AND i.kind = 'phone' AND i.verified_at IS NOT NULL)))))
$$;

-- Süresi geçmiş açık blokajları çöz (hesap kilidi altında çağrılır).
CREATE OR REPLACE FUNCTION core.credit_release_expired_for(p_owner uuid) RETURNS integer
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n  integer := 0;
  h    record;
BEGIN
  FOR h IN SELECT DISTINCT l.op_id FROM core.credit_ledger l
            WHERE l.owner_id = p_owner AND l.entry_kind = 'hold' AND l.hold_expires_at <= now()
              AND NOT EXISTS (SELECT 1 FROM core.credit_ledger c WHERE c.ref_op_id = l.op_id
                                 AND c.entry_kind IN ('release', 'spend')) LOOP
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, price_version,
                                    ref_kind, ref_id, intent_id, ref_op_id, reason)
    SELECT l.owner_id, uuidv7(), l.lot_id, 'release', -l.amount_kurus, l.price_key, l.price_version,
           l.ref_kind, l.ref_id, l.intent_id, l.op_id, 'sure doldu'
      FROM core.credit_ledger l WHERE l.op_id = h.op_id AND l.entry_kind = 'hold';
    v_n := v_n + 1;
  END LOOP;
  RETURN v_n;
END $$;

-- Kullanılabilir partiler: kalan > 0, süresi dolmamış; önce süresi en erken dolan, sonra en eski.
CREATE OR REPLACE FUNCTION core.credit_open_lots(p_owner uuid)
RETURNS TABLE (lot_id uuid, remaining bigint, lot_expires_at timestamptz, created_at timestamptz)
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT t.lot_id, s.remaining, t.lot_expires_at, t.created_at
    FROM core.credit_ledger t
    JOIN LATERAL (SELECT sum(l.amount_kurus) AS remaining FROM core.credit_ledger l WHERE l.lot_id = t.lot_id) s ON true
   WHERE t.owner_id = p_owner AND t.entry_kind = 'topup' AND s.remaining > 0
     AND (t.lot_expires_at IS NULL OR t.lot_expires_at > now())
   ORDER BY t.lot_expires_at NULLS LAST, t.created_at, t.lot_id
$$;

-- Kullanılabilir bakiye (hesap kilidi altında, süresi geçmiş blokajlar çözüldükten sonra doğru).
CREATE OR REPLACE FUNCTION core.credit_available(p_owner uuid) RETURNS bigint
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(sum(remaining), 0)::bigint FROM core.credit_open_lots(p_owner)
$$;

-- Tutarı partilere dağıtarak yaz (harcama ya da blokaj). Bakiye yetmezse N3K01. op_id döner.
CREATE OR REPLACE FUNCTION core.credit_take(p_owner uuid, p_kind text, p_amount integer, p_actor uuid,
                                            p_price_key text, p_price_version integer, p_ref_kind text, p_ref_id uuid,
                                            p_intent uuid, p_idem text, p_hold_until timestamptz, p_reason text)
RETURNS uuid
LANGUAGE plpgsql SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_op   uuid := uuidv7();
  v_left integer := p_amount;
  v_take integer;
  l      record;
BEGIN
  IF p_kind NOT IN ('spend', 'hold') OR p_amount IS NULL OR p_amount <= 0 THEN
    RAISE EXCEPTION 'gecersiz kredi islemi' USING ERRCODE = '22023';
  END IF;
  IF core.credit_available(p_owner) < p_amount THEN
    RAISE EXCEPTION 'yetersiz kredi' USING ERRCODE = 'N3K01';
  END IF;
  FOR l IN SELECT * FROM core.credit_open_lots(p_owner) LOOP
    EXIT WHEN v_left = 0;
    v_take := least(v_left::bigint, l.remaining)::int;
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, price_key,
                                    price_version, ref_kind, ref_id, intent_id, idem_key, hold_expires_at, reason)
    VALUES (p_owner, v_op, l.lot_id, p_kind, -v_take, p_actor, p_price_key, p_price_version, p_ref_kind, p_ref_id,
            p_intent, p_idem, CASE WHEN p_kind = 'hold' THEN p_hold_until END, p_reason);
    v_left := v_left - v_take;
  END LOOP;
  IF v_left <> 0 THEN
    RAISE EXCEPTION 'yetersiz kredi' USING ERRCODE = 'N3K01';
  END IF;
  RETURN v_op;
END $$;

-- ---------------------------------------------------------------------------
-- 5. Okuma (uygulama, oturum sahibi)
-- ---------------------------------------------------------------------------

-- Bakiye: kullanılabilir, blokajda, partiler, açık blokajlar. Süresi geçmiş blokaj serbest sayılır (10.3).
CREATE OR REPLACE FUNCTION core.credit_balance() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_rules jsonb := core.credit_rules();
  v_holds jsonb;
  v_lots  jsonb;
  v_held  bigint;
  v_stale bigint;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  WITH open_holds AS (
    SELECT l.op_id, min(l.price_key) AS price_key, min(l.ref_kind) AS ref_kind,
           (array_agg(l.ref_id))[1] AS ref_id, -sum(l.amount_kurus) AS amount_kurus,
           min(l.hold_expires_at) AS expires_at, min(l.created_at) AS created_at
      FROM core.credit_ledger l
     WHERE l.owner_id = v_me AND l.entry_kind = 'hold'
       AND NOT EXISTS (SELECT 1 FROM core.credit_ledger c WHERE c.ref_op_id = l.op_id AND c.entry_kind IN ('release', 'spend'))
     GROUP BY l.op_id)
  SELECT coalesce(sum(amount_kurus) FILTER (WHERE expires_at > now()), 0),
         coalesce(sum(amount_kurus) FILTER (WHERE expires_at <= now()), 0),
         coalesce(jsonb_agg(jsonb_build_object('op_id', op_id, 'price_key', price_key, 'ref_kind', ref_kind,
                                               'ref_id', ref_id, 'amount_kurus', amount_kurus,
                                               'expires_at', expires_at, 'created_at', created_at)
                            ORDER BY created_at) FILTER (WHERE expires_at > now()), '[]')
    INTO v_held, v_stale, v_holds FROM open_holds;
  SELECT coalesce(jsonb_agg(jsonb_build_object(
           'lot_id', t.lot_id, 'remaining_kurus', s.remaining, 'topup_kurus', t.amount_kurus,
           'expires_at', t.lot_expires_at, 'created_at', t.created_at,
           'refundable_until', t.created_at + make_interval(days => coalesce((v_rules ->> 'refund_window_days')::int, 0)),
           'invoice_status', p.invoice_status, 'invoice_no', p.invoice_no)
           ORDER BY t.created_at DESC), '[]')
    INTO v_lots
    FROM core.credit_ledger t
    JOIN core.payments p ON p.id = t.payment_id
    JOIN LATERAL (SELECT sum(l.amount_kurus) AS remaining FROM core.credit_ledger l WHERE l.lot_id = t.lot_id) s ON true
   WHERE t.owner_id = v_me AND t.entry_kind = 'topup';
  RETURN jsonb_build_object(
    'available_kurus', coalesce((SELECT sum(remaining) FROM core.credit_open_lots(v_me)), 0) + v_stale,
    'held_kurus', v_held,
    'holds', v_holds,
    'lots', v_lots,
    'topup_open', v_rules IS NOT NULL,
    'packages_kurus', coalesce(v_rules -> 'packages_kurus', '[]'),
    'refund_window_days', coalesce((v_rules ->> 'refund_window_days')::int, 0),
    'terms_version', v_rules ->> 'terms_version');
END $$;

-- Hareket dökümü: işlem ve tür başına bir satır, yeniden eskiye.
CREATE OR REPLACE FUNCTION core.credit_statement(p_before timestamptz DEFAULT NULL, p_limit integer DEFAULT 50)
RETURNS TABLE (op_id uuid, entry_kind text, amount_kurus bigint, price_key text, ref_kind text, ref_id uuid,
               ref_op_id uuid, reason text, actor_id uuid, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT l.op_id, l.entry_kind, sum(l.amount_kurus)::bigint, min(l.price_key), min(l.ref_kind),
         (array_agg(l.ref_id))[1], (array_agg(l.ref_op_id))[1], min(l.reason), (array_agg(l.actor_id))[1], min(l.created_at)
    FROM core.credit_ledger l
   WHERE l.owner_id = core.current_owner() AND core.current_owner() IS NOT NULL
     AND (p_before IS NULL OR l.created_at < p_before)
   GROUP BY l.op_id, l.entry_kind
   ORDER BY min(l.created_at) DESC, l.op_id DESC
   LIMIT least(greatest(coalesce(p_limit, 50), 1), 200)
$$;

-- Aktif fiyat kalemi ve kuralı (tanıtım yetkisi kartı kuralı gösterir).
CREATE OR REPLACE FUNCTION core.credit_price(p_key text)
RETURNS TABLE (price_key text, rule jsonb, version integer, label text, description text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, n.attributes -> 'rule', (n.attributes ->> 'version')::int, n.attributes ->> 'label',
         n.attributes ->> 'description'
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.name = p_key AND n.status = 'active'
     AND coalesce(core.credit_rule_valid(n.attributes -> 'rule'), false)
$$;

-- Aktif fiyat kalemleri (Kredim ekranı). mandate: kalem kalıcı yetkiyle (her seferinde sormadan) alınabilir.
CREATE OR REPLACE FUNCTION core.credit_prices()
RETURNS TABLE (price_key text, rule jsonb, version integer, label text, description text, mandate boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.name, n.attributes -> 'rule', (n.attributes ->> 'version')::int, n.attributes ->> 'label',
         n.attributes ->> 'description', coalesce((n.attributes ->> 'mandate')::boolean, false)
    FROM core.nodes n
   WHERE n.owner_id IS NULL AND n.kind = 'price' AND n.status = 'active'
     AND coalesce(core.credit_rule_valid(n.attributes -> 'rule'), false)
   ORDER BY n.name
$$;

-- Onay kartı için tutar (çekirdekten, 5.3): kural + işin içeriği. Kart bu tutarı gösterir, onayda geri gönderir.
CREATE OR REPLACE FUNCTION core.credit_quote(p_key text, p_basis jsonb DEFAULT NULL)
RETURNS TABLE (price_key text, amount_kurus integer, version integer, label text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT p_key, c.amount_kurus, c.version, c.label FROM core.credit_price_calc(p_key, p_basis) c
$$;

-- ---------------------------------------------------------------------------
-- 6. Harcama (uygulama, kullanıcının onayından sonra; L3)
-- ---------------------------------------------------------------------------
-- Tutar fiyat kuralından ve işin içeriğinden (p_basis) hesaplanır; kullanıcının gördüğü tutar (p_expected_kurus)
-- güncel değilse N3K04. p_mode: 'spend' hemen harcar, 'hold' sonuca bağlı ayırır (7.6).
-- Aynı p_key ikinci kez gelirse ilk işlem döner.
CREATE OR REPLACE FUNCTION core.credit_charge(p_price_key text, p_expected_kurus integer, p_ref_kind text,
                                              p_ref_id uuid, p_key text, p_mode text DEFAULT 'spend',
                                              p_intent uuid DEFAULT NULL, p_basis jsonb DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_actor uuid := coalesce(core.current_actor(), core.current_owner());
  v_key   text;
  v_op    uuid;
  p       record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_mode NOT IN ('spend', 'hold') OR p_key IS NULL OR length(p_key) NOT BETWEEN 1 AND 120
     OR p_ref_kind IS NULL OR p_ref_kind !~ '^[a-z][a-z0-9_]{1,39}$' OR p_ref_id IS NULL THEN
    RAISE EXCEPTION 'gecersiz harcama' USING ERRCODE = '22023';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  IF p_intent IS NOT NULL AND NOT EXISTS (SELECT 1 FROM core.intents WHERE id = p_intent AND owner_id = v_me) THEN
    RAISE EXCEPTION 'is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_key := 'charge:' || p_key;
  PERFORM core.credit_lock(v_me);
  SELECT l.op_id INTO v_op FROM core.credit_ledger l WHERE l.owner_id = v_me AND l.idem_key = v_key LIMIT 1;
  IF FOUND THEN
    RETURN v_op;
  END IF;
  SELECT * INTO p FROM core.credit_price_calc(p_price_key, p_basis);
  IF p_expected_kurus IS DISTINCT FROM p.amount_kurus THEN
    RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
  END IF;
  PERFORM core.credit_release_expired_for(v_me);
  RETURN core.credit_take(v_me, p_mode, p.amount_kurus, v_actor, p_price_key, p.version, p_ref_kind, p_ref_id,
                          p_intent, v_key,
                          CASE WHEN p_mode = 'hold' THEN now() + make_interval(hours => p.hold_ttl_hours) END, NULL);
END $$;

-- ---------------------------------------------------------------------------
-- 7. Tanıtım yetkisi (hesap sahibi bir kez onaylar; L3) ve iç blokaj arayüzü
-- ---------------------------------------------------------------------------
-- Kart kalemin kuralını (sabit / yüzde / içeriğe göre) ve sürümünü gösterir; onayda sürüm geri gelir.
CREATE OR REPLACE FUNCTION core.credit_mandate_set(p_price_key text, p_expected_version integer,
                                                   p_monthly_budget_kurus integer, p_valid_until timestamptz DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_actor uuid := coalesce(core.current_actor(), core.current_owner());
  v_id    uuid;
  p       record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  SELECT * INTO p FROM core.credit_prices() cp WHERE cp.price_key = p_price_key;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiyat aktif degil: %', p_price_key USING ERRCODE = 'N3K03';
  END IF;
  IF NOT p.mandate THEN
    RAISE EXCEPTION 'bu kalem icin kalici yetki verilmez: %', p_price_key USING ERRCODE = '22023';
  END IF;
  IF p_expected_version IS DISTINCT FROM p.version THEN
    RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
  END IF;
  IF p_monthly_budget_kurus IS NULL OR p_monthly_budget_kurus < 100 OR p_monthly_budget_kurus > 100000000
     OR (p_valid_until IS NOT NULL AND (p_valid_until <= now() OR p_valid_until > now() + interval '400 days')) THEN
    RAISE EXCEPTION 'gecersiz tanitim yetkisi' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(v_me);
  UPDATE core.nodes SET status = 'archived', attributes = attributes || jsonb_build_object('ended_at', now(), 'ended_by', v_actor)
   WHERE owner_id = v_me AND kind = 'credit_mandate' AND name = p_price_key AND status = 'active';
  INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
  VALUES (v_me, 'credit_mandate', p_price_key, 'private', 'active', 'user',
          jsonb_build_object('price_key', p_price_key, 'price_version', p.version, 'rule', p.rule,
                             'monthly_budget_kurus', p_monthly_budget_kurus, 'valid_until', p_valid_until,
                             'approved_by', v_actor, 'approved_at', now()))
  RETURNING id INTO v_id;
  -- Rıza kanıtı (L3 onayı): neyi, hangi fiyata, hangi bütçeyle onayladı.
  INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
  VALUES (v_me, 'user', v_actor, 'credit', 'internal', 'credit_mandate_set',
          jsonb_build_object('mandate_id', v_id, 'price_key', p_price_key, 'price_version', p.version,
                             'rule', p.rule, 'monthly_budget_kurus', p_monthly_budget_kurus,
                             'valid_until', p_valid_until), true);
  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION core.credit_mandate_end(p_price_key text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_actor uuid := coalesce(core.current_actor(), core.current_owner());
  v_n     integer;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  UPDATE core.nodes SET status = 'archived', attributes = attributes || jsonb_build_object('ended_at', now(), 'ended_by', v_actor)
   WHERE owner_id = v_me AND kind = 'credit_mandate' AND name = p_price_key AND status = 'active';
  GET DIAGNOSTICS v_n = ROW_COUNT;
  IF v_n > 0 THEN
    INSERT INTO core.events (owner_id, actor_kind, actor_node_id, channel, direction, kind, payload, verified)
    VALUES (v_me, 'user', v_actor, 'credit', 'internal', 'credit_mandate_end',
            jsonb_build_object('price_key', p_price_key), true);
  END IF;
  RETURN v_n > 0;
END $$;

-- Bu ayın kullanımı (kalem başına): açık blokaj + harcama − iade. Çözülen blokaj sıfırlanır.
CREATE OR REPLACE FUNCTION core.credit_month_use(p_owner uuid, p_price_key text) RETURNS bigint
LANGUAGE sql STABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT coalesce(-sum(l.amount_kurus), 0)::bigint FROM core.credit_ledger l
   WHERE l.owner_id = p_owner AND l.price_key = p_price_key AND l.entry_kind IN ('hold', 'release', 'spend', 'refund')
     AND l.created_at >= date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'
$$;

CREATE OR REPLACE FUNCTION core.credit_mandates()
RETURNS TABLE (id uuid, price_key text, label text, rule jsonb, price_version integer, monthly_budget_kurus integer,
               used_this_month_kurus bigint, valid_until timestamptz, price_changed boolean, approved_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT n.id, n.name, cp.label, n.attributes -> 'rule', (n.attributes ->> 'price_version')::int,
         (n.attributes ->> 'monthly_budget_kurus')::int, core.credit_month_use(n.owner_id, n.name),
         (n.attributes ->> 'valid_until')::timestamptz,
         cp.version IS DISTINCT FROM (n.attributes ->> 'price_version')::int,
         (n.attributes ->> 'approved_at')::timestamptz
    FROM core.nodes n
    LEFT JOIN LATERAL (SELECT * FROM core.credit_price(n.name)) cp ON true
   WHERE n.owner_id = core.current_owner() AND n.kind = 'credit_mandate' AND n.status = 'active'
   ORDER BY n.name
$$;

-- İç: yetkiyle blokaj (sonuç başına tanıtım gibi). Müşterinin oturumunda, hesabın (işletmenin) kredisinden.
-- Tutar, yetkinin onayladığı fiyat kuralından ve işin içeriğinden (p_basis) hesaplanır; çağıran tutar vermez.
-- Aynı (hesap, kalem, ref_kind, ref_id) ikinci çağrıda aynı blokaj kimliği döner.
CREATE OR REPLACE FUNCTION core.credit_hold(p_owner uuid, p_price_key text, p_ref_kind text, p_ref_id uuid,
                                            p_note text, p_basis jsonb DEFAULT NULL,
                                            p_hold_until timestamptz DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_op     uuid;
  v_until  timestamptz;
  p        record;
  m        record;
BEGIN
  IF p_owner IS NULL OR p_ref_kind IS NULL OR p_ref_kind !~ '^[a-z][a-z0-9_]{1,39}$' OR p_ref_id IS NULL
     OR (p_note IS NOT NULL AND (length(p_note) > 300 OR core.has_hidden_chars(p_note)))
     OR (p_basis IS NOT NULL AND (jsonb_typeof(p_basis) <> 'object' OR pg_column_size(p_basis) > 4096)) THEN
    RAISE EXCEPTION 'gecersiz blokaj' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_lock(p_owner);
  SELECT l.op_id INTO v_op FROM core.credit_ledger l
   WHERE l.owner_id = p_owner AND l.entry_kind = 'hold' AND l.price_key = p_price_key
     AND l.ref_kind = p_ref_kind AND l.ref_id = p_ref_id
   LIMIT 1;
  IF FOUND THEN
    RETURN v_op;
  END IF;
  IF NOT core.credit_account_ok(p_owner, NULL) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  SELECT * INTO p FROM core.credit_price_calc(p_price_key, p_basis);
  SELECT (n.attributes ->> 'price_version')::int AS price_version,
         (n.attributes ->> 'monthly_budget_kurus')::int AS budget, (n.attributes ->> 'valid_until')::timestamptz AS valid_until
    INTO m
    FROM core.nodes n
   WHERE n.owner_id = p_owner AND n.kind = 'credit_mandate' AND n.name = p_price_key AND n.status = 'active';
  -- Fiyat kuralı değiştiyse eski onay yeni kurala geçmez: yeniden onay gerekir.
  IF NOT FOUND OR m.price_version IS DISTINCT FROM p.version OR (m.valid_until IS NOT NULL AND m.valid_until <= now()) THEN
    RAISE EXCEPTION 'gecerli tanitim yetkisi yok' USING ERRCODE = 'N3K02';
  END IF;
  IF core.credit_month_use(p_owner, p_price_key) + p.amount_kurus > m.budget THEN
    RAISE EXCEPTION 'aylik tanitim butcesi doldu' USING ERRCODE = 'N3K02';
  END IF;
  v_until := coalesce(p_hold_until, now() + make_interval(hours => p.hold_ttl_hours));
  IF v_until <= now() OR v_until > now() + interval '90 days' THEN
    RAISE EXCEPTION 'gecersiz blokaj suresi' USING ERRCODE = '22023';
  END IF;
  PERFORM core.credit_release_expired_for(p_owner);
  RETURN core.credit_take(p_owner, 'hold', p.amount_kurus, NULL, p_price_key, p.version, p_ref_kind, p_ref_id,
                          NULL, NULL, v_until, nullif(btrim(coalesce(p_note, '')), ''));
END $$;

-- İç: blokajı kapat. p_spend: true harca, false çöz. Tekrar çağrıda yazmaz. Süresi geçmiş blokaj harcanmaz.
-- Dönüş: spent | released | already_spent | already_released | expired_released
CREATE OR REPLACE FUNCTION core.credit_settle(p_hold uuid, p_spend boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
  v_exp   timestamptz;
  v_done  text;
  v_op    uuid := uuidv7();
BEGIN
  IF p_hold IS NULL OR p_spend IS NULL OR (p_reason IS NOT NULL AND length(p_reason) > 300) THEN
    RAISE EXCEPTION 'gecersiz kapatma' USING ERRCODE = '22023';
  END IF;
  SELECT owner_id INTO v_owner FROM core.credit_ledger WHERE op_id = p_hold AND entry_kind = 'hold' LIMIT 1;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'blokaj bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.credit_lock(v_owner);
  SELECT CASE WHEN bool_or(entry_kind = 'spend') THEN 'already_spent' ELSE 'already_released' END INTO v_done
    FROM core.credit_ledger WHERE ref_op_id = p_hold AND entry_kind IN ('release', 'spend') HAVING count(*) > 0;
  IF v_done IS NOT NULL THEN
    RETURN v_done;
  END IF;
  SELECT min(hold_expires_at) INTO v_exp FROM core.credit_ledger WHERE op_id = p_hold AND entry_kind = 'hold';
  -- Çözme her durumda; harcama yalnız süresi geçmemişse (aynı partide release + spend çifti).
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, price_version,
                                  ref_kind, ref_id, intent_id, ref_op_id, reason)
  SELECT l.owner_id, v_op, l.lot_id, 'release', -l.amount_kurus, l.price_key, l.price_version, l.ref_kind, l.ref_id,
         l.intent_id, p_hold, coalesce(nullif(btrim(coalesce(p_reason, '')), ''), CASE WHEN v_exp <= now() THEN 'sure doldu' END)
    FROM core.credit_ledger l WHERE l.op_id = p_hold AND l.entry_kind = 'hold';
  IF v_exp <= now() THEN
    RETURN 'expired_released';
  END IF;
  IF NOT p_spend THEN
    RETURN 'released';
  END IF;
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, price_version,
                                  ref_kind, ref_id, intent_id, ref_op_id, reason)
  SELECT l.owner_id, v_op, l.lot_id, 'spend', l.amount_kurus, l.price_key, l.price_version, l.ref_kind, l.ref_id,
         l.intent_id, p_hold, nullif(btrim(coalesce(p_reason, '')), '')
    FROM core.credit_ledger l WHERE l.op_id = p_hold AND l.entry_kind = 'hold';
  RETURN 'spent';
END $$;

-- İç: harcamayı krediye iade et (haklı itiraz). Harcama işlemi (op) ya da blokajdan harcanmışsa blokaj kimliği.
CREATE OR REPLACE FUNCTION core.credit_refund(p_spend_op uuid, p_reason text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid;
  v_op    uuid;
  v_spend uuid;
BEGIN
  IF p_spend_op IS NULL OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'iade gerekcesi gerekir' USING ERRCODE = '22023';
  END IF;
  -- Blokaj kimliği verildiyse onu harcayan işlemi bul.
  SELECT op_id, owner_id INTO v_spend, v_owner FROM core.credit_ledger
   WHERE entry_kind = 'spend' AND (op_id = p_spend_op OR ref_op_id = p_spend_op) LIMIT 1;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'harcama bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.credit_lock(v_owner);
  SELECT op_id INTO v_op FROM core.credit_ledger WHERE ref_op_id = v_spend AND entry_kind = 'refund' LIMIT 1;
  IF FOUND THEN
    RETURN v_op;
  END IF;
  v_op := uuidv7();
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, price_key, price_version,
                                  ref_kind, ref_id, intent_id, ref_op_id, reason)
  SELECT l.owner_id, v_op, l.lot_id, 'refund', -l.amount_kurus, l.price_key, l.price_version, l.ref_kind, l.ref_id,
         l.intent_id, v_spend, btrim(p_reason)
    FROM core.credit_ledger l WHERE l.op_id = v_spend AND l.entry_kind = 'spend';
  RETURN v_op;
END $$;

-- ---------------------------------------------------------------------------
-- 8. Ödeme: başlat (uygulama), sonuçlandır (işçi, imzalı bildirim doğrulandıktan sonra)
-- ---------------------------------------------------------------------------
-- p_billing: {"kind":"person","name":"..","email":".."} ya da {"kind":"company","name":"..","tax_id":"..","tax_office":".."}
-- p_spend (yalnız topup_spend): {"price_key":"..","expected_kurus":N,"ref_kind":"..","ref_id":"..","key":"..","basis":{..}}
CREATE OR REPLACE FUNCTION core.payment_start(p_psp text, p_merchant_oid text, p_amount_kurus integer,
                                              p_billing jsonb, p_spend jsonb DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_actor  uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules  jsonb := core.credit_rules();
  v_day    timestamptz := date_trunc('day', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_month  timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_id     uuid;
  v_bal    bigint;
  v_pend   bigint;
  p        record;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  IF NOT core.credit_account_ok(v_me, core.current_actor()) THEN
    RAISE EXCEPTION 'kredi icin dogrulanmis hesap gerekir' USING ERRCODE = 'N3K05';
  END IF;
  IF p_psp IS NULL OR p_psp !~ '^[a-z][a-z0-9_]{1,19}$' OR p_merchant_oid IS NULL OR p_merchant_oid !~ '^[A-Za-z0-9]{8,64}$'
     OR p_amount_kurus IS NULL OR p_amount_kurus <= 0 THEN
    RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
  END IF;
  -- Fatura bilgisi: asgari (bireyde TCKN istenmez), kurumda unvan + 10 haneli VKN + vergi dairesi.
  IF jsonb_typeof(p_billing) IS DISTINCT FROM 'object' OR core.has_hidden_chars(p_billing::text)
     OR length(btrim(coalesce(p_billing ->> 'name', ''))) NOT BETWEEN 2 AND 200
     OR coalesce(p_billing ->> 'kind', '') NOT IN ('person', 'company')
     OR (p_billing ->> 'kind' = 'company' AND (coalesce(p_billing ->> 'tax_id', '') !~ '^[0-9]{10}$'
                                              OR length(btrim(coalesce(p_billing ->> 'tax_office', ''))) NOT BETWEEN 2 AND 80))
     OR EXISTS (SELECT 1 FROM jsonb_object_keys(p_billing) k
                 WHERE k NOT IN ('kind', 'name', 'email', 'tax_id', 'tax_office', 'address', 'city')) THEN
    RAISE EXCEPTION 'fatura bilgisi gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_spend IS NULL THEN
    -- Yalnız paketler.
    IF NOT (v_rules -> 'packages_kurus') @> to_jsonb(p_amount_kurus) THEN
      RAISE EXCEPTION 'gecersiz paket' USING ERRCODE = '22023';
    END IF;
  ELSE
    -- Yükle ve öde: tutar tam olarak güncel fiyat; kullanıcının gördüğü tutar güncel olmalı.
    IF jsonb_typeof(p_spend) <> 'object' OR coalesce(p_spend ->> 'ref_kind', '') !~ '^[a-z][a-z0-9_]{1,39}$'
       OR (p_spend ->> 'ref_id') IS NULL OR length(coalesce(p_spend ->> 'key', '')) NOT BETWEEN 1 AND 120 THEN
      RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
    END IF;
    PERFORM (p_spend ->> 'ref_id')::uuid;
    IF (p_spend -> 'basis') IS NOT NULL AND jsonb_typeof(p_spend -> 'basis') NOT IN ('object', 'null') THEN
      RAISE EXCEPTION 'gecersiz odeme' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO p FROM core.credit_price_calc(p_spend ->> 'price_key', nullif(p_spend -> 'basis', 'null'::jsonb));
    IF (p_spend ->> 'expected_kurus')::int IS DISTINCT FROM p.amount_kurus OR p_amount_kurus <> p.amount_kurus THEN
      RAISE EXCEPTION 'fiyat degisti' USING ERRCODE = 'N3K04';
    END IF;
  END IF;
  PERFORM core.credit_lock(v_me);
  -- Üst sınırlar (7.8): tek yükleme, günlük, aylık, bakiye. Bekleyen (süresi geçmemiş) denemeler de sayılır.
  SELECT coalesce(sum(amount_kurus) FILTER (WHERE status = 'created' AND expires_at > now()), 0) INTO v_pend
    FROM core.payments WHERE owner_id = v_me;
  v_bal := core.credit_available(v_me);
  IF p_amount_kurus > (v_rules ->> 'max_topup_kurus')::bigint
     OR p_amount_kurus + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                           WHERE owner_id = v_me AND created_at >= v_day
                             AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (v_rules ->> 'daily_topup_kurus')::bigint
     OR p_amount_kurus + (SELECT coalesce(sum(amount_kurus), 0) FROM core.payments
                           WHERE owner_id = v_me AND created_at >= v_month
                             AND (status IN ('succeeded', 'review') OR (status = 'created' AND expires_at > now())))
        > (v_rules ->> 'monthly_topup_kurus')::bigint
     OR v_bal + v_pend + p_amount_kurus > (v_rules ->> 'max_balance_kurus')::bigint THEN
    RAISE EXCEPTION 'yukleme ust siniri asildi' USING ERRCODE = 'N3K06';
  END IF;
  INSERT INTO core.payments (owner_id, actor_id, psp, merchant_oid, amount_kurus, purpose, spend, billing, vat_rate,
                             terms_version, expires_at)
  VALUES (v_me, v_actor, p_psp, p_merchant_oid, p_amount_kurus, CASE WHEN p_spend IS NULL THEN 'topup' ELSE 'topup_spend' END,
          p_spend, p_billing, (v_rules ->> 'vat_rate')::numeric, v_rules ->> 'terms_version',
          now() + make_interval(mins => coalesce((v_rules ->> 'payment_ttl_minutes')::int, 30)))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- İşçi: ödeme kuruluşunun imzalı bildirimi doğrulandıktan sonra. Tekrar gelen bildirim hiçbir şey yazmaz.
-- Dönüş: succeeded | failed | review | duplicate:<durum> | not_found
CREATE OR REPLACE FUNCTION core.payment_settle(p_merchant_oid text, p_ok boolean, p_paid_kurus integer,
                                               p_psp_ref text, p_failure text DEFAULT NULL)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  q        core.payments%ROWTYPE;
  v_rules  jsonb;
  v_lot    uuid := uuidv7();
  v_net    integer;
  v_res    text;
  v_days   integer;
BEGIN
  SELECT * INTO q FROM core.payments WHERE merchant_oid = p_merchant_oid;
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  PERFORM core.credit_lock(q.owner_id);
  SELECT * INTO q FROM core.payments WHERE id = q.id FOR UPDATE;
  -- Süresi dolmuş sayılan denemeye para gelirse yine işlenir (para alınmıştır).
  IF q.status NOT IN ('created', 'expired') THEN
    RETURN 'duplicate:' || q.status;
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    UPDATE core.payments SET status = 'failed', psp_ref = coalesce(p_psp_ref, psp_ref),
           failure = left(coalesce(p_failure, 'basarisiz'), 300), settled_at = now()
     WHERE id = q.id;
    RETURN 'failed';
  END IF;
  IF p_paid_kurus IS DISTINCT FROM q.amount_kurus THEN
    -- Tutar uyuşmazlığı: kredi yazılmaz, yönetici bakar.
    UPDATE core.payments SET status = 'review', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus,
           failure = 'tutar uyusmazligi', settled_at = now()
     WHERE id = q.id;
    RETURN 'review';
  END IF;
  v_net := round(q.amount_kurus / (1 + q.vat_rate))::int;
  v_rules := core.credit_rules();
  v_days := (v_rules ->> 'lot_valid_days')::int;
  INSERT INTO core.credit_ledger (id, owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id,
                                  lot_expires_at, idem_key)
  VALUES (v_lot, q.owner_id, v_lot, v_lot, 'topup', q.amount_kurus, q.actor_id, q.id,
          CASE WHEN v_days IS NOT NULL THEN now() + make_interval(days => v_days) END, 'topup:' || q.id::text);
  UPDATE core.payments SET status = 'succeeded', psp_ref = p_psp_ref, paid_kurus = p_paid_kurus, lot_id = v_lot,
         net_kurus = v_net, vat_kurus = q.amount_kurus - v_net, invoice_status = 'pending', settled_at = now()
   WHERE id = q.id;
  -- Fatura işi (VUK 231/5: 7 gün içinde).
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (q.owner_id, 'invoice_issue', jsonb_build_object('payment_id', q.id));
  -- Yükle ve öde: harcama aynı işlemde; olmazsa kredi hesapta kalır.
  IF q.purpose = 'topup_spend' THEN
    BEGIN
      PERFORM core.credit_take(q.owner_id, 'spend', p.amount_kurus, q.actor_id, q.spend ->> 'price_key', p.version,
                               q.spend ->> 'ref_kind', (q.spend ->> 'ref_id')::uuid, NULL, 'charge:' || (q.spend ->> 'key'),
                               NULL, NULL)
        FROM core.credit_price_calc(q.spend ->> 'price_key', nullif(q.spend -> 'basis', 'null'::jsonb)) p
       WHERE p.amount_kurus = (q.spend ->> 'expected_kurus')::int
         AND NOT EXISTS (SELECT 1 FROM core.credit_ledger l
                          WHERE l.owner_id = q.owner_id AND l.idem_key = 'charge:' || (q.spend ->> 'key'));
      IF FOUND THEN
        v_res := 'spent';
      ELSE
        v_res := 'price_changed_or_done';
      END IF;
    EXCEPTION WHEN SQLSTATE 'N3K01' OR SQLSTATE 'N3K03' THEN
      v_res := 'not_spent:' || SQLSTATE;
    END;
    UPDATE core.payments SET spend_result = v_res WHERE id = q.id;
  END IF;
  RETURN 'succeeded';
END $$;

-- İşçi: süresi çoktan geçmiş, sonuç gelmemiş denemeler (mutabakat ödeme kuruluşuna ayrıca sorar).
CREATE OR REPLACE FUNCTION core.payment_expire_stale() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  WITH x AS (UPDATE core.payments SET status = 'expired'
              WHERE status = 'created' AND expires_at < now() - interval '1 day' RETURNING 1)
  SELECT count(*)::int FROM x
$$;

-- İşçi: fatura kesildi / kesilemedi.
CREATE OR REPLACE FUNCTION core.payment_invoice_set(p_payment uuid, p_ok boolean, p_invoice_no text, p_invoice_uuid uuid)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
BEGIN
  UPDATE core.payments
     SET invoice_status = CASE WHEN p_ok THEN 'issued' ELSE 'failed' END,
         invoice_no = CASE WHEN p_ok THEN left(p_invoice_no, 40) END,
         invoice_uuid = CASE WHEN p_ok THEN p_invoice_uuid END,
         invoiced_at = CASE WHEN p_ok THEN now() END
   WHERE id = p_payment AND status = 'succeeded' AND invoice_status IN ('pending', 'failed');
END $$;

-- ---------------------------------------------------------------------------
-- 9. Karta iade: partinin kullanılmamış kısmı, yalnız o partinin ödemesine (7.1, 7.7)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.card_refund_request(p_lot uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me     uuid := core.current_owner();
  v_actor  uuid := coalesce(core.current_actor(), core.current_owner());
  v_rules  jsonb := core.credit_rules();
  v_month  timestamptz := date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul';
  v_left   bigint;
  v_op     uuid := uuidv7();
  t        core.credit_ledger%ROWTYPE;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF v_rules IS NULL THEN
    RAISE EXCEPTION 'kredi yukleme kapali' USING ERRCODE = 'N3K07';
  END IF;
  PERFORM core.credit_lock(v_me);
  SELECT * INTO t FROM core.credit_ledger WHERE id = p_lot AND owner_id = v_me AND entry_kind = 'topup';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'parti bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF t.created_at + make_interval(days => coalesce((v_rules ->> 'refund_window_days')::int, 0)) < now() THEN
    RAISE EXCEPTION 'iade suresi gecti' USING ERRCODE = 'N3K06';
  END IF;
  IF (SELECT count(DISTINCT op_id) FROM core.credit_ledger
       WHERE owner_id = v_me AND entry_kind = 'card_refund' AND created_at >= v_month)
     >= coalesce((v_rules ->> 'refunds_per_month')::int, 0) THEN
    RAISE EXCEPTION 'aylik iade siniri doldu' USING ERRCODE = 'N3K06';
  END IF;
  PERFORM core.credit_release_expired_for(v_me);
  SELECT sum(amount_kurus) INTO v_left FROM core.credit_ledger WHERE lot_id = p_lot;
  IF v_left <= 0 THEN
    RAISE EXCEPTION 'iade edilecek kredi yok' USING ERRCODE = 'N3K01';
  END IF;
  INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, actor_id, payment_id, idem_key)
  VALUES (v_me, v_op, p_lot, 'card_refund', -v_left::int, v_actor, t.payment_id, 'card_refund:' || v_op::text);
  UPDATE core.payments SET refunded_kurus = refunded_kurus + v_left::int WHERE id = t.payment_id;
  INSERT INTO core.jobs (owner_id, job_type, payload)
  VALUES (v_me, 'psp_refund', jsonb_build_object('payment_id', t.payment_id, 'op_id', v_op, 'amount_kurus', v_left));
  RETURN v_op;
END $$;

-- İşçi: ödeme kuruluşu iadeyi yaptı / yapamadı. Yapamadıysa kredi aynı partiye geri yazılır. Tekrar çağrı yazmaz.
CREATE OR REPLACE FUNCTION core.card_refund_settle(p_op uuid, p_ok boolean, p_psp_ref text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  r core.credit_ledger%ROWTYPE;
BEGIN
  SELECT * INTO r FROM core.credit_ledger WHERE op_id = p_op AND entry_kind = 'card_refund';
  IF NOT FOUND THEN
    RETURN 'not_found';
  END IF;
  PERFORM core.credit_lock(r.owner_id);
  IF EXISTS (SELECT 1 FROM core.events WHERE owner_id = r.owner_id AND channel = 'credit'
                AND external_ref_id = 'card_refund:' || p_op::text) THEN
    RETURN 'duplicate';
  END IF;
  IF NOT coalesce(p_ok, false) THEN
    INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, payment_id, ref_op_id, reason)
    VALUES (r.owner_id, uuidv7(), r.lot_id, 'adjust', -r.amount_kurus, r.payment_id, p_op, 'karta iade yapilamadi');
    UPDATE core.payments SET refunded_kurus = refunded_kurus + r.amount_kurus WHERE id = r.payment_id;
  END IF;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified, external_ref_id)
  VALUES (r.owner_id, 'system', 'credit', 'internal', CASE WHEN p_ok THEN 'card_refund_done' ELSE 'card_refund_failed' END,
          jsonb_build_object('op_id', p_op, 'amount_kurus', -r.amount_kurus, 'psp_ref', left(p_psp_ref, 200)), true,
          'card_refund:' || p_op::text);
  RETURN CASE WHEN p_ok THEN 'done' ELSE 'restored' END;
END $$;

-- ---------------------------------------------------------------------------
-- 10. Zamanlanmış görevler (işçi)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION core.credit_release_expired() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer := 0;
  o   record;
BEGIN
  FOR o IN SELECT DISTINCT l.owner_id FROM core.credit_ledger l
            WHERE l.entry_kind = 'hold' AND l.hold_expires_at <= now()
              AND NOT EXISTS (SELECT 1 FROM core.credit_ledger c WHERE c.ref_op_id = l.op_id
                                 AND c.entry_kind IN ('release', 'spend'))
            LIMIT 1000 LOOP
    PERFORM core.credit_lock(o.owner_id);
    v_n := v_n + core.credit_release_expired_for(o.owner_id);
  END LOOP;
  RETURN v_n;
END $$;

-- Süresi dolan partilerin kalanı (açık blokajlar zaten düşülmüş; sonradan çözülen yine düşer).
CREATE OR REPLACE FUNCTION core.credit_expire_due() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_n integer := 0;
  t   record;
  v_left bigint;
BEGIN
  FOR t IN SELECT id, owner_id FROM core.credit_ledger
            WHERE entry_kind = 'topup' AND lot_expires_at IS NOT NULL AND lot_expires_at <= now()
            ORDER BY lot_expires_at LIMIT 1000 LOOP
    PERFORM core.credit_lock(t.owner_id);
    SELECT sum(amount_kurus) INTO v_left FROM core.credit_ledger WHERE lot_id = t.id;
    IF v_left > 0 THEN
      INSERT INTO core.credit_ledger (owner_id, op_id, lot_id, entry_kind, amount_kurus, reason)
      VALUES (t.owner_id, uuidv7(), t.id, 'expire', -v_left::int, 'gecerlilik suresi doldu');
      v_n := v_n + 1;
    END IF;
  END LOOP;
  RETURN v_n;
END $$;

-- Mutabakat: tutarsızlık listesi (boşsa temiz). Sessiz hata yutma yok (10.4).
CREATE OR REPLACE FUNCTION core.credit_audit()
RETURNS TABLE (check_name text, ref uuid, detail text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
  SELECT 'lot_negative', lot_id, sum(amount_kurus)::text FROM core.credit_ledger GROUP BY lot_id HAVING sum(amount_kurus) < 0
  UNION ALL
  SELECT 'hold_closed_twice', ref_op_id, count(DISTINCT op_id)::text FROM core.credit_ledger
   WHERE entry_kind = 'release' GROUP BY ref_op_id HAVING count(DISTINCT op_id) > 1
  UNION ALL
  SELECT 'spend_without_release', s.ref_op_id, NULL FROM core.credit_ledger s
   WHERE s.entry_kind = 'spend' AND s.ref_op_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM core.credit_ledger r WHERE r.op_id = s.op_id AND r.entry_kind = 'release' AND r.lot_id = s.lot_id)
  UNION ALL
  SELECT 'topup_without_payment', l.id, NULL FROM core.credit_ledger l
    LEFT JOIN core.payments p ON p.id = l.payment_id
   WHERE l.entry_kind = 'topup' AND (p.id IS NULL OR p.status <> 'succeeded' OR p.amount_kurus <> l.amount_kurus
                                     OR p.lot_id IS DISTINCT FROM l.id)
  UNION ALL
  SELECT 'payment_without_topup', p.id, NULL FROM core.payments p
   WHERE p.status = 'succeeded' AND NOT EXISTS (SELECT 1 FROM core.credit_ledger l WHERE l.payment_id = p.id AND l.entry_kind = 'topup')
  UNION ALL
  SELECT 'payment_review', p.id, p.failure FROM core.payments p WHERE p.status = 'review'
  UNION ALL
  SELECT 'invoice_late', p.id, p.invoice_status FROM core.payments p
   WHERE p.status = 'succeeded' AND p.invoice_status IN ('pending', 'failed') AND p.settled_at < now() - interval '6 days'
  UNION ALL
  SELECT 'refund_over_paid', p.id, p.refunded_kurus::text FROM core.payments p WHERE p.refunded_kurus > coalesce(p.paid_kurus, 0)
$$;

-- ---------------------------------------------------------------------------
-- 11. Yönetim (finans): fiyat ve politika dört göz; harcama iadesi; rapor
-- ---------------------------------------------------------------------------
-- Öneri: bir finans yöneticisi önerir, başka bir finans yöneticisi açar. Her adım denetim izine yazılır.
CREATE OR REPLACE FUNCTION core.admin_price_propose(p_key text, p_rule jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  IF NOT coalesce(core.credit_rule_valid(p_rule), false)
     OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gecersiz fiyat onerisi' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rule', p_rule, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status IN ('proposed', 'active');
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiyat kalemi bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'price.propose', 'price', NULL, btrim(p_reason),
                               jsonb_build_object('key', p_key, 'rule', p_rule));
END $$;

CREATE OR REPLACE FUNCTION core.admin_price_decide(p_key text, p_accept boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  n    core.nodes%ROWTYPE;
  v_v  integer;
BEGIN
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'price' AND name = p_key FOR UPDATE;
  IF NOT FOUND OR NOT n.attributes ? 'pending' THEN
    RAISE EXCEPTION 'bekleyen fiyat onerisi yok' USING ERRCODE = 'P0002';
  END IF;
  IF (n.attributes #>> '{pending,by}')::uuid = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli' USING ERRCODE = '42501';
  END IF;
  IF NOT coalesce(p_accept, false) THEN
    UPDATE core.nodes SET attributes = attributes - 'pending' WHERE id = n.id;
    PERFORM core.admin_write_log(v_me, 'price.reject', 'price', n.id, p_reason, jsonb_build_object('key', p_key));
    RETURN 'rejected';
  END IF;
  v_v := coalesce((n.attributes ->> 'version')::int, 0) + 1;
  UPDATE core.nodes SET status = 'active',
         attributes = (attributes - 'pending') || jsonb_build_object(
           'rule', n.attributes #> '{pending,rule}', 'version', v_v,
           'approved_by', jsonb_build_array(n.attributes #>> '{pending,by}', v_me), 'approved_at', now())
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'price.activate', 'price', n.id, p_reason,
                               jsonb_build_object('key', p_key, 'version', v_v,
                                                  'rule', n.attributes #> '{pending,rule}'));
  RETURN 'active';
END $$;

-- Fiyat kalemini kapat (yeni ücret alınmaz; açık blokajlar kendi kurallarıyla kapanır). Tek yönetici yeter.
CREATE OR REPLACE FUNCTION core.admin_price_close(p_key text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  UPDATE core.nodes SET status = 'proposed' WHERE owner_id IS NULL AND kind = 'price' AND name = p_key AND status = 'active';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'aktif fiyat yok' USING ERRCODE = 'P0002';
  END IF;
  PERFORM core.admin_write_log(v_me, 'price.close', 'price', NULL, p_reason, jsonb_build_object('key', p_key));
END $$;

-- Politika: aynı dört göz. Kurallar doğrulanır (bilinmeyen alan yok, türler doğru).
CREATE OR REPLACE FUNCTION core.credit_rules_valid(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = core, extensions, pg_catalog AS $$
  SELECT jsonb_typeof(p) = 'object'
     AND NOT EXISTS (SELECT 1 FROM jsonb_object_keys(p) k WHERE k NOT IN (
           'packages_kurus', 'max_topup_kurus', 'daily_topup_kurus', 'monthly_topup_kurus', 'max_balance_kurus',
           'refund_window_days', 'refunds_per_month', 'lot_valid_days', 'vat_rate', 'terms_version',
           'payment_ttl_minutes', 'hold_default_hours'))
     AND jsonb_typeof(p -> 'packages_kurus') = 'array'
     AND jsonb_array_length(p -> 'packages_kurus') BETWEEN 1 AND 8
     AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p -> 'packages_kurus') e
                      WHERE jsonb_typeof(e) <> 'number' OR (e #>> '{}')::numeric NOT BETWEEN 100 AND 10000000
                         OR (e #>> '{}')::numeric <> floor((e #>> '{}')::numeric))
     AND (p ->> 'max_topup_kurus')::bigint BETWEEN 100 AND 100000000
     AND (p ->> 'daily_topup_kurus')::bigint >= (p ->> 'max_topup_kurus')::bigint
     AND (p ->> 'monthly_topup_kurus')::bigint >= (p ->> 'daily_topup_kurus')::bigint
     AND (p ->> 'max_balance_kurus')::bigint >= (p ->> 'max_topup_kurus')::bigint
     AND (p ->> 'refund_window_days')::int BETWEEN 0 AND 3650
     AND (p ->> 'refunds_per_month')::int BETWEEN 0 AND 100
     AND (jsonb_typeof(p -> 'lot_valid_days') = 'null' OR (p ->> 'lot_valid_days')::int BETWEEN 30 AND 3650)
     AND (p ->> 'vat_rate')::numeric >= 0 AND (p ->> 'vat_rate')::numeric < 1
     AND length(coalesce(p ->> 'terms_version', '')) BETWEEN 1 AND 40
     AND (p ->> 'payment_ttl_minutes')::int BETWEEN 5 AND 1440
     AND (p ->> 'hold_default_hours')::int BETWEEN 1 AND 2160
$$;

CREATE OR REPLACE FUNCTION core.admin_credit_policy_propose(p_rules jsonb, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  -- NULL: tohumdan gelen (ya da yürürlükteki) kurallar olduğu gibi önerilir.
  p_rules := coalesce(p_rules, (SELECT attributes -> 'rules' FROM core.nodes
                                 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default'));
  IF NOT coalesce(core.credit_rules_valid(p_rules), false) OR length(btrim(coalesce(p_reason, ''))) NOT BETWEEN 3 AND 300 THEN
    RAISE EXCEPTION 'gecersiz kredi politikasi' USING ERRCODE = '22023';
  END IF;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('pending',
           jsonb_build_object('rules', p_rules, 'by', v_me, 'at', now(), 'reason', btrim(p_reason)))
   WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
  PERFORM core.admin_write_log(v_me, 'credit_policy.propose', 'credit_policy', NULL, btrim(p_reason), jsonb_build_object('rules', p_rules));
END $$;

CREATE OR REPLACE FUNCTION core.admin_credit_policy_decide(p_accept boolean, p_reason text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  n    core.nodes%ROWTYPE;
BEGIN
  SELECT * INTO n FROM core.nodes WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default' FOR UPDATE;
  IF NOT FOUND OR NOT n.attributes ? 'pending' THEN
    RAISE EXCEPTION 'bekleyen politika onerisi yok' USING ERRCODE = 'P0002';
  END IF;
  IF (n.attributes #>> '{pending,by}')::uuid = v_me THEN
    RAISE EXCEPTION 'ikinci onay baska bir yoneticiden gelmeli' USING ERRCODE = '42501';
  END IF;
  IF NOT coalesce(p_accept, false) THEN
    UPDATE core.nodes SET attributes = attributes - 'pending' WHERE id = n.id;
    PERFORM core.admin_write_log(v_me, 'credit_policy.reject', 'credit_policy', n.id, p_reason, '{}');
    RETURN 'rejected';
  END IF;
  UPDATE core.nodes SET status = 'active',
         attributes = (attributes - 'pending') || jsonb_build_object('rules', n.attributes #> '{pending,rules}',
           'version', coalesce((n.attributes ->> 'version')::int, 0) + 1,
           'approved_by', jsonb_build_array(n.attributes #>> '{pending,by}', v_me), 'approved_at', now())
   WHERE id = n.id;
  PERFORM core.admin_write_log(v_me, 'credit_policy.activate', 'credit_policy', n.id, p_reason, '{}');
  RETURN 'active';
END $$;

-- Haklı itiraz: harcamayı krediye iade (tek finans yöneticisi; kullanıcı lehine, kayda geçer).
CREATE OR REPLACE FUNCTION core.admin_credit_refund(p_spend_op uuid, p_reason text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me uuid := core.admin_need('finance');
  v_op uuid;
BEGIN
  v_op := core.credit_refund(p_spend_op, p_reason);
  PERFORM core.admin_write_log(v_me, 'credit.refund', 'credit', p_spend_op, p_reason, jsonb_build_object('op', v_op));
  RETURN v_op;
END $$;

-- Rapor: yükümlülük (toplam bakiye), son 12 ay yükleme hacmi (6493 bildirim eşiği izlenir), ay geliri, bekleyenler.
CREATE OR REPLACE FUNCTION core.admin_credit_report() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_me uuid := core.admin_need('finance');
BEGIN
  RETURN jsonb_build_object(
    'liability_kurus', (SELECT coalesce(sum(amount_kurus), 0) FROM core.credit_ledger),
    'topup_12m_kurus', (SELECT coalesce(sum(amount_kurus), 0) FROM core.credit_ledger
                         WHERE entry_kind = 'topup' AND created_at >= now() - interval '12 months'),
    'spend_month_kurus', (SELECT coalesce(-sum(amount_kurus), 0) FROM core.credit_ledger
                           WHERE entry_kind IN ('spend', 'refund')
                             AND created_at >= date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'),
    'card_refund_month_kurus', (SELECT coalesce(-sum(amount_kurus), 0) FROM core.credit_ledger
                                 WHERE entry_kind IN ('card_refund', 'adjust') AND payment_id IS NOT NULL
                                   AND created_at >= date_trunc('month', now() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'),
    'payments_review', (SELECT count(*) FROM core.payments WHERE status = 'review'),
    'invoices_pending', (SELECT count(*) FROM core.payments WHERE status = 'succeeded' AND invoice_status IN ('pending', 'failed')),
    'audit_issues', (SELECT count(*) FROM core.credit_audit()));
END $$;

-- ---------------------------------------------------------------------------
-- 12. Yetkiler (en az yetki). Önce herkesten alınır, sonra dar verilir.
-- ---------------------------------------------------------------------------
REVOKE ALL ON FUNCTION core.guard_credit_nodes() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_lock(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_rules() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_rule_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_price_calc(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_month_use(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_quote(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_account_ok(uuid, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_release_expired_for(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_open_lots(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_available(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_take(uuid, text, integer, uuid, text, integer, text, uuid, uuid, text, timestamptz, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_balance() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_statement(timestamptz, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_price(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_prices() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_charge(text, integer, text, uuid, text, text, uuid, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_mandate_set(text, integer, integer, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_mandate_end(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_mandates() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_hold(uuid, text, text, uuid, text, jsonb, timestamptz) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_settle(uuid, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_refund(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_start(text, text, integer, jsonb, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_settle(text, boolean, integer, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_expire_stale() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.payment_invoice_set(uuid, boolean, text, uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.card_refund_request(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.card_refund_settle(uuid, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_release_expired() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_expire_due() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_audit() FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_price_propose(text, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_price_decide(text, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_price_close(text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.credit_rules_valid(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_credit_policy_propose(jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_credit_policy_decide(boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_credit_refund(uuid, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.admin_credit_report() FROM PUBLIC;

-- Uygulama (oturum sahibi): okuma, onaylı harcama, tanıtım yetkisi, ödeme başlatma, karta iade isteği, yönetim.
GRANT EXECUTE ON FUNCTION core.credit_balance() TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_statement(timestamptz, integer) TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_price(text) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.credit_prices() TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.credit_charge(text, integer, text, uuid, text, text, uuid, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_quote(text, jsonb) TO n3_app, n3_worker;
GRANT EXECUTE ON FUNCTION core.credit_mandate_set(text, integer, integer, timestamptz) TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_mandate_end(text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.credit_mandates() TO n3_app;
GRANT EXECUTE ON FUNCTION core.payment_start(text, text, integer, jsonb, jsonb) TO n3_app;
GRANT EXECUTE ON FUNCTION core.card_refund_request(uuid) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_price_propose(text, jsonb, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_price_decide(text, boolean, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_price_close(text, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_credit_policy_propose(jsonb, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_credit_policy_decide(boolean, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_credit_refund(uuid, text) TO n3_app;
GRANT EXECUTE ON FUNCTION core.admin_credit_report() TO n3_app;
-- İşçi: ödeme sonucu, iade sonucu, fatura, zamanlanmış görevler, mutabakat.
GRANT EXECUTE ON FUNCTION core.payment_settle(text, boolean, integer, text, text) TO n3_worker, n3_payments;
GRANT EXECUTE ON FUNCTION core.payment_expire_stale() TO n3_worker;
GRANT EXECUTE ON FUNCTION core.payment_invoice_set(uuid, boolean, text, uuid) TO n3_worker, n3_payments;
GRANT EXECUTE ON FUNCTION core.card_refund_settle(uuid, boolean, text) TO n3_worker, n3_payments;
GRANT EXECUTE ON FUNCTION core.credit_release_expired() TO n3_worker;
GRANT EXECUTE ON FUNCTION core.credit_expire_due() TO n3_worker;
GRANT EXECUTE ON FUNCTION core.credit_audit() TO n3_worker;
-- credit_hold, credit_settle, credit_refund: hiçbir uygulama rolüne verilmez (yalnız SECURITY DEFINER çekirdek).

RESET ROLE;
COMMIT;
