# Шаг участника 2 в сборке `nemo-integration`: как подключить инструменты, чтобы всё заработало

Статус: спецификация. Составлена по коду ветки `nemo-integration` (коммит `b5fe34a`), склонированной отдельно от рабочего проекта. Ничего из чужого кода в этой папке не менялось и не запускалось; файл описывает, **что именно должно появиться и где**. Пометки: **[П2]** делаю я, **[П4]**/**[П3]**/**[П1]** нужна правка в чужом коде (я её только запрашиваю), **[решение]** нужно решение команды.

## 1. Цель

Через сайт или CLI пользователь пишет «создай файл `notes/plan.md` с планом» или «найди в моих файлах слово X». Агент вызывает файловые инструменты, они выполняются в контейнере пользователя, результат возвращается модели. Загруженный пользователем `AGENTS.md` влияет на ответы.

**Критерий готовности** (сквозной сценарий):
1. Пользователь загружает `AGENTS.md` через сайт или `nemo upload`.
2. Пишет: «создай `hello.py`, который печатает привет, и запусти его».
3. Агент вызывает `write_file`, затем `run_shell`; в ответе есть вывод программы.
4. Файл виден в списке файлов сайта; в `workspace_files` его размер совпадает с диском.
5. Попытка записать `../x` блокируется; запись 200 МБ скриптом в папку с квотой 100 МБ останавливается на лимите (Linux с project quota).

## 2. Что есть в сборке сейчас (факты из кода)

| Факт | Где |
|---|---|
| Реестр: только `memory_remember` и GitHub MCP, моих инструментов нет | `api/integrated.py`, `IntegratedGateway.__init__`, `start` |
| `Agent(...)` создан без `instructions=`, `AGENTS.md` не загружается | `api/integrated.py`; параметр `instructions` в `agent_core/agent.py:34` |
| Ядро вызывает `InstructionLoader.load(context)` **на каждой итерации** цикла | `agent_core/agent.py:121` |
| Результат инструмента ограничен 32 КБ целиком, больше заменяется ошибкой | `agent_core/tools.py:172`, константа `max_result_bytes` |
| Worker и веб-API в **одном** процессе и контейнере `app` (решено разделить, раздел 8) | `IntegratedGateway._worker` внутри `create_app` |
| В Compose у `app` нет `docker.sock`, контейнер не может запускать песочницу | `docker-compose.yml`, сервис `app` |
| Том `workspaces` смонтирован в `app` как `/app/data/workspaces` | там же |
| Песочница ищет образ `nemo-sandbox:latest`; его нет и никто не собирает | `memory/config.py:74`, `runtime/sandbox.py` (`_require_image`) |
| Контейнер песочницы: `sleep infinity`, корень только для чтения, `/tmp` в памяти с `noexec`, `cap_drop=ALL`, сеть выключена, `HOME=/tmp` | `runtime/sandbox.py`, `_ensure_sync` |
| Вызов инструмента: `python -m nemo_tools.runner`, запрос в `NEMO_TOOL_REQUEST` | `memory/config.py:65` (`sandbox_runner_command`) |
| `execute_tool` сам делает `check_operation` до и `sync_workspace` после | `runtime/sandbox.py:307` |
| Загрузка файла: `runtime.upload_file(path=имя файла)`, значит `AGENTS.md` лежит в корне папки | `api/integrated.py`, ветка `files` |
| Занять пользователя (lease) worker умеет сам, `execute_tool` его не берёт | `api/integrated.py`, `_worker` |

## 3. Что нужно добавить: сводка

| # | Что | Кто | Файл (новый или правка) |
|---|---|---|---|
| 1 | Пакет `nemo_tools`: инструменты, runner, загрузчик инструкций, каталог описаний | П2 | `nemo_tools/` (новый) |
| 2 | Образ песочницы | П2 | `Dockerfile.sandbox` (новый) |
| 3 | Сборка образа в Compose | П2 + П3 | `docker-compose.yml`, сервис `sandbox-image` с профилем `build` |
| 4 | Регистрация инструментов в реестре ядра | П2 пишет функцию, П4 вызывает | `integrations/sandbox_tools.py` (новый), одна строка в `api/integrated.py` |
| 5 | Подключение загрузчика инструкций | П2 пишет класс, П4 передаёт | тот же файл, `Agent(..., instructions=...)` |
| 6 | Доступ к Docker без риска для веб-части: **решение A**, отдельный `worker` с сокетом, `web` без него | П4 (код, Compose), П3 (согласовать) | `docker-compose.yml`, `api/integrated.py`, `api/worker.py` (новый) |
| 7 | Одинаковый путь рабочих папок для приложения и Docker | П3 + П4 | `docker-compose.yml`, `.env.example` |
| 8 | Тесты | П2 | `tests/test_nemo_tools_*.py`, `tests/test_sandbox_tools_glue.py` |

