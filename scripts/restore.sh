#!/usr/bin/env bash
# Восстановление общей PostgreSQL из резервной копии.
# Запуск: bash scripts/restore.sh backups/nemo_20260101T000000Z.sql.gz
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: bash scripts/restore.sh <backup.sql.gz>" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f .env ]]; then
  # shellcheck disable=SC1091
  set -a; source .env; set +a
fi

DB_USER="${POSTGRES_USER:-nemo}"
DB_NAME="${POSTGRES_DB:-nemo}"
FILE="$1"

test -s "$FILE" || { echo "Backup file is empty or missing: $FILE" >&2; exit 1; }
gzip -t "$FILE"

echo "Restore ${FILE} -> ${DB_NAME}. Existing objects will be overwritten."
gzip -dc "$FILE" | docker compose exec -T postgres \
  psql -v ON_ERROR_STOP=1 -U "$DB_USER" -d "$DB_NAME"

echo "OK"
