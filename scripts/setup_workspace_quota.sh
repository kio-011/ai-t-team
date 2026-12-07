#!/usr/bin/env bash
# Настраивает XFS project quota для существующих workspace-папок.
# Запуск от root на Linux-сервере:
#   bash scripts/setup_workspace_quota.sh /srv/nemo/workspaces 100m
#
# Требования:
# - файловая система XFS смонтирована с prjquota/pquota;
# - установлен xfsprogs (xfs_quota);
# - папки пользователей уже созданы.
#
# Для новых пользователей скрипт нужно запускать повторно (cron/systemd timer
# или hook после создания workspace).

set -euo pipefail

ROOT="${1:-/srv/nemo/workspaces}"
QUOTA="${2:-100m}"   # квота НА КАЖДОГО пользователя, не на весь раздел

if [[ ! -d "$ROOT" ]]; then
  echo "Workspace root not found: $ROOT" >&2
  exit 1
fi

MOUNT="$(df --output=target "$ROOT" | tail -n 1)"
if [[ -z "$MOUNT" ]]; then
  echo "Cannot detect mount point for $ROOT" >&2
  exit 1
fi

if ! mount | grep -E "on ${MOUNT} .*prjquota" >/dev/null; then
  echo "XFS project quota is not enabled on ${MOUNT}." >&2
  echo "Add prjquota to mount options and remount." >&2
  exit 1
fi

for dir in "$ROOT"/*; do
  [[ -d "$dir" ]] || continue
  name="$(basename "$dir")"
  project_id="$(printf '%s' "$name" | sha1sum | cut -c1-8)"
  project_id=$((16#$project_id % 2000000000 + 1))

  xfs_quota -x -c "project -s -p $dir $project_id" "$MOUNT" >/dev/null
  xfs_quota -x -c "limit -p bsoft=$QUOTA bhard=$QUOTA $project_id" "$MOUNT" >/dev/null
  echo "quota ${QUOTA} -> ${dir} (project ${project_id})"
done