## 4. Пакет `nemo_tools` [П2]

Стандартная библиотека, без импортов чужого кода.

- **Инструменты:** `read_file`, `list_dir`, `find_files`, `search_text` (**готовы**), `write_file`, `edit_file`, `load_skill`.
- **Служебные вызовы** (не показываются модели): `get_instructions`, `get_skills_index`, `reset_instructions`.
- **Runner `nemo_tools.runner`:** читает `NEMO_TOOL_REQUEST` (base64 JSON `{tool, arguments, workdir, user_id, task_id, conversation_id, traceparent}`), выбирает обработчик, печатает **одну JSON-строку** `{ok, content, error_code, truncated, extra_instructions, metadata}`. Любое исключение превращается в `ok=false`, `error_code=tool_error`. Неизвестный инструмент даёт `tool_not_found`. Непарсируемый запрос даёт `invalid_request`.
- **Лимиты** читает из `NEMO_WORKSPACE_MAX_FILE_BYTES`, `NEMO_WORKSPACE_QUOTA_BYTES`, `NEMO_WORKSPACE_MAX_READ_BYTES` (их передаёт `DockerSandbox.execute`).
- **`metadata.changed_paths`** у `write_file` и `edit_file`. Пустой список для читающих инструментов (запрос к П3: не делать для них полный `sync_workspace`, см. раздел 10).
- **Каталог описаний** (`nemo_tools/catalog.py`): список словарей в формате `ToolSpec` участника 3: `name`, `description`, `parameters` (JSON Schema, `additionalProperties: false`), `executor="sandbox"`, `available`, `unavailable_reason`. Туда входят семь моих инструментов и `run_shell` (`command`, `timeout?`). Чистые данные.

**Бюджет ответа.** В реестр идёт результат вида `{"data": <весь ToolResult>, "error": null}` и всё должно уложиться в 32 КБ. Поэтому: бюджет моего `content` 30 КБ минус `metadata` минус `extra_instructions` (в коде этого вычитания ещё нет, добавить), минус около 100 байт на `metadata.workspace`, который добавляет `DockerSandbox` после меня. Запас 1 КБ это покрывает.

### Правила записи
Временный файл с уникальным именем в той же папке, `fsync`, затем `os.replace`. При любой ошибке временный файл удаляется. Размер результата проверяется до записи (10 МБ). `ENOSPC` → `quota_exceeded`. Права существующего файла сохраняются.

### Загрузчик инструкций
- Корневой `AGENTS.md` и вложенные (ближайший главнее); вложенные подмешиваются в `extra_instructions` результатов `read_file`, `write_file`, `edit_file`, если ещё не показывались в этой задаче.
- Состояние «что показано» хранится в `/tmp/nemo_state/<task_id>.json` (в контейнере `/tmp` в памяти, не `noexec`-критично для данных). Сброс: `AGENTS.md` изменился (по времени изменения) или вызван `reset_instructions`. Если контейнер пересоздан, инструкции просто показываются заново.
- Размер: до 8 КБ на файл `AGENTS.md`, дальше обрезка с пометкой.
- Расположение навыков: `skills/<имя>/SKILL.md` в корне папки пользователя **[решение]**, в `get_skills_index` попадают `name` и `description` из начала файла.

## 5. Образ песочницы [П2]

`Dockerfile.sandbox` в корне репозитория; тег `nemo-sandbox:latest` (это то, что ищет `DockerSandbox`).

- База `python:3.12-slim`; `bash`, `coreutils`, `findutils`, `grep` (по умолчанию есть); PowerShell 7 в первой версии нет.
- `nemo_tools` копируется в `site-packages` через `pip install` (корень контейнера только для чтения, подкладывать код во время работы нельзя).
- Пользователь без прав root с **тем же uid:gid, что владелец папок** на хосте (`NEMO_SANDBOX_USER`), создаётся при сборке с аргументами `UID` и `GID`.
- `WORKDIR /workspace`, `ENV PYTHONDONTWRITEBYTECODE=1`.
- `HEALTHCHECK`: `python -c "import nemo_tools.runner"`.
- Никаких секретов и сетевых пакетов сверх нужного.

## 6. Регистрация инструментов в ядре [П2 функция, П4 вызов]

Новый файл `integrations/sandbox_tools.py` (в стиле `integrations/participant4_tools.py`; **это интерфейс между моим каталогом и ядром**, у него нет другого владельца):

```
register_sandbox_tools(registry, runtime, specs)
```

Для каждой записи каталога с `executor == "sandbox"` и `available == True` создаётся `ToolDefinition(name, description, parameters, handler)`, где `handler(arguments, context)`:

