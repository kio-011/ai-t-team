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
python scripts/setup_env.py   # создаёт .env, генерирует секреты; ключи: docs/setup.md
chmod 600 .env
```

Для публичного сервера в `.env` обязательно задать (в шаблоне раздел 6 закомментирован,
для локального запуска хватает значений по умолчанию):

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

## 6.3. Трассировка: как посмотреть трассы

Сервисы `web`, `worker` и `litellm` отправляют спаны OpenTelemetry в `otel-collector`
(OTLP/HTTP, порт 4318), коллектор передаёт их в Jaeger. Включается переменными
`NEMO_OTEL_ENABLED` и `NEMO_OTEL_ENDPOINT` в `docker-compose.yml`; имя сервиса задаёт
`NEMO_SERVICE_NAME` (`nemo-web`, `nemo-worker`). Нужны пакеты `opentelemetry-sdk` и
`opentelemetry-exporter-otlp-proto-http` (есть в `requirements.lock`).

1. Откройте Jaeger: <http://127.0.0.1:16686>.
2. Выберите сервис `nemo-web` и нажмите Find Traces, либо вставьте `trace_id` из JSON-лога
   запроса в поле поиска (в логах web и в таблице `spend_logs` это тот же идентификатор).
3. Ожидаемое дерево для запроса к агенту:
   `http.request` (web) -> `task.run` (worker) -> `agent.iteration` -> `llm.call`
   и `tool.<имя>` -> `sandbox.execute`; память: `memory.search`, `memory.compact`.
   В `litellm` дополнительно видны спаны шлюза.
4. Продолжить свою трассу можно, отправив заголовок `traceparent` в запросе к API.

В атрибуты спанов не попадают тексты сообщений и ключи: только имена, идентификаторы,
коды ошибок и счётчики. Проверки `/health` не трассируются.

## 6.4. Веб-поиск

Агент ищет в интернете одним инструментом `web_search` (регистрируется в worker; у песочницы
сети нет). Бэкенды пробуются по порядку, переключение делает код, а не модель:

1. **SearXNG** (сервис `searxng` в compose, наружу не публикуется, `NEMO_SEARXNG_URL`).
   Движки по умолчанию: `google,bing,yahoo` (`NEMO_SEARXNG_ENGINES`). Часть движков блокирует
   запросы с одного IP (DuckDuckGo, Brave, Qwant), другие не загружаются без контактного URL
   (wikipedia), поэтому список ограничен проверенными. Неизвестное имя движка SearXNG молча
   заменяет умолчаниями, так что после смены списка проверьте выдачу вручную.
2. **Tavily** (запасной), если задан `TAVILY_API_KEY` в `.env`. Готовое поле `answer` не
   используется: модель опирается на источники.

Без обоих бэкендов инструмент не регистрируется. Результаты очищаются (только http/https,
длина ограничена), дедуплицируются и помечаются как недоверенный внешний контент; не больше
20 запросов за 5 минут на пользователя. Страницы по ссылкам не скачиваются. В трассе виден
спан `web_search.backend` с атрибутами `search.backend` и `search.results`.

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

## 9. Что настроить на сервере

Перед публичным запуском задайте домен и TLS (раздел 5), секреты в `.env`, резервное
копирование (раздел 6) и внешний мониторинг. Проверьте стек сквозным запросом к агенту.
