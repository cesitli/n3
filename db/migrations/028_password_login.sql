-- =============================================================================
-- N3 | 028 | Şifreyle giriş: numara bir kez SMS ile doğrulanır, sonra numara + şifre (Anayasa 15.3-15.4)
-- Gereksinim: 007 (ve 008). Tekrar çalıştırılabilir.
-- Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/028_password_login.sql
--
-- core.credentials: hesabın şifresi (uygulama scrypt ile özetler; açık şifre hiçbir yerde tutulmaz),
--   iki aşamalı giriş (şifre + SMS kodu) tercihi, yanlış deneme sayacı ve kilit.
--   Uygulama kendi satırını RLS altında okur/yazar (şifre belirleme, değiştirme, iki aşama).
-- Giriş anında oturum yoktur (kimin hesabı olduğu bilinmez): numara özetinden hesabı bulan ve
-- sonucu yazan iki dar SECURITY DEFINER fonksiyon vardır. Yanlış şifre 5 kez denenirse hesap
-- 15 dakika kilitlenir. İki aşamalı hesapta şifre doğruysa oturum açılmaz; SMS kodu doğrulanınca
-- core.login_2fa açar (kanıt: bu tarayıcının son 10 dakikada doğru girdiği, o hesaba ait giriş kodu).
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE TABLE IF NOT EXISTS core.credentials (
  owner_id      uuid PRIMARY KEY REFERENCES core.nodes(id) ON DELETE CASCADE,
  pw_hash       text NOT NULL CHECK (length(pw_hash) BETWEEN 20 AND 300),
  two_factor    boolean NOT NULL DEFAULT false,
  failed        smallint NOT NULL DEFAULT 0,
  locked_until  timestamptz,
  updated_at    timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE core.credentials FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS credentials_own ON core.credentials;
CREATE POLICY credentials_own ON core.credentials FOR ALL TO n3_app
  USING (owner_id = (SELECT core.current_owner())) WITH CHECK (owner_id = (SELECT core.current_owner()));
GRANT SELECT, INSERT, UPDATE, DELETE ON core.credentials TO n3_app;

-- Numaradan hesabı bulur (yalnız doğrulanmış numara). Şifre özeti uygulamaya döner, doğrulamayı uygulama yapar.
CREATE OR REPLACE FUNCTION core.login_lookup(p_hmac bytea)
RETURNS TABLE (o_owner_id uuid, o_pw_hash text, o_two_factor boolean, o_locked boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
  SELECT i.owner_id, c.pw_hash, coalesce(c.two_factor, false),
         coalesce(c.locked_until > now(), false)
    FROM core.identities i
    LEFT JOIN core.credentials c ON c.owner_id = i.owner_id
   WHERE i.kind = 'phone' AND i.value_hmac = p_hmac AND i.verified_at IS NOT NULL
$$;

-- Şifre denemesinin sonucu. Yanlışsa sayaç artar (5'te 15 dk kilit). Doğruysa sayaç sıfırlanır;
-- p_token_hash verilirse (iki aşama kapalı) hesaba oturum açılır.
CREATE OR REPLACE FUNCTION core.login_result(p_owner uuid, p_ok boolean, p_token_hash bytea, p_ttl interval)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE c core.credentials%ROWTYPE;
BEGIN
  SELECT * INTO c FROM core.credentials WHERE owner_id = p_owner FOR UPDATE;
  IF NOT FOUND OR c.locked_until > now() THEN
    RETURN false;
  END IF;
  IF NOT p_ok THEN
    UPDATE core.credentials
       SET failed = CASE WHEN failed + 1 >= 5 THEN 0 ELSE failed + 1 END,
           locked_until = CASE WHEN failed + 1 >= 5 THEN now() + interval '15 minutes' ELSE locked_until END
     WHERE owner_id = p_owner;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
    VALUES (p_owner, 'user', 'app', 'inbound', 'login_failed', '{}'::jsonb);
    RETURN false;
  END IF;
  UPDATE core.credentials SET failed = 0, locked_until = NULL WHERE owner_id = p_owner;
  IF p_token_hash IS NOT NULL THEN
    IF c.two_factor THEN
      RAISE EXCEPTION 'iki asamali giris acik' USING ERRCODE = '42501';
    END IF;
    IF octet_length(p_token_hash) <> 32 OR p_ttl > interval '400 days' OR p_ttl <= interval '0' THEN
      RAISE EXCEPTION 'gecersiz oturum' USING ERRCODE = '22023';
    END IF;
    INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, scopes, expires_at)
    VALUES (p_owner, p_token_hash, 'session', ARRAY['chat'], now() + p_ttl);
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
    VALUES (p_owner, 'user', 'app', 'inbound', 'login_password', '{}'::jsonb, true);
  END IF;
  RETURN true;
END $$;

-- İki aşamalı girişin ikinci adımı: bu tarayıcının (oturum sahibi) son 10 dakikada doğru girdiği,
-- meta.login = hesap olan kod kanıttır. Kanıt bir kez kullanılır.
CREATE OR REPLACE FUNCTION core.login_2fa(p_token_hash bytea, p_ttl interval)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me  uuid := core.current_owner();
  t     core.auth_tokens%ROWTYPE;
  v_acc uuid;
BEGIN
  IF v_me IS NULL OR p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
     OR p_ttl > interval '400 days' OR p_ttl <= interval '0' THEN
    RAISE EXCEPTION 'gecersiz istek' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO t FROM core.auth_tokens
   WHERE owner_id = v_me AND token_type = 'otp' AND meta ? 'login'
     AND used_at > now() - interval '10 minutes' AND revoked_at IS NULL
   ORDER BY used_at DESC LIMIT 1 FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'dogrulama yok' USING ERRCODE = '28000';
  END IF;
  v_acc := (t.meta ->> 'login')::uuid;
  -- Kod, o hesabın doğrulanmış numarasına gitmiş olmalı
  IF NOT EXISTS (SELECT 1 FROM core.identities
                  WHERE owner_id = v_acc AND kind = 'phone' AND verified_at IS NOT NULL
                    AND encode(value_hmac, 'hex') = t.meta ->> 'phone') THEN
    RAISE EXCEPTION 'dogrulama yok' USING ERRCODE = '28000';
  END IF;
  UPDATE core.auth_tokens SET revoked_at = now() WHERE id = t.id;
  INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, scopes, expires_at, meta)
  VALUES (v_acc, p_token_hash, 'session', ARRAY['chat'], now() + p_ttl, '{"via": "password+otp"}'::jsonb);
  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
  VALUES (v_acc, 'user', 'app', 'inbound', 'login_two_factor', '{}'::jsonb, true);
  RETURN v_acc;
END $$;

REVOKE ALL ON FUNCTION core.login_lookup(bytea) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.login_result(uuid, boolean, bytea, interval) FROM PUBLIC;
REVOKE ALL ON FUNCTION core.login_2fa(bytea, interval) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.login_lookup(bytea) TO n3_app;
GRANT EXECUTE ON FUNCTION core.login_result(uuid, boolean, bytea, interval) TO n3_app;
GRANT EXECUTE ON FUNCTION core.login_2fa(bytea, interval) TO n3_app;

RESET ROLE;
COMMIT;
