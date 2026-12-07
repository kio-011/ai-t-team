# Контракт участника 3

**Роль:** память, контекст, per-user workspace и sandbox-runtime, наблюдаемость,
хостинг.

> После согласования с другими участниками дополнительно владеем
> per-user workspace и sandbox-контейнерами. Наша зона и стыки -
> `docs/p3-scope.md`. П2 отвечает за код инструментов, загрузчики
> `AGENTS.md` / `SKILL.md` и sandbox-образ; П3 - за их изолированное исполнение,
> файлы пользователя и лимиты. П4 остаётся владельцем глобальной очереди задач.

**Статус:** рабочий контракт под реализованный каркас памяти. Открытые вопросы,
которые требуют согласования, - в [`to-agree.md`](to-agree.md).

## 1. Принципы

1. Единственный писатель таблицы `messages` - `ShortTermMemory` (П3).
2. Agent Core (П1) не собирает историю вручную: он вызывает
   `ContextManager.build_context()`.
3. Все вызовы модели (chat, embeddings, compaction) идут через LiteLLM и
   учитываются в `spend_logs`.
4. Исходная история при compaction не удаляется: добавляется строка в
   `context_snapshots`.
5. `users`, `conversations`, `tasks` принадлежат П4. П3 только ссылается на них.
6. Любая долгая операция (compaction, memory retrieval) проверяет
   `CancellationToken` и не сохраняет частичный результат.
7. Секреты не попадают в логи; JSON-логгер вычищает ключи
   `password/token/secret/api_key/authorization`.

## 2. Контракт с участником 1 (Agent Core / LLM / MCP)

### 2.1. LLMClient

П1 предоставляет клиент, удовлетворяющий протоколу из `memory/llm.py`:

```python
class LLMClient(Protocol):
    model_config: ModelConfig

    async def embed(
        self, texts: list[str], *, model: str | None = None,
        context: CallContext | None = None,
    ) -> list[list[float]]: ...

    async def complete(
        self, messages: list[dict], *, model: str | None = None,
        max_tokens: int | None = None, temperature: float = 0.0,
        context: CallContext | None = None,
    ) -> LLMResponse: ...

    def count_tokens(self, messages: list[dict]) -> int: ...
```

`ModelConfig`:

```python
@dataclass(frozen=True)
class ModelConfig:
    chat_model: str
    embedding_model: str
    embedding_dim: int
    context_window: int
    max_output_tokens: int
```

`LLMResponse`: `content: str`, `model: str`, `usage: LLMUsage | None`,
`finish_reason: str | None`.

Ошибки: `LLMTimeout`, `LLMRateLimit`, `LLMConnectionError`,
`LLMInvalidResponse`, `LLMTokenLimitExceeded`. Все наследуют `LLMFailure` с
полем `code`.

Если П1 даёт свой клиент - `LiteLLMHttpClient` из `memory/llm.py` не нужен.
Он оставлен как reference-адаптер и для автономных тестов.

### 2.2. Embeddings

- Модель и размерность: открытый вопрос, см. [`to-agree.md`](to-agree.md).
  Предложение П3 - `nomic-embed-text`, 768.
- Альтернатива: `bge-m3`, 1024.
- Размерность фиксируется в `NEMO_EMBEDDING_DIM` и в колонке
  `memories.embedding vector(N)`. Смена модели = миграция + переиндексация всех
  воспоминаний.
- Embedding-модель не должна меняться без миграции: старые векторы станут
  несравнимы.
- `embed()` обязан возвращать ровно `embedding_dim` чисел на текст, иначе
  клиент выбрасывает `LLMInvalidResponse`.

### 2.3. Точки вызова из Agent Core

На один `task_id`:

```python
# 1. перед формированием prompt
bundle = await memory.context.build_context(
    conversation_id,
    system_prompt=system_prompt,
    max_output_tokens=None,
)

# 2. при переполнении
if bundle.needs_compaction:
    await memory.compactor.maybe_compact(
        conversation_id,
        cancellation=cancellation_token,
        context=CallContext(...),
    )
    bundle = await memory.context.build_context(conversation_id, system_prompt=...)

# 3. перед ответом
facts = await memory.long_term.search(
    user_id=user_id, query=user_message, limit=5, context=ctx,
)

# 4. запись
await memory.short_term.add_user_message(...)
await memory.short_term.add_tool_call(...)
await memory.short_term.add_tool_result(...)
await memory.short_term.add_assistant_message(...)
```