1. `context.check_cancelled()`.
2. `result = await runtime.execute_tool(user_id=context.user_id, task_id=context.task_id, tool_name=name, arguments=arguments, conversation_id=context.conversation_id, traceparent=context.traceparent)` (для `run_shell` вместо этого `runtime.run_shell(...)`).
3. Преобразование: `result.ok` → `ToolResult(data=<flat dict: content, truncated, extra_instructions, metadata>)`; не ok → `ToolResult(error=ErrorInfo(code=result.error_code or "tool_error", message=result.content))`.
4. Исключения рантайма (`SandboxUnavailable`, `UserBusy`, таймаут и т. д.) превращаются в `ErrorInfo` с кодом исключения. Падать наружу обработчик не должен.

В `api/integrated.py` после создания реестра добавляется **одна** строка вызова этой функции **[П4]**. Если Docker недоступен (`runtime.sandbox.health()` ложно), инструменты не регистрируются с `available=false`, чат работает без файлов и с понятным сообщением.

Сообщение о недоступном Docker должно быть видно в `/api/v1/health` или логе при старте, а не только при первом вызове.

## 7. Загрузчик инструкций в ядре [П2 класс, П4 передаёт]

В том же файле класс `SandboxInstructionLoader` (протокол `InstructionLoader.load(context) -> Sequence[str]`).

Так как ядро вызывает `load` **на каждой итерации**, а у меня загрузка идёт через контейнер, нужен **кэш на хосте**: словарь `task_id → кортеж строк`. Первый вызов в задаче делает `get_instructions` и `get_skills_index` через `execute_tool`, остальные берут из кэша. Кэш сбрасывается при завершении задачи и по сигналу «контекст сжат». Сигнал: **[решение]** кто вызывает `reset` (предложение: `AgentContext.prepare` участника 3 при `needs_compaction`).

В `Agent(...)` добавляется `instructions=SandboxInstructionLoader(runtime)` **[П4]**.

Если контейнер недоступен, загрузчик возвращает пустой кортеж и пишет предупреждение: чат продолжает работать.

## 8. Docker и доступ к нему: решение A (worker отдельно)

**Решено:** веб-часть и worker разделяются на два контейнера. Сокет Docker есть только у worker.

Проблема, которую это закрывает: `execute_tool` требует `docker.sock`, а `app` одновременно принимает запросы из интернета. Сокет в нём значит, что взлом веб-части даёт доступ к хосту.

### Что меняется

| Сервис | Роль | `docker.sock` | Порты | Что делает |
|---|---|---|---|---|
| `web` | `NEMO_ROLE=web` | нет | `8000` наружу | Авторизация, чаты, задачи (запись в БД), загрузка и список файлов (`upload_file`, `list_files` работают с диском без Docker), напоминания, отмена как флаг в БД |
| `worker` | `NEMO_ROLE=worker` | да (только он) | нет входящих | Берёт задачи из очереди, запускает агента, регистрирует мои инструменты, вызывает `execute_tool`, делает `cancel` по флагу |

- Один образ `Dockerfile.interface`, две команды запуска. `web`: `uvicorn api.main:create_app ...`. `worker`: отдельная точка входа, например `python -m api.worker`, которая создаёт `IntegratedGateway` и запускает только `_worker`, без HTTP **[П4]**.
- `IntegratedGateway` при `NEMO_ROLE=web` не запускает `_worker` и не создаёт реестр инструментов песочницы; при `worker` не поднимает сайт.
- **Отмена уже работает через БД:** веб ставит `cancel_requested`, `_monitor` у worker читает флаг и вызывает `runtime.cancel`. Прямая связь между сервисами не нужна.
- **Моя часть работает только в `worker`:** `register_sandbox_tools` и `SandboxInstructionLoader` вызываются там, где создаётся `Agent`. Веб-контейнер `nemo_tools` не использует (для каталога описаний образ `web` всё равно копирует пакет, это чистые данные).
- Healthcheck: `web` проверяет `/api/v1/health` без Docker; `worker` проверяет `runtime.sandbox.health()` (Docker и образ) и пишет результат в лог и в таблицу или файл, который читает healthcheck Compose.

### Как worker получает доступ к сокету

```yaml
worker:
  build: {context: ., dockerfile: Dockerfile.interface}
  command: ["python", "-m", "api.worker"]
  environment:
    NEMO_ROLE: worker
    NEMO_WORKSPACE_ROOT: /srv/nemo/workspaces
  volumes:
    - /var/run/docker.sock:/var/run/docker.sock
    - /srv/nemo/workspaces:/srv/nemo/workspaces
  group_add: ["${DOCKER_GID}"]
  depends_on:
    memory-migrate: {condition: service_completed_successfully}
```

