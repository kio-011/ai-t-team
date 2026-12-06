#!/usr/bin/env bash
# Резервная копия общей PostgreSQL Бурмалды.
# Запуск из корня репозитория: bash scripts/backup.sh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f .env ]]; then
  # shellcheck disable=SC1091
  set -a; source .env; set +a
fi

DB_USER="${POSTGRES_USER:-nemo}"
DB_NAME="${POSTGRES_DB:-nemo}"
BACKUP_DIR="${BACKUP_DIR:-backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FILE="${BACKUP_DIR}/nemo_${STAMP}.sql.gz"

mkdir -p "$BACKUP_DIR"

echo "Backup ${DB_NAME} -> ${FILE}"
docker compose exec -T postgres \
  pg_dump -U "$DB_USER" -d "$DB_NAME" --format=plain --no-owner --no-privileges \
  | gzip -9 > "$FILE"

# Проверка, что архив не пустой и читается.
gzip -t "$FILE"
test -s "$FILE"

echo "OK: $(du -h "$FILE" | cut -f1) ${FILE}"

find "$BACKUP_DIR" -name 'nemo_*.sql.gz' -type f -mtime "+${RETENTION_DAYS}" -delete
echo "Retention: ${RETENTION_DAYS} days"