П1 **не** создаёт собственную таблицу истории и не дублирует краткосрочную
память.

### 2.4. Token counting

`ConservativeTokenCounter` - оценка `~3.5 символа/токен` + накладные расходы.
Она намеренно завышает. Если П1 предоставляет точный tokenizer Qwen, он
передаётся как `TokenCounter`; Context Manager от этого не меняется.

### 2.5. Трассировка и метрики

- OTel-спаны: `memory.build_context`, `memory.compaction`, `memory.search`,
  `llm.complete`, `llm.embed`, `tool.call`.
- `traceparent` передаётся из Worker в Agent Core и дальше в вызовы
  инструментов/LLM. Функции: `current_traceparent()`, `parse_traceparent()`.
- После каждого вызова LLM пишется `LLMUsage`: `model`, `prompt_tokens`,
  `completion_tokens`, `total_tokens`, `cost_usd`, `latency_ms`, `status`,
  `error_code`, `user_id`, `conversation_id`, `task_id`, `trace_id`.

## 3. Контракт с участником 2 (инструменты, инструкции, runtime)

### 3.1. Границы

| Кто | Что делает |
|---|---|
| П2 | Пишет код инструментов (`read_file`, `write_file`, `run_shell`, …), загрузчики `AGENTS.md` / `SKILL.md`, каталог инструментов и feature flags, `Dockerfile.sandbox`, CI/CD |
| П3 | Строит sandbox-образ, запускает контейнер на пользователя, монтирует `/workspace`, применяет лимиты, выполняет `execute_tool` / `run_shell`, хранит файлы |
| П1 | Решает, какой инструмент вызвать, и передаёт вызов в П3; не запускает команды на хосте |
| П4 | Auth, права на инструменты/MCP, загрузка файлов пользователя в workspace П3, очередь |

**П2 не читает файлы с ПК пользователя.** Пользователь загружает `AGENTS.md`
через API П4; файл попадает в workspace П3; загрузчик П2 читает его внутри
sandbox.

### 3.2. Что П2 отдаёт П3 и П1

```python
@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict          # JSON Schema
    executor: str             # sandbox / service / mcp
    available: bool
    unavailable_reason: str | None = None
```

1. Список `ToolSpec` для регистрации в Tool Registry П1.
2. Python-пакет инструментов + runner для sandbox-образа:
   вход `{tool, arguments, workdir, user_id, task_id}`,
   выход `{ok, content, error_code, truncated, extra_instructions}`.
3. `get_instructions(workdir)` - иерархия `AGENTS.md`, источники и приоритет.
4. `get_skills_index(workdir)` - `name`, `description`; полный текст по
   `load_skill(name)`.
5. `Dockerfile.sandbox`: базовый образ, зависимости, healthcheck, non-root user.
6. Feature flags: если PowerShell/Linux/macOS/инструмента нет - `available=false`,
   П1 не показывает инструмент модели.

### 3.3. Что П3 даёт П2

- `execute_tool(...)` и `run_shell(...)` внутри контейнера пользователя.
- Workspace `/workspace`, квоты, TTL, лимиты CPU/RAM/pids/времени.
- Логи и `traceparent` для каждого вызова; никаких секретов в sandbox.
- Локальный test harness: те же вход/выход, что в контейнере.

### 3.3.1. Уже реализовано: workspace, lease и sandbox

```python
workspace = WorkspaceManager(session_factory, root="/data/workspaces")
await workspace.write_text(user_id=..., path="AGENTS.md", content=...)
await workspace.read_text(user_id=..., path="AGENTS.md")
await workspace.list_files(user_id=..., prefix="notes/")
await workspace.delete(user_id=..., path="notes/a.txt")
await workspace.cleanup(user_id=...)
info = await workspace.info(user_id=...)  # host_path, container_path, used, quota
check = await workspace.check_operation(
    user_id=..., action="write", path="notes/plan.md", size_bytes=5200
)
info = await workspace.sync_workspace(user_id=...)
info = await workspace.sync_workspace(user_id=..., paths=["notes/plan.md"])

leases = LeaseManager(session_factory, default_ttl_seconds=900)
lease = await leases.acquire(user_id, task_id)   # None, если пользователь занят
await leases.renew(user_id, task_id)
await leases.release(user_id, task_id)

sandbox = DockerSandbox(workspace, image="nemo-sandbox:latest")
await sandbox.run_shell(user_id=..., task_id=..., command="ls -la")
await sandbox.execute_tool(user_id=..., task_id=..., tool_name="read_file",
                           arguments={"path": "AGENTS.md"})
await sandbox.cancel(user_id)
await sandbox.cleanup_idle()
```

