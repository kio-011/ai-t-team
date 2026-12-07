#!/usr/bin/env bash
# Проверка здоровья всех общих сервисов Бурмалды.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

docker compose ps
docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-nemo}" -d "${POSTGRES_DB:-nemo}"
curl -fsS http://localhost:4000/health/liveliness >/dev/null && echo "litellm: ok"
curl -fsS http://localhost:16686 >/dev/null && echo "jaeger: ok"
curl -fsS http://localhost:9090/-/healthy >/dev/null && echo "prometheus: ok"
curl -fsS http://localhost:3000/api/health >/dev/null && echo "grafana: ok"
