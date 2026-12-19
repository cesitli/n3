-- =============================================================================
-- N3 | 008 | Misafir verisini kayıtlı hesaba taşıma (Anayasa 15.5 birleştirme)
-- Gereksinim: 001 ve 007. 003/005 yüklüyse onların tabloları da hesaba katılır.
-- Çalıştırma: sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/008_merge_guest.sql
--
-- Kayıtlı bir numarayla başka cihazdan giren kullanıcı "işlerimi de taşı" derse, o tarayıcıdaki
-- misafir hesabının işleri (talepler, kartlar ve olay geçmişi, hafıza, kendi düğümleri, teklif
-- bağlantıları, randevular) kimlikleri değişmeden kayıtlı hesaba geçer. Yalnız owner_id değişir.
--   - Aynı rol kenarı iki hesapta da varsa (ör. 'personal'), hesabınki kalır; talepler ve hafıza ona bağlanır.
--   - llm_calls misafirde kalır (yalnız maliyet kaydı).
--   - Para (sipariş, kredi defteri) olan misafir birleştirilmez (misafir L3 yapamaz; yine de korunur).
--   - Misafir düğümü silinmez: attributes.merged_into ile işaretlenir, oturumları kapanır.
-- Bileşik (x, owner_id) yabancı anahtarlar DEFERRABLE yapılır: taşıma sırasında geçici tutarsızlık
-- işlem içinde kalır ve fonksiyon dönmeden denetlenir (SET CONSTRAINTS ALL IMMEDIATE).
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

-- Bileşik yabancı anahtarlar: ertelenebilir (varsayılan davranış aynı kalır: INITIALLY IMMEDIATE).
DO $$
DECLARE c record;
BEGIN
  FOR c IN SELECT con.conname, rel.relname
             FROM pg_constraint con
             JOIN pg_class rel ON rel.oid = con.conrelid
             JOIN pg_namespace ns ON ns.oid = rel.relnamespace
            WHERE ns.nspname = 'core' AND con.contype = 'f'
              AND array_length(con.conkey, 1) > 1 AND NOT con.condeferrable LOOP
    EXECUTE format('ALTER TABLE core.%I ALTER CONSTRAINT %I DEFERRABLE INITIALLY IMMEDIATE', c.relname, c.conname);
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION core.merge_guest(p_from uuid, p_to uuid)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  r       record;
  v_new   uuid;
  v_src   uuid;
  v_tgt   uuid;
  v_money boolean := false;
  n_int   integer;
  n_nodes integer;
  n_mem   integer;
  n_book  integer := 0;
