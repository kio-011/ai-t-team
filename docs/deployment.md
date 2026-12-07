# Развёртывание nemo на сервере

> После интеграции с участниками 1 и 4 общий запуск описан в [README](../README.md).
> `docker compose up -d --build` поднимает `web` (сайт и API, без доступа к Docker), `worker` (очередь, агент и песочница, единственный сервис с `docker.sock`) и единый `memory-migrate`.
> Выполняйте миграции из корня; `storage.dev_bootstrap` для общей базы не нужен.
> Для Python-приложения основная переменная — `DATABASE_URL` (sync psycopg URL),
> а в compose обе версии URL выставляются автоматически.
> Ниже сохранены инфраструктурные рекомендации П3; отдельные шаги автономного
> bootstrap относятся к его первоначальной версии.

Документ описывает инфраструктурную часть участника 3. Конкретный хост, домен и
TLS-сертификаты ещё не выбраны - здесь зафиксирован порядок действий.

## 1. Требования к серверу

| Ресурс | Минимум | Рекомендуется |
|---|---|---|
| CPU | 4 vCPU | 8 vCPU |
| RAM | 8 GB | 16-32 GB (локальная Qwen 7B) |
| Диск | 40 GB SSD | 100 GB SSD |
| ОС | Ubuntu 22.04/24.04, Debian 12 | Ubuntu 24.04 LTS |

Если локальной Qwen не хватает ресурсов - используйте облачную модель через
LiteLLM (маршрутизация настраивается участником 1), инфраструктура П3 не меняется.

## 2. Подготовка

```bash
sudo apt update && sudo apt install -y ca-certificates curl git ufw
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"   # перелогиниться

git clone <repo-url> nemo
cd nemo
cp .env.example .env
chmod 600 .env
```

В `.env` обязательно заменить:

- `POSTGRES_PASSWORD`
- `LITELLM_MASTER_KEY`
- `GRAFANA_ADMIN_PASSWORD`
- `NEMO_DATABASE_URL` для локального запуска модуля (в контейнерах compose
  подставляет адрес `postgres` сам).

Секреты не коммитятся. Для production можно перейти на Docker secrets или
`systemd EnvironmentFile` с правами `600`.

## 3. Порядок первого запуска

```bash
# 1. База
docker compose up -d postgres

# 2. Общие таблицы (в реальном проекте - миграции П4)
docker compose --profile tools run --rm memory-migrate python -m storage.dev_bootstrap

# 3. Миграции П3
docker compose --profile tools run --rm memory-migrate

# 4. Модели (если используется локальная Ollama)
docker compose --profile local up -d ollama
docker compose --profile local exec ollama ollama pull qwen2.5:7b-instruct
docker compose --profile local exec ollama ollama pull nomic-embed-text

# 5. Остальные сервисы
docker compose up -d litellm otel-collector jaeger prometheus grafana
```

В общем проекте шаг 2 заменяется миграциями участника 4, а ревизия П3 входит в
общую историю Alembic (см. `storage/migrations/README.md`).

## 4. Проверка

```bash
docker compose ps
bash scripts/healthcheck.sh

# LiteLLM
curl -H "Authorization: Bearer $LITELLM_MASTER_KEY" http://localhost:4000/v1/models

# PostgreSQL: расширение и таблицы
docker compose exec -T postgres psql -U nemo -d nemo -c "SELECT extname FROM pg_extension;"
docker compose exec -T postgres psql -U nemo -d nemo -c "\dt"
```

Ожидаемые интерфейсы:

- Grafana: `http://localhost:3000`
- Jaeger: `http://localhost:16686`
- Prometheus: `http://localhost:9090`
- LiteLLM: `http://localhost:4000`

Все порты в compose привязаны к `127.0.0.1`. Наружу открывается только
reverse proxy (Caddy/nginx), который ведёт на backend участника 4.

## 5. Reverse proxy и TLS

Пример Caddy (`deploy/Caddyfile.example`):

```caddyfile
nemo.example.com {
    encode gzip
    reverse_proxy 127.0.0.1:8000
}
```

```bash
sudo cp deploy/Caddyfile.example /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Grafana, Jaeger, Prometheus и LiteLLM **не публикуются в интернет** без
аутентификации. Для доступа используйте SSH-туннель или VPN:

```bash
ssh -L 3000:127.0.0.1:3000 -L 16686:127.0.0.1:16686 user@server
```

## 6. Резервное копирование

```bash
# Ручной запуск
bash scripts/backup.sh

