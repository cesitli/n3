-- =============================================================================
-- N3 015 testi: ürün kaydı (referans kalem), teklif ve karşılaştırma. Sektöre bağlı değil:
-- barkodlu ürün, marka/model ürünü, kimliği olmayan hizmet türü aynı yapıyla.
-- Çalıştırma (SUPERUSER ile, 001-015 yüklüyken):
--   psql -d n3_test -f db/tests/015_items_test.sql
-- Hiçbir veri bırakmaz (ROLLBACK).
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = core, extensions, pg_catalog;

CREATE FUNCTION pg_temp.expect_error(p_sql text, p_pattern text, p_label text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM !~* p_pattern THEN
      RAISE EXCEPTION 'BASARISIZ (%): beklenmeyen hata: %', p_label, SQLERRM;
    END IF;
    RETURN;
  END;
  RAISE EXCEPTION 'BASARISIZ (%): hata bekleniyordu', p_label;
END $$;
GRANT EXECUTE ON FUNCTION pg_temp.expect_error(text, text, text) TO PUBLIC;

CREATE FUNCTION pg_temp.ok(p boolean, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF p IS NOT TRUE THEN RAISE EXCEPTION 'BASARISIZ: %', p_label; END IF;
END $$;
GRANT EXECUTE ON FUNCTION pg_temp.ok(boolean, text) TO PUBLIC;

-- Yönetici: üç tür. Telefonun kimliği tohumda, gofretinki yok (sonradan model önerir), temizlikte kimlik yok.
SELECT core.catalog_put('type', 't15_telefon', '{"label": "Telefon", "identity": ["marka", "model", "hafiza"]}');
SELECT core.catalog_put('type', 't15_gofret',  '{"label": "Gofret"}');
SELECT core.catalog_put('type', 't15_temizlik', '{"label": "Ev temizliği"}');
INSERT INTO core.nodes (owner_id, kind, name, visibility, status, source, attributes)
VALUES (NULL, 'data_source', 't15_off', 'private', 'active', 'system',
        '{"label": "Open Food Facts", "license": "ODbL", "use": "yalniz urun tanimi; fiyat yok"}');

SET LOCAL ROLE n3_app;

SELECT core.start_guest(sha256(convert_to('i15-A', 'UTF8'))) AS a \gset
SELECT core.start_guest(sha256(convert_to('i15-B', 'UTF8'))) AS b \gset
SELECT core.start_guest(sha256(convert_to('i15-C', 'UTF8'))) AS c \gset
SELECT core.start_guest(sha256(convert_to('i15-D', 'UTF8'))) AS d \gset

-- 1) Oturumsuz ürün kaydı açılmaz.
SELECT set_config('app.owner_id', '', true);
SELECT pg_temp.expect_error($$SELECT core.item_resolve('t15_telefon', '{}')$$, 'oturum', 'oturumsuz');

-- 2) Telefon: aynı ürün farklı kullanıcılardan tek kayıt.
SELECT set_config('app.owner_id', :'a', true);
SELECT core.item_resolve('t15_telefon', '{"marka": {"k": "apple", "label": "Apple"},
  "model": {"k": "iphone13", "label": "iPhone 13"}, "hafiza": {"k": "128gb", "label": "128 GB"}}') AS phone \gset
SELECT set_config('app.owner_id', :'b', true);
SELECT pg_temp.ok(core.item_resolve('t15_telefon', '{"marka": {"k": "apple", "label": "APPLE"},
  "model": {"k": "iphone13", "label": "iphone 13"}, "hafiza": {"k": "128gb", "label": "128gb"}}') = :'phone',
  'ayni urun tek kayit');
SELECT pg_temp.ok((SELECT attributes ->> 'label' FROM core.nodes WHERE id = :'phone') = 'Apple iPhone 13 128 GB',
  'gorunen ad ilk acandan');
SELECT pg_temp.ok((SELECT count(*) FROM core.nodes WHERE kind = 'item' AND name LIKE 't15_telefon:%') = 1, 'tek urun');

-- Kimlik eksik, fazla alan, bağlantı içeren değer reddedilir.
SELECT pg_temp.expect_error($$SELECT core.item_resolve('t15_telefon', '{"marka": {"k": "apple", "label": "Apple"}}')$$,
  'model eksik', 'eksik kimlik');