- Файлы - на диске; в `workspace_files` только метаданные.
- Пути нормализуются, `../`/абсолютные/диски блокируются.
- Квоты: файл 10 МБ, workspace 100 МБ (настраивается).
- `user_leases` - один активный task на пользователя; TTL защищает от
  зависшего Worker'а.
- Sandbox: один контейнер на активного пользователя, `/workspace`, CPU/RAM/
  pids/timeout, `read_only`, `cap_drop=ALL`, без Docker Socket и секретов.
- Tool-runner: JSON в `NEMO_TOOL_REQUEST` → JSON на stdout:
  `{ok, content, error_code, truncated, extra_instructions, metadata}`.
- P2 возвращает `metadata.changed_paths`; P3 проверяет пути через `stat`/
  `sync_workspace` и обновляет `workspace_files` по диску.
- После `run_shell` P3 делает полный `sync_workspace`.

### 3.4. Инфраструктура

| Что | Значение |
|---|---|
| Dockerfile памяти | `deploy/Dockerfile.memory` |
| Dockerfile sandbox | предоставляет П2, собирает/эксплуатирует П3 |
| Запуск миграций | `alembic upgrade head` (в контейнере) |
| Dev-bootstrap | `python -m storage.dev_bootstrap` |
| Healthcheck | `SELECT 1` через `MemoryService.healthcheck()`; sandbox - `/health` |
| Переменные | `NEMO_DATABASE_URL`, `NEMO_LITELLM_*`, `NEMO_OTEL_*` |
| Секреты | `.env` / Docker secrets, не в Git и не в sandbox |
| Постоянные данные | том `pgdata`, per-user тома `nemo-user-<id>` |
| JSON-логи | `timestamp, service, level, message, trace_id, request_id, user_id, conversation_id, task_id` |
| CI | тесты П3 + сборка `deploy/Dockerfile.memory` и `Dockerfile.sandbox` |

## 4. Контракт с участником 4 (Backend / интерфейсы / очередь)

### 4.1. Владение таблицами

| Таблица | Владелец | Примечание |
|---|---|---|
| `users`, `user_identities`, `conversations`, `tasks`, `reminders`, календари | П4 | П3 не пишет |
| `messages` | П3 | только через `ShortTermMemory` |
| `memories` | П3 | долговременная память |
| `context_snapshots` | П3 | compaction |
| `spend_logs` | П3 | токены/стоимость |

Внешние ключи:

```text
messages.user_id          -> users.id          ON DELETE CASCADE
messages.conversation_id  -> conversations.id  ON DELETE CASCADE
messages.task_id          -> tasks.id          ON DELETE SET NULL
memories.user_id          -> users.id          ON DELETE CASCADE
context_snapshots.conversation_id -> conversations.id ON DELETE CASCADE
```

`messages.task_id` nullable. Сценарий:

1. Пользователь отправляет сообщение → П4 создаёт `conversation` (если нужно)
   и `task`.
2. П3 пишет сообщение пользователя с `task_id` (если task уже создан) или без
   него - оба варианта допустимы.
3. Agent Core пишет assistant/tool-сообщения с `task_id`.

Это защищает от гонки «сообщение есть, задачи ещё нет» и позволяет показывать
историю даже для технических сообщений.

### 4.2. API истории для интерфейсов

```python
Memory.get_messages(conversation_id: str, limit: int = 50,
                    before_id: str | None = None) -> list[Message]
Memory.get_history(conversation_id, limit=50, before_id=None) -> list[Message]
Memory.get_task_messages(task_id: str, limit: int = 500) -> list[Message]
```

Сортировка - по возрастанию `created_at`; пагинация - `before_id`.
`Message`:

```python
@dataclass
class Message:
    id: str
    user_id: str
    conversation_id: str
    task_id: str | None
    role: str                 # user / assistant / tool / system
    content: str | None
    created_at: datetime      # UTC, ISO 8601 в API
    tool_calls: list[ToolCall]  # assistant
    tool_call_id: str | None    # tool result
    name: str | None            # имя инструмента
    metadata: dict
```