# Ежедневно в 03:30
crontab -e
30 3 * * * cd /opt/nemo && bash scripts/backup.sh >> /var/log/nemo-backup.log 2>&1
```

Проверка восстановления - на отдельной тестовой БД, не на production:

```bash
docker compose exec -T postgres createdb -U nemo nemo_restore_test
# restore-скрипт можно адаптировать под другую БД, либо проверить через pg_restore
bash scripts/restore.sh backups/nemo_YYYYMMDDTHHMMSSZ.sql.gz
```

Стратегия: один `pg_dump` всей БД, retention 14 дней, копии - на отдельный
диск/бакет. Перед каждой миграцией - внеочередной бэкап.

После включения per-user runtime отдельно бэкапятся тома
`nemo-user-<user_id>` (tar/snapshot): файлы пользователя и артефакты задач
не попадают в `pg_dump`. Retention и расписание - общие с БД.

## 6.1. Workspace и жёсткая квота

В `docker-compose.yml` объявлен том `workspaces`. Сервис, который запускает
P3 runtime (worker/agent), должен монтировать его одинаково для runtime и
Docker daemon:

```yaml
services:
  worker:
    volumes:
      - workspaces:/data/workspaces
    environment:
      NEMO_WORKSPACE_ROOT: /data/workspaces
```

Для bind mount путь на хосте должен быть одинаковым для процесса runtime и
Docker daemon, иначе контейнер увидит другую папку.

Жёсткая квота 100 МБ на пользователя делается на файловой системе:

- XFS: project quota, см. `scripts/setup_workspace_quota.sh`;
- ext4: project quota (`prjquota`) через `e2fsprogs`;
- Windows/macOS/Docker Desktop (только dev): жёсткой гарантии нет, только `sync_workspace`
  и замер размера. Это dev-режим, не сервер.

Пример для XFS:

```bash
sudo bash scripts/setup_workspace_quota.sh /srv/nemo/workspaces 100m
```

Скрипт назначает project quota существующим папкам. Для новых пользователей
его нужно запускать повторно (cron/systemd timer или hook после создания
workspace).

`NEMO_SANDBOX_USER` на Linux должен совпадать с uid:gid владельца папки,
иначе контейнер может создать файлы, которые runtime не сможет удалить.

## 6.2. Образ песочницы

Образ `nemo-sandbox:latest` собирается из `Dockerfile.sandbox` (участник 2) и должен
существовать на том хосте Docker, где работает `worker`:

```bash
docker compose --profile build build sandbox-image
```

В образе пакет `nemo_tools` на стандартной библиотеке, пользователь без прав root
(uid 10001 по умолчанию), корень только для чтения, сети нет. Без образа `worker`
пишет «песочница недоступна» и отключает файловые инструменты и shell, а чат
продолжает работать. Проверка: `python -m api.worker --check`.

## 7. Обновление и откат

```bash
# 1. Бэкап
bash scripts/backup.sh

# 2. Обновление кода
git pull --ff-only

# 3. Пересборка/запуск
docker compose build memory-migrate
docker compose --profile tools run --rm memory-migrate
docker compose up -d

# 4. Smoke-тест
bash scripts/healthcheck.sh
```

Откат:

1. `git checkout <previous-tag>`.
2. `docker compose up -d --build`.
3. Если миграция несовместима - восстановить БД из бэкапа, затем поднять
   предыдущую версию.

Все сервисы имеют `restart: unless-stopped`, поэтому переживают перезагрузку
хоста. PostgreSQL, Grafana, Prometheus и Ollama используют именованные тома.

## 8. Безопасность

- PostgreSQL, LiteLLM, Grafana, Jaeger слушают только `127.0.0.1`.
- Docker Socket в песочницу не передаётся (зона П2).
- `.env` - права `600`, не в Git.
- Firewall: открыты только `22`, `80`, `443`.
- Регулярно обновлять базовые образы и зависимости.
- Логи не содержат токенов и паролей: JSON-логгер вычищает секретные ключи.

## 9. Что осталось сделать на сервере

Операционные задачи и вопросы, требующие согласования (хост, домен, TLS, CI/CD,
внешний мониторинг, smoke-тест), вынесены в
[`docs/to-agree.md`](to-agree.md).
