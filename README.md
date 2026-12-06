# Nemo - модуль П3: память, контекст, runtime, наблюдаемость, хостинг

Реализация зоны **участника 3**: краткосрочная и долговременная память,
pgvector-поиск, управление контекстным окном, compaction, per-user workspace и
sandbox-контейнеры, JSON-логи, OpenTelemetry-трассировка, учёт токенов/расходов
и общая инфраструктура Docker.

> **Актуальные границы (05.12.2026):** П3 дополнительно владеет per-user
> workspace и запуском sandbox-контейнеров. П2 пишет код инструментов,
> загрузчики `AGENTS.md` / `SKILL.md` и sandbox-образ; П1 вызывает инструменты
> через runtime П3; П4 остаётся владельцем глобальной очереди задач и прав
> доступа. Наша зона и стыки -
> [`docs/p3-scope.md`](docs/p3-scope.md).

Проект: персональный ИИ-ассистент **«nemo»**. Стек: Python 3.11+,
PostgreSQL + pgvector, SQLAlchemy 2 async, Alembic, LiteLLM Proxy, Docker.

## Что уже работает

| Компонент | Где | Статус |
|---|---|---|
| Таблицы `messages`, `memories`, `context_snapshots`, `spend_logs` | `storage/models.py`, `storage/migrations/` | готово |
| Краткосрочная память: сообщения, tool calls, tool results | `memory/repository.py` | готово |
| Долговременная память: add/search/update/delete/list | `memory/long_term.py` | готово |
| Семантический поиск: pgvector + Python-fallback для SQLite | `memory/long_term.py` | готово |
| Context Manager: бюджет токенов, резерв под ответ, группировка ходов | `memory/context.py` | готово |
| Compaction: summary старой истории, исходные сообщения сохраняются | `memory/compaction.py` | готово |
| Отмена compaction без частичного snapshot | `memory/cancellation.py` | готово |
| JSON-логи с trace_id/request_id и redaction | `observability/logging.py` | готово |
| OpenTelemetry + W3C traceparent | `observability/tracing.py` | готово |
| Учёт токенов/стоимости и аналитика для дашборда | `observability/usage.py`, `observability/analytics.py` | готово |
| Docker Compose: postgres, litellm, otel, jaeger, prometheus, grafana | `docker-compose.yml`, `deploy/` | готово |
| Бэкап/восстановление/healthcheck | `scripts/` | готово |
| Per-user workspace: файлы на диске, метаданные в БД, квоты | `runtime/workspace.py`, `storage/migrations/` | готово |
| Per-user lease: один активный task на пользователя | `runtime/leases.py` | готово |
| Docker-sandbox: контейнер на пользователя, лимиты, `run_shell`, `execute_tool` | `runtime/sandbox.py` | готово (базово) |
| Tool-runner: JSON-протокол и reference harness для П2 | `runtime/tool_runner.py` | готово |
| Интеграция П1/П4: `MemoryService`, `RuntimeService` | `docs/integration.md` | библиотека для MVP |
| Демо-данные и просмотр БД | `scripts/seed_demo.py`, Adminer | готово |
| CI: lint + unit-тесты | `.github/workflows/ci.yml` | готово |
| Тесты памяти, контекста, compaction, LLM-клиента, workspace, lease, sandbox, tool-runner, pgvector | `tests/` | unit + integration |

Описание тестов и команд запуска - в [`docs/testing.md`](docs/testing.md).

Подробные контракты с П1/П2/П4 - в [`docs/contract-p3.md`](docs/contract-p3.md).
Зона ответственности П3 и стыки - в [`docs/p3-scope.md`](docs/p3-scope.md).
Интеграция с П1/П4 - в [`docs/integration.md`](docs/integration.md).
Протокол инструментов - в [`docs/tool-runner.md`](docs/tool-runner.md).
Схема БД - в [`docs/db-schema.md`](docs/db-schema.md).
Тесты и способы запуска - в [`docs/testing.md`](docs/testing.md).
Что нужно согласовать - в [`docs/to-agree.md`](docs/to-agree.md).
Развёртывание на сервере - в [`docs/deployment.md`](docs/deployment.md).
Интеграция Alembic - в [`storage/migrations/README.md`](storage/migrations/README.md).

## Структура

```text
memory/                 # библиотека памяти и контекста
  config.py             # настройки (NEMO_*)
  schemas.py            # Message, ToolCall, MemoryRecord, ContextBundle...
  repository.py         # ShortTermMemory
  long_term.py          # LongTermMemory + pgvector
  context.py            # ContextManager
  compaction.py         # Compactor
  llm.py                # протокол LLMClient + reference LiteLLM-адаптер
  tokens.py             # консервативный подсчёт токенов
  cancellation.py       # CancellationToken
  service.py            # MemoryService - фасад сборки
runtime/                # per-user workspace, lease, sandbox
  workspace.py          # файлы на диске + метаданные в БД
  leases.py             # один активный task на пользователя
  sandbox.py            # Docker-контейнер, лимиты, run_shell/execute_tool
  service.py            # RuntimeService - фасад сборки
  schemas.py            # ToolResult, ExecResult, WorkspaceFile...
  errors.py             # коды ошибок runtime
storage/                # БД, ORM, миграции
  models.py
  database.py
  migrations/
observability/          # логи, трассировка, расходы, аналитика
runtime/                # workspace, lease, sandbox, tool-runner
deploy/                 # Dockerfile, конфиги OTel/Prometheus/Grafana
scripts/                # backup/restore/healthcheck, seed_demo
.github/                # CI: lint + tests
tests/                  # unit-тесты на SQLite (без Docker)
```