`group_add` с gid группы `docker` на хосте нужен, потому что процесс в контейнере работает от пользователя `nemo` (uid 10001) без root. У `web` нет ни `docker.sock`, ни `group_add`.

### Что остаётся риском

Worker с сокетом по-прежнему имеет доступ к хосту, но он не принимает входящих запросов и не отдаёт сообщения пользователя в веб-протоколы, кроме как через БД. Это существенно уже, чем сокет в веб-контейнере. Полная изоляция (rootless Docker, прокси сокета с фильтром, gVisor) отложена. Записать это в `docs/to-agree.md`.

## 9. Путь к рабочим папкам [П3 + П4]

`DockerSandbox` передаёт демону Docker **путь внутри процесса приложения** (`workspace.user_root(...).resolve()`) как путь на хосте. Сейчас том смонтирован как `/app/data/workspaces`; демон Docker такого пути на хосте не знает и подмонтирует пустую папку.

Решение: в Compose для сервиса, который запускает песочницу, использовать bind mount с **одинаковым путём** на хосте и в контейнере:

```
volumes:
  - /srv/nemo/workspaces:/srv/nemo/workspaces
environment:
  NEMO_WORKSPACE_ROOT: /srv/nemo/workspaces
```

На сервере `/srv/nemo/workspaces` лежит на XFS с project quota (`scripts/setup_workspace_quota.sh`; в скрипте нужно исправить лимит с `100G` на `100m` и вызывать его для новых пользователей). На dev-машине (macOS, Windows) жёсткой квоты нет, это записано в `docs/deployment.md`.

Владелец папок и `NEMO_SANDBOX_USER` должны совпадать (uid:gid), иначе процесс песочницы не сможет писать или рантайм не сможет удалять.

## 10. Запросы к другим участникам (кратко)

| Кому | Что |
|---|---|
| П3 | Не вызывать полный `sync_workspace` после читающих инструментов (пустой `changed_paths` сейчас считается «поля нет»). Исправить лимит в `setup_workspace_quota.sh` и квотировать новых пользователей. Принять код `binary_file`. Решить `reset_instructions`. |
| П4 | Одна строка регистрации и `instructions=` в `api/integrated.py` (в `worker`). **Разделить `web` и `worker`** (раздел 8): переменная `NEMO_ROLE`, точка входа `api/worker.py`, два сервиса в Compose, сокет только у `worker`. Одинаковый путь к рабочим папкам в Compose. |
| П1 | Ничего в коде. Подтвердить, что обработчик инструмента может быть `async` и возвращать `ToolResult(data=...)` (так уже сделано в `memory_remember`). |

## 11. Тесты [П2]

1. **Юнит** (без Docker): инструменты чтения и записи, runner (прогон с `NEMO_TOOL_REQUEST` в процессе), загрузчик инструкций, каталог (схемы валидны по `Draft202012Validator`, имена соответствуют `[A-Za-z0-9_-]{1,64}`).
2. **Стык с ядром** (без Docker): `tests/test_sandbox_tools_glue.py` с поддельным `runtime`, который вызывает мой runner напрямую как функцию. Проверяет регистрацию в настоящем `ToolRegistry`, преобразование результата, ошибки и кэш `SandboxInstructionLoader` (ядро вызывает `load` много раз за задачу, контейнер один раз). Образец: `tests/test_integrated_stack.py`.
3. **Образ**: `docker build -f Dockerfile.sandbox`, `docker run ... python -m nemo_tools.runner` с запросом на `list_dir`; проверка, что не root и корень только для чтения. Нужен Docker (на моей машине пока не установлен).
4. **Сквозной сценарий** из раздела 1 на машине с Docker, вручную по скрипту; квота 200 МБ только на Linux.

## 12. Порядок работ

1. Довести пакет: `write_file`, `edit_file` (атомарно, `changed_paths`), служебные вызовы.
2. Загрузчик инструкций, `load_skill`, файл состояния.
3. Runner.
4. Каталог описаний.
5. `integrations/sandbox_tools.py` (функция регистрации и загрузчик) и тест стыка.
6. `Dockerfile.sandbox`, сервис сборки образа.
7. Согласовать с П3 и П4 разделы 8–10 и внести правки в их файлы (они делают сами).
8. Сквозная проверка на машине с Docker.

Шаги 1–5 не требуют ничего от остальных, шаги 6–8 требуют Docker и решений по разделам 8 и 9.

## 13. Что остаётся открытым

- Расположение `SKILL.md` (раздел 4).
- Кто и когда вызывает `reset_instructions`.
- Нужен ли PowerShell 7 и macOS-образ (вопрос к преподавателю).
- Чья команда `run_shell`: исполняет П3, описываю я.
