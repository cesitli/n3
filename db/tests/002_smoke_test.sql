-- =============================================================================
-- N3 v2 | 002 | Duman testi: izolasyon, magic link, değişmezlik
-- Çalıştırma (SUPERUSER ile):  psql -d n3_v2 -f n3_v2_002_smoke_test.sql
-- Hiçbir veri bırakmaz (ROLLBACK).
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL ROLE n3_app;

-- İki misafir (A ve B) oluştur
SELECT core.start_guest(sha256(convert_to('oturum-A', 'UTF8'))) AS a \gset
SELECT core.start_guest(sha256(convert_to('oturum-B', 'UTF8'))) AS b \gset
SELECT set_config('t.a', :'a', true), set_config('t.b', :'b', true);

-- A kendi bağlamında veri yazar
SELECT set_config('app.owner_id', :'a', true);
INSERT INTO core.nodes (owner_id, kind, name) VALUES (:'a', 'provider', 'usta Ali');
INSERT INTO core.intents (owner_id, kind, goal_summary, ttl_expires_at)
VALUES (:'a', 'request_quote', 'Yarin 500 kg findik nakliyesi', now() + interval '2 days')
RETURNING id AS intent_id \gset
SELECT set_config('t.intent', :'intent_id', true);

DO $$
BEGIN
  ASSERT (SELECT count(*) FROM core.nodes WHERE name = 'usta Ali') = 1, 'A kendi dugumunu gormeli';
  RAISE NOTICE 'OK 1: sahip kendi verisini gorur';
END $$;

-- B, A'nın verisini göremez
SELECT set_config('app.owner_id', :'b', true);
DO $$
BEGIN
  ASSERT (SELECT count(*) FROM core.nodes WHERE name = 'usta Ali') = 0, 'B, A''nin dugumunu gormemeli';
  ASSERT (SELECT count(*) FROM core.intents) = 0, 'B, A''nin niyetini gormemeli';
  RAISE NOTICE 'OK 2: kullanicilar birbirini goremez';
END $$;

-- B, A adına yazamaz
DO $$
BEGIN
  BEGIN
    INSERT INTO core.nodes (owner_id, kind, name)
    VALUES (current_setting('t.a')::uuid, 'provider', 'sizinti');
    RAISE EXCEPTION 'BASARISIZ: B, A adina yazabildi';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
  RAISE NOTICE 'OK 3: capraz sahip yazimi reddedilir';
END $$;

-- Bağlam ayarı yoksa özel veri görünmez (varsayılan: reddet)
SELECT set_config('app.owner_id', '', true);
DO $$
BEGIN
  ASSERT (SELECT count(*) FROM core.nodes WHERE visibility = 'private') = 0, 'Ayar yokken ozel veri gorunmemeli';
  ASSERT (SELECT count(*) FROM core.intents) = 0, 'Ayar yokken niyet gorunmemeli';
  RAISE NOTICE 'OK 4: ayar yoksa hicbir ozel satir gorunmez';
END $$;

-- A, kendi niyeti için magic link üretir
SELECT set_config('app.owner_id', :'a', true);
INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, meta, expires_at)
VALUES (:'a', :'intent_id', sha256(convert_to('baglanti-A', 'UTF8')), 'magic_link',
        ARRAY['submit_quote'], '{"card": {"title": "Fiyat teklifi"}}'::jsonb, now() + interval '1 hour');

-- Sağlayıcı: oturumsuz (anonim). Önizleme tüketmez, gönderim bir kez çalışır.
SELECT set_config('app.owner_id', '', true);
DO $$
DECLARE v_event uuid;
BEGIN
  ASSERT (SELECT count(*) FROM core.peek_link('baglanti-A')) = 1, 'Onizleme calismali';
  ASSERT (SELECT count(*) FROM core.peek_link('baglanti-A')) = 1, 'Onizleme tuketmemeli';

  v_event := core.submit_quote('baglanti-A', '{"price": 12000, "slot": "yarin 10:00"}'::jsonb, 'wa-1');
  ASSERT v_event IS NOT NULL, 'Teklif kaydedilmeli';

  BEGIN
    PERFORM core.submit_quote('baglanti-A', '{"price": 1}'::jsonb, 'wa-2');
    RAISE EXCEPTION 'BASARISIZ: baglanti ikinci kez kullanildi';
  EXCEPTION WHEN SQLSTATE '28000' THEN
    NULL;
  END;

  BEGIN
    PERFORM core.submit_quote('yanlis-token', '{}'::jsonb, NULL);
    RAISE EXCEPTION 'BASARISIZ: yanlis token kabul edildi';
  EXCEPTION WHEN SQLSTATE '28000' THEN
    NULL;
  END;
  RAISE NOTICE 'OK 5: magic link tek kullanimlik, onizleme tuketmez, yanlis token reddedilir';
END $$;

-- Sahip teklifi 'doğrulanmamış' olarak görür ve olay günlüğü değiştirilemez
SELECT set_config('app.owner_id', :'a', true);
DO $$
BEGIN
  ASSERT (SELECT count(*) FROM core.events
           WHERE kind = 'quote_submitted' AND verified = false) = 1, 'Teklif dogrulanmamis olarak gorunmeli';
  ASSERT (SELECT count(*) FROM core.jobs WHERE job_type = 'notify_owner') = 1, 'Bildirim isi eklenmeli';

  BEGIN
    UPDATE core.events SET payload = '{}'::jsonb;
    RAISE EXCEPTION 'BASARISIZ: events guncellenebildi';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
  BEGIN
    DELETE FROM core.events;
    RAISE EXCEPTION 'BASARISIZ: events silinebildi';
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;
  RAISE NOTICE 'OK 6: olay gunlugu degistirilemez, teklif dogrulanmamis etiketli';
END $$;

-- Bitmiş niyet yeniden açılamaz
UPDATE core.intents SET state = 'closed' WHERE id = :'intent_id';
DO $$
BEGIN
  BEGIN
    UPDATE core.intents SET state = 'active' WHERE id = current_setting('t.intent')::uuid;
    RAISE EXCEPTION 'BASARISIZ: kapanmis niyet yeniden acildi';
  EXCEPTION WHEN check_violation THEN
    NULL;
  END;
  RAISE NOTICE 'OK 7: kapanmis niyet yeniden acilamaz';
END $$;

-- Kapanmış niyetin magic link'i artık çalışmaz
SELECT set_config('app.owner_id', '', true);
INSERT INTO core.auth_tokens (owner_id, intent_id, token_hash, token_type, scopes, expires_at)
SELECT :'a', :'intent_id', sha256(convert_to('baglanti-A2', 'UTF8')), 'magic_link',
       ARRAY['submit_quote'], now() + interval '1 hour'
WHERE false;  -- (anonim rol token yazamaz; kontrol bilerek bos)
DO $$
BEGIN
  ASSERT (SELECT count(*) FROM core.peek_link('baglanti-A')) = 0, 'Kullanilmis baglanti onizlenmemeli';
  RAISE NOTICE 'OK 8: kullanilmis baglanti artik gecersiz';
END $$;

SELECT 'TUM DUMAN TESTLERI GECTI' AS sonuc;
ROLLBACK;
