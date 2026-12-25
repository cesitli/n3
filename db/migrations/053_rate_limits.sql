-- =============================================================================
-- 053 — Paylaşımlı hız sınırı (birden çok uygulama işçisi / sunucu için).
--
-- app/ratelimit.py süreç içi sayaç tutuyordu: 6-8 uvicorn işçisinde her işçinin kendi sayacı olur ve sınır
-- işçi sayısı kadar gevşer (OTP'de IP ve numara sınırı = SMS pompalama riski). N3_RATE_BACKEND=db iken sayaç
-- burada tutulur; süreç içi sayaç ilk süzgeç olarak kalır.
--
-- Kayan pencere sayacı: o anki pencerenin sayısı + bir önceki pencerenin kalan payı. Anahtar uygulamada
-- SHA-256 ile özetlenir (IP, numara özeti, hesap kimliği açık tutulmaz). Tablo UNLOGGED: çökme sonrası boşalır,
-- sayaç kaybı yalnız birkaç dakikalık serbestliktir. Bir günden eski pencereler kendiliğinden silinir.
-- Uygulama tabloyu okuyamaz; yalnız core.rate_hit.
--
-- Çalıştırma (052'den sonra, tekrar çalıştırılabilir):
--   sudo -u postgres psql -p 5436 -d n3_dev -f db/migrations/053_rate_limits.sql
-- =============================================================================
\set ON_ERROR_STOP on
BEGIN;
SET ROLE n3_admin;
SET search_path = core, extensions, pg_catalog;

CREATE UNLOGGED TABLE IF NOT EXISTS core.rate_hits (
  bucket       text        NOT NULL CHECK (length(bucket) BETWEEN 1 AND 40),
  key_hash     bytea       NOT NULL CHECK (octet_length(key_hash) = 32),
  window_s     integer     NOT NULL CHECK (window_s BETWEEN 1 AND 86400),
  window_start timestamptz NOT NULL,
  n            integer     NOT NULL DEFAULT 1,
  PRIMARY KEY (bucket, key_hash, window_s, window_start)
);
CREATE INDEX IF NOT EXISTS rate_hits_start_idx ON core.rate_hits (window_start);
REVOKE ALL ON core.rate_hits FROM PUBLIC;

-- Bir istek sayar; izin verilirse true. p_limit <= 0: sınırsız (yine de sayılmaz).
CREATE OR REPLACE FUNCTION core.rate_hit(p_bucket text, p_key bytea, p_limit integer, p_window_s integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = core, extensions, pg_catalog AS $$
DECLARE
  v_now   double precision := extract(epoch FROM clock_timestamp());
  v_start double precision;
  v_cur   integer;
  v_prev  integer;
BEGIN
  IF p_limit IS NULL OR p_limit <= 0 THEN
    RETURN true;
  END IF;
  IF p_window_s IS NULL OR p_window_s NOT BETWEEN 1 AND 86400 OR octet_length(p_key) <> 32 THEN
    RAISE EXCEPTION 'rate_hit: gecersiz pencere ya da anahtar' USING ERRCODE = '22023';
  END IF;
  v_start := floor(v_now / p_window_s) * p_window_s;
  INSERT INTO core.rate_hits AS r (bucket, key_hash, window_s, window_start)
  VALUES (p_bucket, p_key, p_window_s, to_timestamp(v_start))
  ON CONFLICT (bucket, key_hash, window_s, window_start) DO UPDATE SET n = r.n + 1
  RETURNING r.n INTO v_cur;
  SELECT r.n INTO v_prev FROM core.rate_hits r
   WHERE r.bucket = p_bucket AND r.key_hash = p_key AND r.window_s = p_window_s
     AND r.window_start = to_timestamp(v_start - p_window_s);
  -- Ara sıra temizlik (yaklaşık her 500 çağrıda bir)
  IF random() < 0.002 THEN
    DELETE FROM core.rate_hits WHERE window_start < clock_timestamp() - interval '2 days';
  END IF;
  -- Kayan pencere: önceki pencerenin, şimdiki pencereye taşan payı
  RETURN v_cur + coalesce(v_prev, 0) * (1 - (v_now - v_start) / p_window_s) <= p_limit;
END $$;

REVOKE ALL ON FUNCTION core.rate_hit(text, bytea, integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION core.rate_hit(text, bytea, integer, integer) TO n3_app, n3_worker;

COMMIT;
