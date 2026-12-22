#!/usr/bin/env bash
# Bütün denemeler, GitHub'daki kontrolle aynı: her işçiye ayrı deneme veritabanı, sunucu testleri ve gerçek tarayıcı.
#   scripts/kontrol.sh                       hepsi
#   scripts/kontrol.sh tests/ekran           yalnız ekranlar
#   scripts/kontrol.sh tests/ekran -k resim  tek deneme
# Gerekenler: PostgreSQL 18 + pgvector + PostGIS, pip install -e '.[dev,ekran]', playwright install chromium.
# Ekran görüntüleri: N3_EKRAN_KAYIT=<klasör>. İşçi sayısı: N3_ISCI (varsayılan 4).
set -euo pipefail
cd "$(dirname "$0")/.."
N=${N3_ISCI:-4}; PORT=${N3_TEST_PORT:-5600}; BIN=${PG_BIN:-/usr/lib/postgresql/18/bin}
D=$(mktemp -d /tmp/n3-kontrol.XXXXXX); chmod 755 "$D"
as_pg() { if [ "$(id -u)" = 0 ]; then runuser -u postgres -- "$@"; else "$@"; fi; }
bitir() { for k in "$D"/pg*; do [ -f "$k/postmaster.pid" ] && as_pg "$BIN/pg_ctl" -D "$k" -m immediate stop >/dev/null 2>&1; done; rm -rf "$D"; }
trap bitir EXIT

scripts/test_db.sh "$D/pg-ana" "$PORT" >/dev/null
as_pg "$BIN/pg_ctl" -D "$D/pg-ana" -w stop >/dev/null
URLS=""; pids=()
for i in $(seq 1 "$N"); do
  scripts/test_db.sh "$D/pg$i" $((PORT + i)) "$D/pg-ana" >/dev/null & pids+=($!)
  URLS+="${URLS:+,}postgresql://postgres@127.0.0.1:$((PORT + i))/n3_test"
done
for p in "${pids[@]}"; do wait "$p"; done

[ $# -gt 0 ] || set -- tests
N3_TEST_ADMIN_URL="${URLS%%,*}" N3_TEST_ADMIN_URLS="$URLS" python -m pytest -q -n "$N" --dist loadfile "$@"