Запись:

```python
ShortTermMemory.add_message(...)
ShortTermMemory.add_tool_call(...)
ShortTermMemory.add_tool_result(...)
ShortTermMemory.add_assistant_message(...)
```

П4 не изменяет `messages` напрямую, только через эти методы (или через
отдельный Memory HTTP API, если команда решит вынести память в сервис).

### 4.3. Отмена

Единый механизм: `CancellationToken` (`memory/cancellation.py`).

- П4 передаёт в Worker `asyncio.Event` или флаг из `tasks.cancel_requested_at`.
- Worker оборачивает его в `EventCancellationToken` и передаёт в
  `Compactor.maybe_compact(..., cancellation=token)`.
- При отмене до/после вызова LLM выбрасывается `CompactionCancelled`;
  `context_snapshots` не пишется.
- Поздний ответ Worker не должен перевести отменённую задачу в `completed` -
  это правило П4.

### 4.4. Миграции

- Единая история Alembic, владелец - П4.
- П3 отдаёт ревизию `storage/migrations/versions/20261204_0001_p3_memory.py`.
- При слиянии: `down_revision` ← head П4, файл переносится в общий
  `migrations/versions/`.
- Второй `alembic.ini` в общем репозитории не создаётся.

### 4.5. Очередь, статусы, события

- **Источник истины - П4**: таблица `tasks`, статусы, retry, отмена.
- П3 выдаёт per-user lease и гарантирует один активный task на `user_id`.
- П3 не создаёт вторую очередь и не меняет `tasks`; статусы фиксирует П4.
- Рекомендуемый вариант: Worker П4 забирает task, получает lease у П3, вызывает
  П1, затем фиксирует `completed/failed/cancelled`.
- П4 эмитит переходы `queued -> running -> completed/failed/cancelled` в
  JSON-лог; П3 связывает их по `trace_id`.
- Для дашборда задач П4 может писать те же поля в `spend_logs.metadata` или
  отдельную таблицу; вопрос - в [`to-agree.md`](to-agree.md).

```python
lease = await leases.acquire(user_id, task_id, ttl_seconds=900)
if lease is None:
    # пользователь уже выполняет другую задачу; П4 оставляет task в queued
    ...
try:
    ...
finally:
    await leases.release(user_id, task_id)
```

### 4.6. Пул соединений

- Каждый сервис (API, Worker, Memory) имеет свой пул.
- По умолчанию в `Database`: `pool_size=5`, `max_overflow=5`.
- Общий лимит PostgreSQL - 100 соединений. При трёх сервисах это ≤ 30
  соединений, остальное - резерв и админ.
- Значения вынести в env перед нагрузочным тестом.

### 4.7. Бэкап

- Один `pg_dump` всей БД (не по таблицам), иначе нарушатся FK.
- Per-user workspace-тома бэкапятся отдельно (tar/snapshot) с тем же retention.
- `scripts/backup.sh` - ежедневно по cron/systemd timer, retention 14 дней.
- `scripts/restore.sh` - проверка восстановления на отдельной БД.
- Перед миграциями - обязательный бэкап.

## 5. Наблюдаемость

### 5.1. JSON-лог

```json
{
  "timestamp": "2026-12-04T10:00:00Z",
  "service": "nemo-memory",
  "level": "INFO",
  "message": "compaction completed",
  "request_id": "...",
  "trace_id": "...",
  "user_id": "...",
  "conversation_id": "...",
  "task_id": "..."
}
```

### 5.2. Спаны

- `memory.build_context` - атрибуты: `conversation_id`, `used_tokens`,
  `budget_tokens`, `needs_compaction`.
- `memory.compaction` - `summarized_messages`, `summary_tokens`.
- `memory.search` - `user_id`, `limit`, `hits`.
- `llm.complete` / `llm.embed` - `model`, `tokens`, `cost_usd`, `status`.
- `tool.call` - `tool_name`, `ok`, `duration_ms` (П1/П2).

### 5.3. Дашборд

Grafana → PostgreSQL → `spend_logs`:

- расход и токены за 7 дней;
- ошибки LLM;
- токены по дням;
- расход по моделям;
- последние ошибки с `trace_id`.

Дашборд: `deploy/grafana/dashboards/nemo-spend.json`.

## 6. Открытые вопросы

Все вопросы, которые требуют согласования с командой, вынесены в
[`docs/to-agree.md`](to-agree.md).
