-- =============================================================================
-- 022 — Gelir-gider defteri: işletmenin kendi tuttuğu kayıt.
--
-- Bu bir PARA HAREKETİ DEĞİLDİR. Platform para tutmaz, aktarmaz, tahsil etmez (Anayasa 7). Defter yalnız
-- işletmenin kendi beyanıdır: "bugün 1.250 TL kira ödedim", "şu sipariş teslim edildi, 900 TL aldım".
-- Platformun hizmet kredisi defteri (003 core.credit_ledger) ayrıdır ve bununla karışmaz.
--
-- core.cashbook_entries yalnız eklenir (güncellenmez, uygulamanın silme yetkisi yok). Yanlış kayıt ters kayıtla
-- düzeltilir: aynı tutarın eksisi, `reverses` ilk kaydı gösterir; bir kayıt bir kez düzeltilir (Anayasa 7.4
-- ilkesiyle aynı). Tutar kuruş olarak tam sayı tutulur.
--
-- Tutarı model tahmin etmez. Elle kayıtta tutarı işletme yazar. "Deftere yaz" ile işletme platformdaki bir
-- işini kaydeder; tutarı çekirdek o işin kendisinden okur (core.cash_candidates):
--   order    teslim edilen sipariş (shop_orders.total_try: işletmenin fiyatlarıyla hesaplanmış)  → gelir
--   booking  saati geçmiş onaylı randevu / kiralama (hizmetlerin hepsinin fiyatı yazılıysa)       → gelir
--   stock    birim maliyeti yazılmış mal gelişi (020 stock_moves: adet × birim maliyet)            → gider
-- Aynı iş deftere bir kez yazılır (ters kaydı yapılmışsa yeniden yazılabilir).
--
-- Erişim: sayfanın sahibi; ve 016 üyeliği olan, "cashbook.read" (görür) / "cashbook.write" (yazar, düzeltir)
-- izinli üye (muhasebeci yalnız görür). Bütün okuma ve yazma core.cash_* fonksiyonlarından geçer; tek kural.
--
-- Vergi, e-fatura, KDV hesabı yapılmaz (Anayasa 7.11, 12.5): defter mali müşavire verilecek dökümün kaynağıdır.
--
-- Çalıştırma (021'den sonra; tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/022_cashbook.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.cashbook_entries (
  id           uuid PRIMARY KEY DEFAULT uuidv7(),
  owner_id     uuid NOT NULL REFERENCES core.nodes(id) ON DELETE CASCADE,   -- işletme sahibi
  listing_id   uuid NOT NULL,
  kind         text NOT NULL CHECK (kind IN ('income', 'expense')),
  amount_kurus bigint NOT NULL CHECK (amount_kurus <> 0 AND abs(amount_kurus) <= 1000000000),   -- en çok 10 milyon TL
  category     text NOT NULL CHECK (length(category) BETWEEN 1 AND 40),
  note         text CHECK (note IS NULL OR length(note) BETWEEN 1 AND 200),
  occurred_on  date NOT NULL,
  method       text CHECK (method IS NULL OR method IN ('cash', 'card', 'transfer', 'other')),
  source       text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'order', 'booking', 'stock')),
  ref_id       uuid,                                                          -- sipariş / randevu / stok hareketi
  reverses     uuid UNIQUE REFERENCES core.cashbook_entries(id) ON DELETE CASCADE,
  actor_id     uuid,                                                          -- yazan (sahip ya da üye)
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK ((reverses IS NULL) = (amount_kurus > 0)),
  CHECK ((source = 'manual') = (ref_id IS NULL)),
  FOREIGN KEY (listing_id, owner_id) REFERENCES core.nodes (id, owner_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS cashbook_listing_day_idx ON core.cashbook_entries (listing_id, occurred_on DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS cashbook_ref_idx ON core.cashbook_entries (listing_id, source, ref_id) WHERE ref_id IS NOT NULL;

DROP TRIGGER IF EXISTS cashbook_append_only ON core.cashbook_entries;
CREATE TRIGGER cashbook_append_only BEFORE UPDATE ON core.cashbook_entries
  FOR EACH ROW EXECUTE FUNCTION core.forbid_update();   -- 020

ALTER TABLE core.cashbook_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.cashbook_entries FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS cashbook_select ON core.cashbook_entries;
CREATE POLICY cashbook_select ON core.cashbook_entries FOR SELECT TO n3_app, n3_worker
  USING (owner_id = (SELECT core.current_owner()));
GRANT SELECT ON core.cashbook_entries TO n3_app, n3_worker;   -- yazma yalnız fonksiyonlarla

-- Bu kullanıcı bu sayfanın defterinde bu izne sahip mi? Sahip her izne sahiptir; üye 016 kuralıyla
-- (etkin, süresi geçmemiş, izin listesinde). Yoksa hata.
CREATE OR REPLACE FUNCTION core.cash_access(p_listing uuid, p_perm text) RETURNS uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_owner uuid;
BEGIN
  SELECT n.owner_id INTO v_owner FROM core.nodes n WHERE n.id = p_listing AND n.kind = 'listing';
  IF v_me IS NULL OR v_owner IS NULL THEN
    RAISE EXCEPTION 'sayfa bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF v_owner = v_me THEN
    RETURN v_owner;
  END IF;
  IF EXISTS (SELECT 1 FROM core.members m
              WHERE m.listing_id = p_listing AND m.owner_id = v_owner AND m.member_id = v_me AND m.status = 'active'
                AND (m.access_until IS NULL OR m.access_until > now()) AND p_perm = ANY (m.perms)) THEN
    RETURN v_owner;
  END IF;
  RAISE EXCEPTION 'bu islem icin iznin yok' USING ERRCODE = '42501';
END $$;

-- Kayıtlar (dönem içi, yeni → eski). Ters kaydı yapılmış kayıt `reversed` ile işaretli gelir.
CREATE OR REPLACE FUNCTION core.cash_entries(p_listing uuid, p_from date, p_to date, p_limit integer DEFAULT 200)
RETURNS TABLE (id uuid, kind text, amount_kurus bigint, category text, note text, occurred_on date, method text,
               source text, ref_id uuid, reverses uuid, reversed boolean, by_owner boolean, created_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.read');
BEGIN
  RETURN QUERY
  SELECT e.id, e.kind, e.amount_kurus, e.category, e.note, e.occurred_on, e.method, e.source, e.ref_id, e.reverses,
         EXISTS (SELECT 1 FROM core.cashbook_entries r WHERE r.reverses = e.id), e.actor_id = v_owner, e.created_at
    FROM core.cashbook_entries e
   WHERE e.listing_id = p_listing AND e.owner_id = v_owner AND e.occurred_on BETWEEN p_from AND p_to
   ORDER BY e.occurred_on DESC, e.created_at DESC
   LIMIT greatest(1, least(p_limit, 2000));
END $$;

-- Dönem toplamı: tür ve kategori başına (ters kayıtlar düşülmüş net tutar ve kayıt sayısı).
CREATE OR REPLACE FUNCTION core.cash_totals(p_listing uuid, p_from date, p_to date)
RETURNS TABLE (kind text, category text, total_kurus bigint, entries integer)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.read');
BEGIN
  RETURN QUERY
  SELECT e.kind, e.category, sum(e.amount_kurus)::bigint, (count(*) FILTER (WHERE e.reverses IS NULL)
                                                          - count(*) FILTER (WHERE e.reverses IS NOT NULL))::int
    FROM core.cashbook_entries e
   WHERE e.listing_id = p_listing AND e.owner_id = v_owner AND e.occurred_on BETWEEN p_from AND p_to
   GROUP BY 1, 2
  HAVING sum(e.amount_kurus) <> 0
   ORDER BY 1, 3 DESC;
END $$;

-- Ortak yazma (dışarı açılmaz): kural ve sınırlar tek yerde.
CREATE OR REPLACE FUNCTION core.cash_insert(p_owner uuid, p_listing uuid, p_kind text, p_amount bigint, p_category text,
                                            p_on date, p_note text, p_method text, p_source text, p_ref uuid)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_id    uuid;
  v_today date := (now() AT TIME ZONE 'Europe/Istanbul')::date;
BEGIN
  IF p_kind NOT IN ('income', 'expense') OR p_amount IS NULL OR p_amount <= 0 OR p_amount > 1000000000 THEN
    RAISE EXCEPTION 'tutar gecersiz' USING ERRCODE = '22023';
  END IF;
  IF p_on IS NULL OR p_on > v_today + 1 OR p_on < v_today - 730 THEN
    RAISE EXCEPTION 'tarih gecersiz' USING ERRCODE = '22023';
  END IF;
  IF (SELECT count(*) FROM core.cashbook_entries e
       WHERE e.listing_id = p_listing AND e.created_at > now() - interval '1 day') >= 500 THEN
    RAISE EXCEPTION 'gunluk kayit siniri' USING ERRCODE = '54000';
  END IF;
  INSERT INTO core.cashbook_entries (owner_id, listing_id, kind, amount_kurus, category, note, occurred_on, method,
                                     source, ref_id, actor_id)
  VALUES (p_owner, p_listing, p_kind, p_amount, btrim(p_category), nullif(btrim(p_note), ''), p_on, p_method,
          p_source, p_ref, core.current_owner())
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Elle kayıt (sahip ya da cashbook.write izinli üye). Tutar ve tarih işletmenin yazdığıdır.
CREATE OR REPLACE FUNCTION core.cash_add(p_listing uuid, p_kind text, p_amount_kurus bigint, p_category text,
                                         p_occurred_on date, p_note text DEFAULT NULL, p_method text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.write');
BEGIN
  RETURN core.cash_insert(v_owner, p_listing, p_kind, p_amount_kurus, p_category, p_occurred_on, p_note, p_method,
                          'manual', NULL);
END $$;

-- Deftere yazılabilecek işler (son 90 gün, henüz yazılmamış ya da yazılıp ters kaydı yapılmış).
-- Tutar her zaman işin kendisinden: işletmenin fiyatları ya da yazdığı birim maliyet. Fiyatı eksik iş gelmez.
CREATE OR REPLACE FUNCTION core.cash_candidates(p_listing uuid)
RETURNS TABLE (source text, ref_id uuid, kind text, amount_kurus bigint, category text, note text, occurred_on date)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.write');
BEGIN
  RETURN QUERY
  WITH c AS (
    SELECT 'order'::text AS source, o.id AS ref_id, 'income'::text AS kind, o.total_try::bigint * 100 AS amount_kurus,
           'Sipariş'::text AS category,
           left((SELECT string_agg((i ->> 'qty') || ' × ' || (i ->> 'name'), ', ') FROM jsonb_array_elements(o.items) i), 200) AS note,
           (coalesce(o.decided_at, o.created_at) AT TIME ZONE 'Europe/Istanbul')::date AS occurred_on
      FROM core.shop_orders o
     WHERE o.listing_id = p_listing AND o.owner_id = v_owner AND o.status = 'fulfilled' AND o.total_try > 0
       AND coalesce(o.decided_at, o.created_at) > now() - interval '90 days'
    UNION ALL
    SELECT 'booking', b.id, 'income', p.total * 100,
           CASE WHEN b.kind = 'rental' THEN 'Kiralama' ELSE 'Randevu' END,
           left((SELECT string_agg(s ->> 'name', ', ') FROM jsonb_array_elements(b.services) s), 200),
           (b.starts_at AT TIME ZONE 'Europe/Istanbul')::date
      FROM core.bookings b
     CROSS JOIN LATERAL (SELECT round(sum(CASE WHEN jsonb_typeof(s -> 'price_try') = 'number'
                                                THEN (s ->> 'price_try')::numeric END))::bigint AS total,
                                bool_and(jsonb_typeof(s -> 'price_try') = 'number') AS priced
                           FROM jsonb_array_elements(b.services) s) p
     WHERE b.listing_id = p_listing AND b.owner_id = v_owner AND b.status = 'confirmed'
       AND b.ends_at < now() AND b.ends_at > now() - interval '90 days' AND p.priced AND p.total > 0
    UNION ALL
    SELECT 'stock', m.id, 'expense', m.delta::bigint * m.unit_cost_try * 100, 'Mal alımı',
           left(m.delta || ' × ' || m.item, 200), (m.created_at AT TIME ZONE 'Europe/Istanbul')::date
      FROM core.stock_moves m
     WHERE m.listing_id = p_listing AND m.owner_id = v_owner AND m.kind = 'restock'
       AND m.unit_cost_try > 0 AND m.delta > 0 AND m.created_at > now() - interval '90 days'
  )
  SELECT c.* FROM c
   WHERE c.amount_kurus BETWEEN 1 AND 1000000000
     AND NOT EXISTS (SELECT 1 FROM core.cashbook_entries e
                      WHERE e.listing_id = p_listing AND e.source = c.source AND e.ref_id = c.ref_id
                        AND e.reverses IS NULL
                        AND NOT EXISTS (SELECT 1 FROM core.cashbook_entries r WHERE r.reverses = e.id))
   ORDER BY c.occurred_on DESC
   LIMIT 50;
END $$;

-- "Deftere yaz": işi kaydeder; tutar ve tarih çekirdekten (istemci tutar göndermez).
CREATE OR REPLACE FUNCTION core.cash_record(p_listing uuid, p_source text, p_ref uuid, p_method text DEFAULT NULL)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_owner uuid := core.cash_access(p_listing, 'cashbook.write');
  c       record;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('cashbook:' || p_listing::text, 0));
  SELECT * INTO c FROM core.cash_candidates(p_listing) x WHERE x.source = p_source AND x.ref_id = p_ref;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kaydedilecek is bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  RETURN core.cash_insert(v_owner, p_listing, c.kind, c.amount_kurus, c.category, c.occurred_on, c.note, p_method,
                          c.source, c.ref_id);
END $$;

-- Düzeltme: ters kayıt (aynı tarih, kategori ve tür; tutarın eksisi). Bir kayıt bir kez düzeltilir;
-- ters kayıt düzeltilmez (yanlışsa doğrusu yeniden yazılır).
CREATE OR REPLACE FUNCTION core.cash_reverse(p_entry uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  e       core.cashbook_entries%ROWTYPE;
  v_owner uuid;
  v_id    uuid;
BEGIN
  SELECT * INTO e FROM core.cashbook_entries x WHERE x.id = p_entry;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  v_owner := core.cash_access(e.listing_id, 'cashbook.write');
  IF e.owner_id <> v_owner THEN
    RAISE EXCEPTION 'kayit bulunamadi' USING ERRCODE = 'P0002';
  END IF;
  IF e.reverses IS NOT NULL OR EXISTS (SELECT 1 FROM core.cashbook_entries r WHERE r.reverses = e.id) THEN
    RAISE EXCEPTION 'kayit zaten duzeltildi' USING ERRCODE = '55000';
  END IF;
  INSERT INTO core.cashbook_entries (owner_id, listing_id, kind, amount_kurus, category, note, occurred_on, method,
                                     source, ref_id, reverses, actor_id)
  VALUES (e.owner_id, e.listing_id, e.kind, -e.amount_kurus, e.category, e.note, e.occurred_on, e.method,
          e.source, e.ref_id, e.id, core.current_owner())
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- Bu sayfanın defterinde en çok kullanılan kategoriler (kart seçenekleri; statik liste yok, kullanımla büyür).
CREATE OR REPLACE FUNCTION core.cash_categories(p_listing uuid, p_kind text)
RETURNS TABLE (category text, uses integer)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE v_owner uuid := core.cash_access(p_listing, 'cashbook.read');
BEGIN
  RETURN QUERY
  SELECT e.category, count(*)::int FROM core.cashbook_entries e
   WHERE e.listing_id = p_listing AND e.owner_id = v_owner AND e.kind = p_kind AND e.reverses IS NULL
     AND e.created_at > now() - interval '365 days'
   GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 12;
END $$;

REVOKE ALL ON FUNCTION core.cash_access(uuid, text), core.cash_insert(uuid, uuid, text, bigint, text, date, text, text, text, uuid),
  core.cash_entries(uuid, date, date, integer), core.cash_totals(uuid, date, date),
  core.cash_add(uuid, text, bigint, text, date, text, text), core.cash_candidates(uuid),
  core.cash_record(uuid, text, uuid, text), core.cash_reverse(uuid), core.cash_categories(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.cash_entries(uuid, date, date, integer), core.cash_totals(uuid, date, date),
  core.cash_add(uuid, text, bigint, text, date, text, text), core.cash_candidates(uuid),
  core.cash_record(uuid, text, uuid, text), core.cash_reverse(uuid), core.cash_categories(uuid, text) TO n3_app;

COMMIT;