SELECT pg_temp.expect_error($$SELECT core.item_resolve('t15_telefon', '{"marka": {"k": "apple", "label": "Apple"},
  "model": {"k": "x", "label": "X"}, "hafiza": {"k": "1", "label": "1"}, "renk": {"k": "mavi", "label": "Mavi"}}')$$,
  'degerleri gecersiz', 'fazla alan');
SELECT pg_temp.expect_error($$SELECT core.item_resolve('t15_telefon', '{"marka": {"k": "apple", "label": "www.x.com"},
  "model": {"k": "x", "label": "X"}, "hafiza": {"k": "1", "label": "1"}}')$$, 'marka', 'baglanti etiket');

-- Uygulama ürün kaydını doğrudan yazamaz (platform düğümü).
SELECT pg_temp.expect_error($$INSERT INTO core.nodes (owner_id, kind, name, visibility) VALUES (NULL, 'item', 'x', 'public')$$,
  'row-level security', 'urun dogrudan yazilamaz');

-- 3) Kimliği olmayan türde ürün kaydı açılmaz; model kimlik önerir, ilk öneri tutar.
SELECT pg_temp.expect_error($$SELECT core.item_resolve('t15_gofret', '{"barkod": {"k": "8690504000000", "label": "8690504000000"}}')$$,
  'kimlik alani yok', 'kimliksiz tur');
SELECT pg_temp.ok(core.type_set_identity('t15_gofret', '["barkod"]') = '{barkod}', 'kimlik onerisi');
SELECT pg_temp.ok(core.type_set_identity('t15_gofret', '["marka", "ad"]') = '{barkod}', 'ilk oneri tutar');
SELECT pg_temp.expect_error($$SELECT core.type_set_identity('t15_temizlik', '["A b"]')$$, 'gecersiz', 'bozuk kimlik');
SELECT core.item_resolve('t15_gofret', '{"barkod": {"k": "8690504000000", "label": "8690504000000"}}',
                         'Çikolatalı Gofret 36 g') AS wafer \gset
SELECT pg_temp.ok((SELECT attributes ->> 'label' FROM core.nodes WHERE id = :'wafer') = 'Çikolatalı Gofret 36 g', 'barkodlu ad');
SELECT pg_temp.ok(EXISTS (SELECT 1 FROM core.item_search('t15_gofret', 'cikolatali gofret') WHERE id = :'wafer'), 'benzer arama');
SELECT pg_temp.ok(NOT EXISTS (SELECT 1 FROM core.item_search('t15_telefon', 'cikolatali gofret')), 'arama tur icinde');

-- 4) Teklifler: yalnız çekirdek işleviyle; doğrudan yazmak ve fiyatı sonradan değiştirmek kapalı.
SELECT set_config('app.owner_id', :'a', true);
SELECT pg_temp.expect_error(format($$INSERT INTO core.nodes (owner_id, kind, name, visibility, price_min_try)
  VALUES (%L, 'offer', 'x', 'public', 1)$$, :'a'), 'offer_put', 'teklif dogrudan yazilamaz');
SELECT core.offer_put('t15_telefon', :'phone', 30000, NULL, 'adet', 'Samsun', 'İlkadım', '{"stock": 2}') AS offer_a \gset
SELECT pg_temp.expect_error(format($$UPDATE core.nodes SET price_min_try = 1 WHERE id = %L$$, :'offer_a'),
  'offer_put', 'teklif dogrudan guncellenemez');
-- Aynı satıcı tekrar girerse güncellenir (tek etkin teklif).
SELECT pg_temp.ok(core.offer_put('t15_telefon', :'phone', 29000, NULL, 'adet', 'Samsun', 'İlkadım', '{"stock": 1}') = :'offer_a',
  'ayni satici guncelleme');
