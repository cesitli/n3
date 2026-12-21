-- 067 herkese acik kredi teklifi testi: 055 ve 067 kurulduktan sonra, bos (deneme) veritabaninda:
--   psql -f db/tests/067_credit_offer_test.sql
-- Tek islemde calisir ve ROLLBACK ile biter: veri birakmaz. Basarisiz denetim 'FAIL' ile durur.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN;
-- Politika kapali baslar (onceki testlerden acik kalmis olabilir).
SET ROLE n3_admin;
UPDATE core.nodes SET status = 'proposed' WHERE owner_id IS NULL AND kind = 'credit_policy';
RESET ROLE;

-- 1. Oturumsuz uygulama rolu: politika kapaliyken paket ve fiyat gosterilmez.
SET ROLE n3_app;
SELECT set_config('app.owner_id', '', true) \g /dev/null
DO $$ DECLARE o jsonb := core.credit_offer(); BEGIN
  IF (o ->> 'topup_open')::boolean THEN RAISE EXCEPTION 'FAIL: kapali politika acik gorundu'; END IF;
  IF jsonb_array_length(o -> 'packages_kurus') <> 0 THEN RAISE EXCEPTION 'FAIL: onaylanmamis paket gorundu'; END IF;
  RAISE NOTICE 'ok: kapali politikada paket yok';
END $$;
RESET ROLE;

-- 2. Politika acilinca (uygulamada iki finans yoneticisi acar; burada dogrudan) paketler ve kosullar gorunur.
SET ROLE n3_admin;
UPDATE core.nodes SET status = 'active',
       attributes = attributes || jsonb_build_object('rules', '{"packages_kurus":[10000,25000],"max_topup_kurus":500000,
         "daily_topup_kurus":1000000,"monthly_topup_kurus":2500000,"max_balance_kurus":2500000,"refund_window_days":14,
         "refunds_per_month":3,"lot_valid_days":null,"vat_rate":0.20,"terms_version":"deneme-067","payment_ttl_minutes":30,
         "hold_default_hours":720}'::jsonb)
 WHERE owner_id IS NULL AND kind = 'credit_policy' AND name = 'default';
RESET ROLE;
SET ROLE n3_app;
SELECT set_config('app.owner_id', '', true) \g /dev/null
DO $$ DECLARE o jsonb := core.credit_offer(); BEGIN
  IF NOT (o ->> 'topup_open')::boolean THEN RAISE EXCEPTION 'FAIL: acik politika kapali gorundu'; END IF;
  IF o -> 'packages_kurus' <> '[10000,25000]'::jsonb THEN RAISE EXCEPTION 'FAIL: paketler %', o -> 'packages_kurus'; END IF;
  IF (o ->> 'refund_window_days')::int <> 14 OR o ->> 'terms_version' <> 'deneme-067' THEN RAISE EXCEPTION 'FAIL: kosullar'; END IF;
  IF o ? 'daily_topup_kurus' OR o ? 'available_kurus' THEN RAISE EXCEPTION 'FAIL: gereksiz alan'; END IF;
  RAISE NOTICE 'ok: acik politikada paketler ve kosullar gorunur';
END $$;
RESET ROLE;
\echo '067 kredi teklifi testi: tum denetimler gecti'
ROLLBACK;