BEGIN
  IF p_from IS NULL OR p_to IS NULL OR p_from = p_to THEN
    RAISE EXCEPTION 'gecersiz birlestirme' USING ERRCODE = '22023';
  END IF;
  IF EXISTS (SELECT 1 FROM core.identities WHERE owner_id = p_from AND verified_at IS NOT NULL) THEN
    RAISE EXCEPTION 'dogrulanmis hesap birlestirilemez' USING ERRCODE = '42501';
  END IF;
  IF to_regclass('core.orders') IS NOT NULL THEN
    EXECUTE 'SELECT EXISTS (SELECT 1 FROM core.orders WHERE owner_id = $1 OR seller_owner_id = $1)
                 OR EXISTS (SELECT 1 FROM core.credit_ledger WHERE owner_id = $1)'
      INTO v_money USING p_from;
  END IF;
  IF v_money THEN
    RETURN jsonb_build_object('merged', false, 'reason', 'money');
  END IF;

  SET CONSTRAINTS ALL DEFERRED;

  -- 1) Misafirin kişi düğümüne dokunan kenarlar: hesapta aynısı varsa ona bağla ve sil, yoksa taşı.
  FOR r IN SELECT id, source_id, target_id, role FROM core.edges
            WHERE owner_id = p_from AND (source_id = p_from OR target_id = p_from) LOOP
    v_src := CASE WHEN r.source_id = p_from THEN p_to ELSE r.source_id END;
    v_tgt := CASE WHEN r.target_id = p_from THEN p_to ELSE r.target_id END;
    IF v_src = v_tgt THEN
      v_new := NULL;
    ELSE
      SELECT id INTO v_new FROM core.edges
       WHERE source_id = v_src AND target_id = v_tgt AND role = r.role AND status <> 'revoked' LIMIT 1;
    END IF;
    IF v_new IS NOT NULL THEN
      UPDATE core.intents  SET role_edge_id = v_new WHERE owner_id = p_from AND role_edge_id = r.id;
      UPDATE core.memories SET role_edge_id = v_new WHERE owner_id = p_from AND role_edge_id = r.id;
      DELETE FROM core.edges WHERE id = r.id;
    ELSIF v_src = v_tgt THEN
      UPDATE core.intents  SET role_edge_id = NULL WHERE owner_id = p_from AND role_edge_id = r.id;
      DELETE FROM core.memories WHERE owner_id = p_from AND role_edge_id = r.id;
      DELETE FROM core.edges WHERE id = r.id;
    ELSE
      UPDATE core.edges SET source_id = v_src, target_id = v_tgt WHERE id = r.id;
    END IF;
  END LOOP;

  -- 2) Geri kalan her şey: kimlik aynı, sahip değişir.
  UPDATE core.edges    SET owner_id = p_to WHERE owner_id = p_from;
  UPDATE core.nodes    SET owner_id = p_to WHERE owner_id = p_from AND id <> p_from;
  GET DIAGNOSTICS n_nodes = ROW_COUNT;
  UPDATE core.intents  SET owner_id = p_to WHERE owner_id = p_from;
  GET DIAGNOSTICS n_int = ROW_COUNT;
  UPDATE core.memories SET owner_id = p_to WHERE owner_id = p_from;
  GET DIAGNOSTICS n_mem = ROW_COUNT;
  UPDATE core.events   SET owner_id = p_to WHERE owner_id = p_from;   -- n3_admin: eklenebilir-tablo kuralının bilinçli istisnası
  UPDATE core.jobs     SET owner_id = p_to WHERE owner_id = p_from;
  UPDATE core.auth_tokens SET owner_id = p_to WHERE owner_id = p_from AND token_type = 'magic_link';

  IF to_regclass('core.bookings') IS NOT NULL THEN
    -- Misafirin işletme olarak aldığı istekler ve müşteri olarak yaptığı istekler. Hesabın kendi
    -- sayfasına misafirken yapılmış istek (müşteri = işletme olurdu) misafirde kalır.
    EXECUTE 'UPDATE core.bookings SET owner_id = $2 WHERE owner_id = $1 AND customer_id <> $2' USING p_from, p_to;
    GET DIAGNOSTICS n_book = ROW_COUNT;
    EXECUTE 'UPDATE core.bookings SET customer_id = $2 WHERE customer_id = $1 AND owner_id <> $2' USING p_from, p_to;
  END IF;

  UPDATE core.auth_tokens SET revoked_at = now()
   WHERE owner_id = p_from AND token_type IN ('session','otp') AND revoked_at IS NULL;
  UPDATE core.nodes SET attributes = attributes || jsonb_build_object('merged_into', p_to)
   WHERE id = p_from;

  SET CONSTRAINTS ALL IMMEDIATE;   -- tutarsızlık varsa burada hata verir, hiçbir şey taşınmaz

  INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
  VALUES (p_to, 'user', 'sms', 'internal', 'guest_merged',
          jsonb_build_object('intents', n_int, 'nodes', n_nodes, 'memories', n_mem), true);
  RETURN jsonb_build_object('merged', true, 'intents', n_int, 'nodes', n_nodes, 'memories', n_mem,
                            'bookings', n_book);
END $$;

REVOKE ALL ON FUNCTION core.merge_guest(uuid, uuid) FROM PUBLIC;   -- uygulama doğrudan çağıramaz

-- link_phone: 'switched' yolunda p_merge=true ise misafirin işleri de taşınır.
DROP FUNCTION IF EXISTS core.link_phone(bytea, boolean, bytea, interval);
CREATE OR REPLACE FUNCTION core.link_phone(p_hmac bytea, p_switch boolean DEFAULT false,
                                p_token_hash bytea DEFAULT NULL,
                                p_ttl interval DEFAULT interval '180 days',
                                p_merge boolean DEFAULT false)
RETURNS TABLE (o_status text, o_owner_id uuid, o_merge jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog
AS $$
DECLARE
  v_me    uuid := core.current_owner();
  v_hex   text;
  v_other uuid;
  v_merge jsonb;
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
    UPDATE core.auth_tokens SET revoked_at = now()
     WHERE owner_id = v_me AND token_type = 'otp' AND meta ->> 'phone' = v_hex AND revoked_at IS NULL;
    INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, verified)
    VALUES (v_me, 'user', 'sms', 'inbound', 'phone_verified', '{}'::jsonb, true);
    RETURN QUERY SELECT 'linked'::text, v_me, NULL::jsonb;
    RETURN;
  END IF;

  IF NOT p_switch THEN
    RETURN QUERY SELECT 'exists'::text, NULL::uuid, NULL::jsonb;   -- kimin hesabı olduğu sızmaz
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
  IF p_merge THEN
    v_merge := core.merge_guest(v_me, v_other);
  END IF;
  RETURN QUERY SELECT 'switched'::text, v_other, v_merge;
END $$;

REVOKE ALL ON FUNCTION core.link_phone(bytea, boolean, bytea, interval, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.link_phone(bytea, boolean, bytea, interval, boolean) TO n3_app;

RESET ROLE;
COMMIT;
