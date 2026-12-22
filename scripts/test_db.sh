#!/usr/bin/env bash
# Deneme veritabanı: ayrı bir PostgreSQL kümesi kurar ve bütün migration'ları sırayla çalıştırır.
# Var olan bir kümeye ya da veritabanına dokunmaz; klasör doluysa durur.
#
#   scripts/test_db.sh <klasör> <port>              yeni küme
#   scripts/test_db.sh <klasör> <port> <kaynak>     kapalı bir kümenin kopyası (testleri parça parça koşmak için)
#
# Testler rol şifresi değiştirdiği için paralel parçalar aynı kümeyi paylaşamaz; her parçaya bir küme gerekir.
# Gerekenler: postgresql-18, postgresql-18-pgvector, postgresql-18-postgis-3. Root iken postgres kullanıcısına geçer.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=${1:?klasör gerekli}; PORT=${2:?port gerekli}; FROM=${3:-}
BIN=${PG_BIN:-/usr/lib/postgresql/18/bin}

if [ -d "$DIR" ] && [ -n "$(ls -A "$DIR")" ]; then echo "$DIR dolu; başka bir klasör verin." >&2; exit 1; fi
mkdir -p "$DIR"
as_pg() { if [ "$(id -u)" = 0 ]; then runuser -u postgres -- "$@"; else "$@"; fi; }
[ "$(id -u)" = 0 ] && chown postgres "$DIR"
chmod 700 "$DIR"

if [ -n "$FROM" ]; then
  [ -e "$FROM/postmaster.pid" ] && { echo "$FROM çalışıyor; kopyalamadan önce durdurun." >&2; exit 1; }
  as_pg cp -a "$FROM/." "$DIR/"
else
  as_pg "$BIN/initdb" -D "$DIR" -U postgres -A trust -E UTF8 --locale=C.UTF-8 >/dev/null
fi
# Yalnız deneme: fsync kapalı, yalnız bu makineden bağlanılır.
as_pg "$BIN/pg_ctl" -D "$DIR" -w -l "$DIR/sunucu.log" \
  -o "-p $PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off -c synchronous_commit=off -c full_page_writes=off" start >/dev/null
URL="postgresql://postgres@127.0.0.1:$PORT/n3_test"

if [ -z "$FROM" ]; then
  psql -qX "postgresql://postgres@127.0.0.1:$PORT/postgres" -c "CREATE DATABASE n3_test"
  for f in db/migrations/*.sql; do
    psql -qX -v ON_ERROR_STOP=1 "$URL" -f "$f" >"$DIR/migration.log" 2>&1 \
      || { echo "Migration durdu: $f" >&2; tail -20 "$DIR/migration.log" >&2; exit 1; }
  done
fi
echo "N3_TEST_ADMIN_URL=$URL"
