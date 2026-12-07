# Контракт tool-runner (П3 ↔ П2)

П3 запускает инструменты внутри sandbox-контейнера. Код инструментов пишет П2.
Чтобы не связывать П3 с конкретными функциями, используется один JSON-протокол.

## 1. Как П3 вызывает инструмент
`DockerSandbox.execute_tool()` выполняет команду из настройки
`NEMO_SANDBOX_RUNNER_COMMAND` (по умолчанию
`python -P -m nemo_tools.runner`; флаг `-P` не даёт файлам из `/workspace` подменить пакет `nemo_tools`) и передаёт запрос через переменную окружения:

```text
NEMO_TOOL_REQUEST = base64(JSON)
```

JSON-запрос:

```json
{
  "tool": "read_file",
  "arguments": {"path": "notes/profile.md"},
  "workdir": "/workspace",
  "user_id": "11111111-1111-1111-1111-111111111111",
  "task_id": "33333333-3333-3333-3333-333333333333",
  "conversation_id": "22222222-2222-2222-2222-222222222222",
  "traceparent": "00-...-...-01"
}
```

Дополнительно P3 передаёт в контейнер лимиты:

```text
NEMO_WORKSPACE_MAX_FILE_BYTES
NEMO_WORKSPACE_QUOTA_BYTES
NEMO_WORKSPACE_MAX_READ_BYTES
```

Ответ - **одна JSON-строка в stdout**:

```json
{
  "ok": true,
  "content": "# Профиль\nИмя: Алёша",
  "error_code": null,
  "truncated": false,
  "extra_instructions": null,
  "metadata": {
    "changed_paths": ["notes/plan.md"]
  }
}
```

`metadata.changed_paths` - список относительных путей, которые инструмент
создал, изменил или удалил. P3 использует его только как подсказку: проверяет
файлы через `stat`/`sync_workspace` и обновляет `workspace_files` по факту.
Если поле отсутствует, P3 делает полный `sync_workspace`.

При ошибке:

```json
{
  "ok": false,
  "content": "Файл не найден: notes/profile.md",
  "error_code": "not_found",
  "truncated": false,
  "extra_instructions": null,
  "metadata": {}
}
```

Ошибки инструмента - это **данные**, а не падение процесса. Исключение внутри
handler'а перехватывается harness'ом и возвращается как `tool_error`.

## 2. Reference harness

В репозитории есть `runtime/tool_runner.py`. П2 может использовать его как
основу для `nemo_tools.runner`:

```python
# nemo_tools/runner.py
import os

from runtime.tool_runner import main
from runtime.schemas import ToolResult


def read_file(args, ctx):
    path = f"{ctx.workdir}/{args['path']}"
    with open(path, encoding="utf-8") as file:
        return ToolResult.success(file.read())


def write_file(args, ctx):
    path = f"{ctx.workdir}/{args['path']}"
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as file:
        file.write(args["content"])
    os.replace(temp, path)
    return ToolResult.success(
        f"Записано: {args['path']}",
        metadata={"changed_paths": [args["path"]]},
    )


if __name__ == "__main__":
    raise SystemExit(main({"read_file": read_file, "write_file": write_file}))
```

Требования к образу:

- Python;
- пакет `nemo_tools` установлен;
- команда `python -m nemo_tools.runner` доступна;
- рабочая директория `/workspace`;
- нет доступа к Docker Socket и секретам.

## 3. Коды ошибок

| Код | Когда |
|---|---|
| `invalid_request` | Нет `NEMO_TOOL_REQUEST`, битый base64/JSON, нет `tool` |
| `tool_not_found` | Инструмент не зарегистрирован |
| `tool_error` | Исключение внутри handler'а |
| `not_found` | Файл/объект не найден |
| `invalid_path` | Путь пустой/некорректный |
| `path_outside_workspace` | Попытка выйти за `/workspace` |
| `quota_exceeded` | Превышена квота workspace |
| `file_too_large` | Файл больше лимита |
| `timeout` | Инструмент не успел выполниться |

## 4. Как проверить без П1

```python
from runtime.sandbox import DockerSandbox
from runtime.workspace import WorkspaceManager
from storage.database import Database
from memory.config import get_settings

settings = get_settings()
db = Database(settings.async_database_url)
workspace = WorkspaceManager(db.session_factory, settings.workspace_root)
sandbox = DockerSandbox(workspace, image="nemo-sandbox:latest")

result = await sandbox.execute_tool(
    user_id="<uuid>",
    task_id="<uuid>",
    tool_name="read_file",
    arguments={"path": "AGENTS.md"},
)
print(result.ok, result.content)
```

Если образ ещё не собран, `health()` вернёт `False`, а `execute_tool` выбросит
`SandboxUnavailable` с понятным сообщением.