SELECT pg_temp.ok((SELECT price_min_try FROM core.nodes WHERE id = :'offer_a') = 29000, 'yeni fiyat');
-- Kimlikli türde ürün kaydı zorunlu; kimliksiz türde ürün verilemez; yanlış türün ürünü olmaz.
SELECT pg_temp.expect_error($$SELECT core.offer_put('t15_telefon', NULL, 100, NULL, 'adet', NULL, NULL)$$,
  'urun kaydina', 'urunsuz teklif');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_temizlik', %L, 100, NULL, 'adet', NULL, NULL)$$, :'phone'),
  'urun kaydi yok', 'kimliksiz turde urun');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_gofret', %L, 100, NULL, 'adet', NULL, NULL)$$, :'phone'),
  'urun kaydina', 'yanlis turun urunu');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_telefon', %L, 0, NULL, 'adet', NULL, NULL)$$, :'phone'),
  'fiyat', 'sifir fiyat');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_telefon', %L, 100, 50, 'adet', NULL, NULL)$$, :'phone'),
  'fiyat', 'ters aralik');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_telefon', %L, 100, NULL, 'Adet!', NULL, NULL)$$, :'phone'),
  'birim', 'birim');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_telefon', %L, 100, NULL, 'adet', NULL, NULL, '{"note": "https://x.co"}')$$, :'phone'),
  'ayrinti', 'not baglanti');
SELECT pg_temp.expect_error(format($$SELECT core.offer_put('t15_telefon', %L, 100, NULL, 'adet', NULL, NULL, '{"iban": "TR1"}')$$, :'phone'),
  'ayrinti', 'bilinmeyen alan');