## Быстрый старт (без Docker)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"          # для тестов
# pip install -e ".[dev,otel]"   # если нужна реальная отправка трассировок
pytest
```

Тесты используют SQLite и фиктивные LLM/embeddings, поэтому Docker и
PostgreSQL для них не нужны.

## Демо и просмотр БД

```powershell
# Демо-данные: сообщения, память, snapshot, расходы, workspace-файлы
$env:NEMO_DATABASE_URL="postgresql+asyncpg://nemo:nemo@localhost:5432/nemo"
.\.venv\Scripts\python.exe scripts\seed_demo.py

# Веб-просмотр PostgreSQL (dev-only)
docker run -d --name nemo-adminer --network nemo_default -p 127.0.0.1:8080:8080 adminer:latest
```

Adminer: http://localhost:8080 - System `PostgreSQL`, Server `postgres`,
Username `nemo`, Password `nemo`, Database `nemo`.

Демо-пользователь: `11111111-1111-1111-1111-111111111111`. Подробно, какие
таблицы смотреть и какие SQL-запросы выполнить - в
[`docs/db-schema.md`](docs/db-schema.md). Файлы демо-пользователя лежат в
`data/workspaces/1111.../`; в БД только метаданные, без содержимого.

## Запуск инфраструктуры

```powershell
Copy-Item .env.example .env
# Отредактируйте пароли и ключи в .env

docker compose up -d postgres
docker compose --profile tools run --rm memory-migrate python -m storage.dev_bootstrap
docker compose --profile tools run --rm memory-migrate
docker compose up -d litellm otel-collector jaeger prometheus grafana

# Локальная Qwen (опционально, нужен объём RAM/GPU)
docker compose --profile local up -d ollama
docker compose --profile local exec ollama ollama pull qwen2.5:7b-instruct
docker compose --profile local exec ollama ollama pull nomic-embed-text
```

Адреса:

- LiteLLM: http://localhost:4000
- Jaeger UI: http://localhost:16686
- Prometheus: http://localhost:9090
- Grafana: http://localhost:3000 (дашборд «Nemo - токены, расходы и ошибки»)

`storage.dev_bootstrap` создаёт **только заглушки** `users` / `conversations` /
`tasks` для автономной разработки. В общем проекте эти таблицы создаёт
участник 4, а ревизия П3 вливается в его историю Alembic.

## Пример использования

```python
import asyncio

from memory import MemoryService
from memory.schemas import CallContext


async def main() -> None:
    service = MemoryService.create()
    ctx = CallContext(user_id="<uuid>", conversation_id="<uuid>", task_id="<uuid>")
    try:
        await service.short_term.add_user_message(
            user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,
            task_id=ctx.task_id,
            content="Запомни: я живу в Санкт-Петербурге",
        )

        bundle = await service.context.build_context(
            ctx.conversation_id,
            system_prompt="Ты - ассистент «nemo».",
        )
        if bundle.needs_compaction:
            await service.compactor.maybe_compact(ctx.conversation_id)

        await service.long_term.add(
            user_id=ctx.user_id,
            content="Пользователь живёт в Санкт-Петербурге",
            kind="fact",
            context=ctx,
        )
        hits = await service.long_term.search(
            user_id=ctx.user_id,
            query="где живёт пользователь",
            limit=3,
            context=ctx,
        )
        print([hit.memory.content for hit in hits])
    finally:
        await service.close()


asyncio.run(main())
```

## Как это встраивается в агентный цикл

На один запрос пользователя:

1. Worker создаёт `task` и сообщение пользователя через `ShortTermMemory`.
2. Agent Core вызывает `ContextManager.build_context(conversation_id, system_prompt=...)`.
   Вместо ручной сборки истории модель получает готовый список сообщений.
3. Если `bundle.needs_compaction` - вызывается `Compactor.maybe_compact()`.
4. Перед ответом Agent Core делает `LongTermMemory.search()` и добавляет найденные
   факты в системный промпт.
5. Каждый ответ, tool call и tool result сохраняются через `ShortTermMemory`.
6. Все вызовы LLM идут через LiteLLM-клиент, который пишет `spend_logs`.
7. Логи и спаны связываются `trace_id` / `traceparent`.

## Конфигурация

Все параметры - в `.env.example`. Ключевые:

- `NEMO_DATABASE_URL` - PostgreSQL + asyncpg.
- `NEMO_LITELLM_BASE_URL`, `NEMO_LITELLM_API_KEY` - единый шлюз.
- `NEMO_EMBEDDING_MODEL`, `NEMO_EMBEDDING_DIM` - **менять только с
  миграцией pgvector**.
- `NEMO_CONTEXT_WINDOW`, `NEMO_MAX_OUTPUT_TOKENS`,
  `NEMO_CONTEXT_SAFETY_TOKENS` - бюджет контекста.
- `NEMO_COMPACTION_THRESHOLD`, `NEMO_COMPACTION_KEEP_TURNS` - compaction.
- `NEMO_OTEL_*` - трассировка.

## Ограничения

Все вопросы, которые нужно согласовать с командой, вынесены в
[`docs/to-agree.md`](docs/to-agree.md). Там embedding-модель, Alembic, сервер,
CI/CD, лимиты и остальное.
