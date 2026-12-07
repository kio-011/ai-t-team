# Текущая встроенная интеграция

В `participant-4` агент участника 1 и библиотеки участника 3 соединены с вебом и CLI.
Точка сборки — `api/integrated.py`, адаптеры протоколов — `integrations/agent_bridge.py`.
Очередь хранится в общей таблице `tasks`; worker запускается вместе с FastAPI.
`user_id` берётся из авторизованного аккаунта и сохраняется в общей таблице `users`
с тем же UUID. Вызовы инструментов не могут подменить владельца через аргументы.
Единая схема миграций: `0001_interface → 0002_shared → p3_0001_memory → p3_0002_runtime`.
Запуск и проверка описаны в [README](../README.md).

Ниже — исходные рекомендации участника 3, сохранённые для справки.

# Интеграция П3 с П1 и П4

## Решение для MVP

П3 - **Python-пакет**, а не отдельный HTTP-сервис. П1 и П4 импортируют
`MemoryService` и `RuntimeService` и используют одну PostgreSQL. 

## П4: загрузка файлов

```python
from memory.config import get_settings
from runtime.service import RuntimeService
from storage.database import Database

settings = get_settings()
db = Database(settings.async_database_url)
runtime = RuntimeService.create(db.session_factory, settings)

# Пользователь загрузил AGENTS.md через сайт
file_info = await runtime.upload_file(
    user_id=user_id,
    path="AGENTS.md",
    data=content_bytes,
    content_type="text/markdown",
)

# Показать файлы в интерфейсе
files = await runtime.list_files(user_id=user_id)
```

П4 не пишет в том напрямую и не трогает `workspace_files` в БД. Только методы
`RuntimeService`.

## П4: очередь и lease

Глобальная очередь - у П4. П3 гарантирует, что у одного пользователя только
одна активная задача.

```python
lease = await runtime.acquire_user_slot(user_id, task_id)
if lease is None:
    # Пользователь уже выполняет другую задачу.
    # Оставляем task в queued, worker попробует позже.
    return

try:
    response = await run_agent(agent_request)  # П1
    ...
finally:
    await runtime.release_user_slot(user_id, task_id)
```

## П4: история для интерфейсов

```python
from memory.service import MemoryService

memory = MemoryService.create(settings=settings)
messages = await memory.short_term.get_messages(
    conversation_id=conversation_id,
    limit=50,
    before_id=before_id,
)
task_messages = await memory.short_term.get_task_messages(task_id)
```

П4 не реализует собственную историю и не читает `messages` напрямую.

## П1: контекст и память

```python
from memory.service import MemoryService

memory = MemoryService.create(settings=settings)

bundle = await memory.context.build_context(
    conversation_id,
    system_prompt=system_prompt,
)
if bundle.needs_compaction:
    await memory.compactor.maybe_compact(
        conversation_id,
        cancellation=cancellation_token,
        context=call_context,
    )
    bundle = await memory.context.build_context(
        conversation_id,
        system_prompt=system_prompt,
    )

facts = await memory.long_term.search(
    user_id=user_id,
    query=user_message,
    limit=5,
    context=call_context,
)
```

П1 передаёт `bundle.messages` в LiteLLM и не собирает историю сам.

## П1: вызов инструментов

```python
from runtime.service import RuntimeService

runtime = RuntimeService.create(db.session_factory, settings)

result = await runtime.execute_tool(
    user_id=user_id,
    task_id=task_id,
    tool_name=tool_call.name,
    arguments=tool_call.arguments,
)
```

Правило диспетчеризации:

| `ToolSpec.executor` | Кто исполняет |
|---|---|
| `sandbox` | П3 `RuntimeService.execute_tool` |
| `service` (календарь, напоминания) | П4, напрямую |
| `mcp` | П1, MCP-клиент |

П1 не должен вызывать `subprocess`, `open()` на хосте или Docker API.

## П1: запись шагов диалога

```python
await memory.short_term.add_user_message(...)
await memory.short_term.add_tool_call(...)
await memory.short_term.add_tool_result(...)
await memory.short_term.add_assistant_message(...)
```

Все вызовы принимают `user_id`, `conversation_id`, `task_id`; для tool calls
сохраняется `tool_call_id` и `name`, чтобы история и compaction не теряли связь.

## Трассировка и отмена

- `traceparent` из П4 передаётся в `CallContext` и в `execute_tool`.
- `CancellationToken` (`runtime`/`memory.cancellation`) проверяется перед и после
  LLM-вызовов и compaction.
- При отмене compaction не сохраняет частичный `context_snapshot`.

## Что П3 не делает

- не принимает HTTP-запросы пользователя (это П4);
- не реализует агентный цикл и MCP (это П1);
- не пишет код инструментов (это П2);
- не управляет глобальной очередью `tasks` (это П4).