-- 5) Karşılaştırma: 2 satıcıda "yeterli veri yok", 3'te var; birimler ayrı; süresi geçen sayılmaz.
SELECT set_config('app.owner_id', :'b', true);
SELECT core.offer_put('t15_telefon', :'phone', 31000, 33000, 'adet', 'Samsun', 'Atakum') AS offer_b \gset
SELECT pg_temp.ok((core.offer_compare('t15_telefon', :'phone') #>> '{groups,0,enough}')::boolean = false, '2 satici yetersiz');
SELECT set_config('app.owner_id', :'c', true);
SELECT core.offer_put('t15_telefon', :'phone', 28000, NULL, 'adet', 'İstanbul', 'Kadıköy') AS offer_c \gset
SELECT core.offer_put('t15_telefon', :'phone', 500, NULL, 'gun', 'Samsun', NULL) AS offer_c_rent \gset
SELECT set_config('app.owner_id', '', true);   -- karşılaştırma oturumsuz da okunur
SELECT core.offer_compare('t15_telefon', :'phone') AS cmp \gset
SELECT pg_temp.ok((:'cmp'::jsonb ->> 'label') = 'Apple iPhone 13 128 GB', 'etiket');
SELECT pg_temp.ok((:'cmp'::jsonb -> 'groups' -> 0 ->> 'unit') = 'adet' AND (:'cmp'::jsonb -> 'groups' -> 0 ->> 'n')::int = 3
                  AND (:'cmp'::jsonb -> 'groups' -> 0 ->> 'enough')::boolean
                  AND (:'cmp'::jsonb -> 'groups' -> 0 ->> 'min_try')::int = 28000
                  AND (:'cmp'::jsonb -> 'groups' -> 0 ->> 'max_try')::int = 33000
                  AND (:'cmp'::jsonb -> 'groups' -> 0 ->> 'median_try')::int = 29000, 'adet grubu');
SELECT pg_temp.ok((:'cmp'::jsonb -> 'groups' -> 0 -> 'offers' -> 0 ->> 'id') = :'offer_c', 'en ucuz once');
SELECT pg_temp.ok(NOT (:'cmp'::jsonb -> 'groups' -> 0 -> 'offers' -> 0) ? 'owner_id', 'satici kimligi donmez');
SELECT pg_temp.ok((:'cmp'::jsonb -> 'groups' -> 1 ->> 'unit') = 'gun' AND (:'cmp'::jsonb -> 'groups' -> 1 ->> 'n')::int = 1,
  'gun grubu ayri');
SELECT pg_temp.ok((core.offer_compare('t15_telefon', :'phone', 'Samsun') #>> '{groups,0,n}')::int = 2, 'il suzgeci');
SELECT pg_temp.ok((core.offer_compare('t15_telefon', :'phone', 'Samsun', 'Atakum') #>> '{groups,0,n}')::int = 1, 'ilce suzgeci');

-- Satıcı teklifini kaldırır; başkasınınkini kaldıramaz.
SELECT set_config('app.owner_id', :'a', true);
SELECT pg_temp.ok(NOT core.offer_close(:'offer_b'), 'baskasinin teklifi kapanmaz');
SELECT set_config('app.owner_id', :'b', true);
SELECT pg_temp.ok(core.offer_close(:'offer_b'), 'kendi teklifi kapanir');
SELECT pg_temp.ok((core.offer_compare('t15_telefon', :'phone') #>> '{groups,0,n}')::int = 2, 'kapanan sayilmaz');

-- 6) Kimliği olmayan hizmet: teklif türün kendisine bağlanır.
SELECT set_config('app.owner_id', :'d', true);
SELECT core.offer_put('t15_temizlik', NULL, 2500, 3500, 'is', 'İstanbul', 'Kadıköy', '{"note": "3+1, malzeme dahil"}') AS clean \gset
SELECT pg_temp.ok((core.offer_compare('t15_temizlik') #>> '{groups,0,n}')::int = 1
                  AND (core.offer_compare('t15_temizlik') ->> 'label') = 'Ev temizliği', 'hizmet karsilastirma');
SELECT pg_temp.ok((core.offer_compare('t15_telefon') -> 'groups') = '[]', 'tur ve urun anahtari ayri');

-- 7) Ürün kaydı ve teklif ilan değildir (ilan araması kind=listing).
SELECT pg_temp.ok(NOT EXISTS (SELECT 1 FROM core.nodes WHERE kind = 'listing' AND name LIKE '%iPhone%'), 'ilan degil');

RESET ROLE;

-- 8) Süresi geçen teklif sayılmaz (zamanı yönetici geri alır).
UPDATE core.nodes SET valid_until = now() - interval '1 minute' WHERE id = :'clean';
SELECT pg_temp.ok((core.offer_compare('t15_temizlik') -> 'groups') = '[]', 'suresi gecen');

-- 9) Dış katalog: veri kaynağı kayıtlı olmalı; aynı kaynak kimliği ikinci kez açılmaz; var olan ürünü bulur.
SELECT pg_temp.expect_error($$SELECT core.item_seed('t15_gofret', '{"barkod": {"k": "1234567890123", "label": "1234567890123"}}',
  'X', 'kayitsiz', '1234567890123')$$, 'veri kaynagi', 'kayitsiz kaynak');
SELECT core.item_seed('t15_gofret', '{"barkod": {"k": "8690504000017", "label": "8690504000017"}}',
                      'Fındıklı Gofret', 't15_off', '8690504000017') AS seeded \gset
SELECT pg_temp.ok(core.item_seed('t15_gofret', '{"barkod": {"k": "8690504000017", "label": "8690504000017"}}',
                                 'Başka ad', 't15_off', '8690504000017') = :'seeded', 'ayni kaynak kimligi');
SELECT pg_temp.ok(core.item_seed('t15_gofret', '{"barkod": {"k": "8690504000000", "label": "8690504000000"}}',
                                 'Başka ad', 't15_off', '8690504000000') = :'wafer', 'kullanicinin actigi urun bulunur');
SELECT pg_temp.ok((SELECT price_min_try IS NULL AND source = 't15_off' FROM core.nodes WHERE id = :'seeded'), 'fiyatsiz katalog');

-- 10) Misafir birleşmesi: iki tarafta aynı anahtara teklif varsa taşınan arşivlenir, birleşme durmaz.
SELECT core.merge_guest(:'c', :'a');
SELECT pg_temp.ok((SELECT count(*) FROM core.nodes WHERE owner_id = :'a' AND kind = 'offer' AND status = 'active'
                    AND attributes ->> 'ckey' = 'i:' || :'phone' AND price_unit = 'adet') = 1
                  AND (SELECT status FROM core.nodes WHERE id = :'offer_c') = 'archived'
                  AND (SELECT owner_id FROM core.nodes WHERE id = :'offer_c_rent') = :'a', 'birlesmede tek etkin teklif');

\echo '015 testi: TUMU GECTI'
ROLLBACK;
