#!/usr/bin/env bash
# İşletme rehberini kurar, doldurur ve her gece yeni sürüm denetimini açar. Tekrar çalıştırmak zararsızdır.
#   scripts/rehber_kur.sh
# Bir adım hata verirse durur. Dosya oluşturmaz: veri doğrudan veritabanına yazılır, bitene kadar eski rehber kullanılır.
# Başka veritabanı: N3_DB, N3_DB_PORT. sudo yetkisi ister (veritabanı yöneticisi, /etc/cron.d ve servis için).
set -euo pipefail
cd "$(dirname "$0")/.."
DB=${N3_DB:-n3_dev}; PORT=${N3_DB_PORT:-5436}; KOK=$PWD; KIM=$(id -un); PY=$KOK/.venv/bin/python
pg() { (cd "$KOK" && sudo -u postgres psql -qX -v ON_ERROR_STOP=1 -p "$PORT" -d "$DB" -c 'SET client_min_messages = warning' "$@") >/dev/null; }

[ -x "$PY" ] || { echo "HATA: $PY yok." >&2; exit 1; }
[ -w .env ] || { echo "HATA: .env yazılamıyor; dosyanın sahibi olan kullanıcıyla çalıştırın." >&2; exit 1; }
echo "1/4 Gerekli paketler"
"$PY" -m pip install -q --disable-pip-version-check -e '.[etl]'
echo "2/4 Veritabanı"
pg -f db/migrations/100_place_categories.sql
pg -f db/migrations/101_place_loader.sql
if ! grep -q '^N3_PLACES_DATABASE_URL=.' .env; then
  SIFRE=$(openssl rand -hex 24)
  pg -v places_password="$SIFRE" -f db/roles/create_places_login.sql
  printf '\nN3_PLACES_DATABASE_URL=postgresql://n3_guide:%s@127.0.0.1:%s/%s\n' "$SIFRE" "$PORT" "$DB" >> .env
fi
echo "3/4 Rehber (birkaç dakika sürer)"
"$PY" -m app.places.load
echo "4/4 Her gece 04:20'de yeni sürüm denetimi"
sudo install -m 644 -o "$KIM" /dev/null /var/log/n3-rehber.log
printf '20 4 * * * %s cd %s && %s -m app.places.load >> /var/log/n3-rehber.log 2>&1\n' "$KIM" "$KOK" "$PY" \
  | sudo tee /etc/cron.d/n3-rehber >/dev/null
sudo systemctl restart "${N3_SERVIS:-n3}"
echo "KURULUM TAMAM"
