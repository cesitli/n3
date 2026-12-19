-- =============================================================================
-- N3 | 007 | Telefon doğrulaması (SMS OTP) — Anayasa 15.3-15.6, Sözleşmeler `verify_phone`
-- Gereksinim: 001_core.sql. Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/007_phone_verify.sql
--
-- OTP satırları core.auth_tokens'ta (token_type = 'otp') durur; uygulama RLS altında yazar/okur.
--   meta: {"phone": <numaranın HMAC'i, hex>, "code": <kodun HMAC'i, hex>}. Ham numara ve ham kod saklanmaz.
-- core.identities'e yazma yalnız bu dosyadaki fonksiyonla olur (001: "yazma: tanımlı fonksiyonlar").
-- Fonksiyon, aynı numara için bu sahibin son 10 dakikada TÜKETTİĞİ bir OTP'yi kanıt olarak ister.
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE INDEX IF NOT EXISTS auth_tokens_otp_idx ON core.auth_tokens (owner_id, created_at DESC)
  WHERE token_type = 'otp';

-- Doğrulanan numarayı oturum sahibine bağlar.
--   'linked'   : numara yeni (ya da zaten bu sahibin); misafir doğrulanmış olur, oturumu uzar.
--   'exists'   : numara başka bir hesaba ait; p_switch=false iken hiçbir şey değişmez (Anayasa 15.5: onay ister).
--   'switched' : p_switch=true; o hesaba yeni oturum açılır (ham token'ı uygulama üretir, özeti gelir).
--                Bu tarayıcıdaki misafir verisi TAŞINMAZ (birleştirme sonraki iş).
CREATE OR REPLACE FUNCTION core.link_phone(p_hmac bytea, p_switch boolean DEFAULT false,
                                           p_token_hash bytea DEFAULT NULL,
                                           p_ttl interval DEFAULT interval '180 days')
RETURNS TABLE (o_status text, o_owner_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_hex   text;
  v_other uuid;
BEGIN
  IF v_me IS NULL THEN
    RAISE EXCEPTION 'oturum yok' USING ERRCODE = '28000';
  END IF;
  IF p_hmac IS NULL OR octet_length(p_hmac) <> 32 THEN
    RAISE EXCEPTION 'gecersiz numara ozeti' USING ERRCODE = '22023';
  END IF;
  IF p_ttl > interval '400 days' OR p_ttl <= interval '0' THEN
    RAISE EXCEPTION 'gecersiz omur' USING ERRCODE = '22023';
  END IF;
  v_hex := encode(p_hmac, 'hex');

  -- Kanıt: bu sahip bu numaraya giden kodu son 10 dakikada doğru girdi (ve kanıt henüz harcanmadı).
  IF NOT EXISTS (
       SELECT 1 FROM core.auth_tokens
        WHERE owner_id = v_me AND token_type = 'otp' AND meta ->> 'phone' = v_hex
          AND used_at > now() - interval '10 minutes' AND revoked_at IS NULL) THEN
    RAISE EXCEPTION 'dogrulama yok' USING ERRCODE = '28000';
  END IF;

  SELECT owner_id INTO v_other FROM core.identities
   WHERE kind = 'phone' AND value_hmac = p_hmac
   FOR UPDATE;

  IF v_other IS NULL OR v_other = v_me THEN
    IF v_other IS NULL THEN
      IF EXISTS (SELECT 1 FROM core.identities
                  WHERE owner_id = v_me AND kind = 'phone' AND verified_at IS NOT NULL) THEN
        RAISE EXCEPTION 'hesapta baska dogrulanmis numara var' USING ERRCODE = '23505';
      END IF;
      INSERT INTO core.identities (owner_id, kind, value_hmac, verified_at)
      VALUES (v_me, 'phone', p_hmac, now());
    ELSE
      UPDATE core.identities SET verified_at = now()
       WHERE kind = 'phone' AND value_hmac = p_hmac;
    END IF;
    UPDATE core.nodes SET attributes = attributes || '{"guest": false}'::jsonb
     WHERE id = v_me AND owner_id = v_me;
    UPDATE core.auth_tokens SET expires_at = GREATEST(expires_at, now() + p_ttl)
     WHERE owner_id = v_me AND token_type = 'session' AND revoked_at IS NULL AND expires_at > now();
    -- Kanıt bir kez kullanılır.
    UPDATE core.auth_tokens SET revoked_at = now()
     WHERE owner_id = v_me AND token_type = 'otp' AND meta ->> 'phone' = v_hex AND revoked_at IS NULL;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
    VALUES (v_me, 'user', 'sms', 'inbound', 'phone_verified', '{}'::jsonb, true);
    RETURN QUERY SELECT 'linked'::text, v_me;
    RETURN;
  END IF;

  IF NOT p_switch THEN
    RETURN QUERY SELECT 'exists'::text, NULL::uuid;   -- kimin hesabı olduğu sızmaz
    RETURN;
  END IF;
  IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
    RAISE EXCEPTION 'gecersiz token ozeti' USING ERRCODE = '22023';
  END IF;

  INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, scopes, expires_at)
  VALUES (v_other, p_token_hash, 'session', ARRAY['chat'], now() + p_ttl);
  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = v_me AND token_type = 'otp' AND meta ->> 'phone' = v_hex AND revoked_at IS NULL;
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
  VALUES (v_other, 'user', 'sms', 'inbound', 'session_by_otp', '{}'::jsonb, true);
  RETURN QUERY SELECT 'switched'::text, v_other;
END $$;

REVOKE ALL ON FUNCTION core.link_phone(bytea, boolean, bytea, interval) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.link_phone(bytea, boolean, bytea, interval) TO n3_app;

-- 008 yüklüyse (5 parametreli link_phone) bu dosya yeniden çalıştırıldığında 4 parametreli eski sürüm
-- geri gelmesin: ikisi birlikte dururken uygulamanın çağrısı belirsiz olur ("function is not unique").
DO $$
BEGIN
  IF to_regprocedure('core.link_phone(bytea, boolean, bytea, interval, boolean)') IS NOT NULL THEN
    DROP FUNCTION core.link_phone(bytea, boolean, bytea, interval);
  END IF;
END $$;

RESET ROLE;
COMMIT;
