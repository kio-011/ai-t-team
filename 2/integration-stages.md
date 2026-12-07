# Этапы подключения участника 2 в `nemo-integration`

Рабочая копия: `/Users/kio/T-ii/nemo-integration` (отдельный клон ветки `nemo-integration`, коммит `b5fe34a`). Подробности и обоснования в [integration-step-spec.md](integration-step-spec.md); этот файл это порядок правок. Править можно любые файлы клона, потому что он отдельный. Каждая правка в чужих файлах помечена владельцем, чтобы потом её можно было отдать ему как предложение.

## Правила для всех этапов

- Работа в локальной ветке `p2-integration` в этом клоне. **Не пушим.** Каждый этап: один коммит, сообщение без строки соавторства.
- После этапа проходят `ruff check .` и `pytest -q` (кроме тестов, помеченных как требующие Postgres или Docker; они пропускаются сами). Если что-то красное и не моё, это записывается в раздел «Находки», а не чинится молча.
- Чужой код правится минимально и только в местах, названных в этапе.
- Этап считается готовым, когда выполнен его критерий «Готово».
- Откат любого этапа: `git revert` его коммита.

---

## Этап 0. Базовая линия

**Цель:** знать, что работало до моих правок.

- Создать `.venv` в клоне, установить зависимости (`pip install -e ".[dev]" -r requirements.txt`).
- Создать ветку `p2-integration` от `nemo-integration`.
- Прогнать `ruff check .` и `pytest -q`, записать в `2/baseline.md`: сколько тестов прошло, сколько пропущено, что красное **до** моих правок.

**Готово:** `2/baseline.md` существует, цифры записаны.

## Этап 1. Перенос готового пакета чтения

**Цель:** `nemo_tools` и его тесты лежат в клоне и проходят.

- Скопировать из рабочего проекта `nemo_tools/` (8 модулей) и `tests/test_nemo_tools_{read,paths,limits,args,result}.py`.
- `pyproject.toml` **[общий файл]**: добавить `"nemo_tools*"` в `[tool.setuptools.packages.find] include`. Другого в зависимостях не нужно: пакет на стандартной библиотеке.
- Проверить совместимость с `ruff` проекта (line-length 100, правила `E,F,I,UP,B`), поправить только мои файлы.
- Тест `test_nemo_tools_result.py` сравнивает формат с `runtime.schemas.ToolResult`: в клоне этот модуль есть, тест должен пройти.

**Готово:** 91 тест `nemo_tools` проходит; общий `pytest` не краснее базовой линии.

## Этап 2. Инструменты записи

**Файлы (мои):** `nemo_tools/write_tools.py`, `tests/test_nemo_tools_write.py`; правка `nemo_tools/read_tools.py` только для общей таблицы `HANDLERS` (вынести в `nemo_tools/registry.py`).

- `write_file(path, content)`: путь через общую проверку; размер `content` в байтах до записи (10 МБ, `file_too_large`); временный файл с уникальным именем в той же папке, запись, `fsync`, `os.replace`; при ошибке временный файл удаляется; создание недостающих родительских папок; права существующего файла сохраняются; `ENOSPC` → `quota_exceeded`; запись в каталог или по пути-символической ссылке запрещена.
- `edit_file(path, old_text, new_text)`: `old_text` непустой; ровно одно совпадение, иначе `tool_error` с понятным текстом («не найдено» / «найдено N раз, уточните»); результат тем же атомарным способом; бинарный файл → `binary_file`.
- Оба возвращают `metadata.changed_paths = [путь]`, у читающих инструментов `changed_paths = []`.
- Бюджет ответа: вычитать из `content_budget` размер `extra_instructions` (появится на этапе 3).

**Тесты:** запись нового и существующего файла; сбой записи (подмена `os.replace`/`ENOSPC`) оставляет старый файл целым и не оставляет временных файлов; одновременная запись двух потоков не портит файл; edit: 0, 1, 2 совпадения; выход за папку; файл больше 10 МБ.

**Готово:** тесты зелёные; в папке после любого сбоя нет `*.tmp`.

## Этап 3. Загрузчик инструкций и навыков

**Файлы (мои):** `nemo_tools/instructions.py`, `nemo_tools/skills.py`, `tests/test_nemo_tools_instructions.py`.

- `get_instructions(workdir)`: корневой `AGENTS.md`; список источников; порядок приоритета (ближайший главнее). Лимит 8 КБ на файл с пометкой об обрезке.
- Подмешивание вложенных `AGENTS.md`: по каталогу затронутого файла `read_file`, `write_file`, `edit_file` собирается цепочка от корня вниз; незавершённые (ещё не показанные) идут в `extra_instructions`.
- Состояние «показано»: `/tmp/nemo_state/<task_id>.json` (список путей и их mtime). Сброс при изменении файла и по `reset_instructions(task_id)`. Если `/tmp/nemo_state` недоступен, состояние считается пустым и инструкции показываются заново (без ошибки).
- `get_skills_index(workdir)`: просмотр `skills/*/SKILL.md`, из начала файла берутся `name` и `description` (формат с блоком в начале файла, как у остальных навыков в проекте); некорректные пропускаются с пометкой.
- `load_skill(name)`: полный текст, имя проверяется по регулярному выражению (без `/` и `..`), размер ограничен бюджетом ответа порциями так же, как `read_file`.
- Текст инструкций и навыков это данные: ничего не исполняется, права не расширяются.

**Тесты:** корень без вложенных; вложенные разной глубины; повторный вызов не дублирует; изменение файла сбрасывает; `reset_instructions`; битый `SKILL.md`; недопустимое имя навыка; файл больше лимита.

**Готово:** тесты зелёные; результат вместе с `extra_instructions` не превышает 30 КБ (тест на границе).

## Этап 4. Runner и каталог описаний

**Файлы (мои):** `nemo_tools/runner.py`, `nemo_tools/__main__.py`, `nemo_tools/catalog.py`, `tests/test_nemo_tools_runner.py`, `tests/test_nemo_tools_catalog.py`.

- Runner: чтение `NEMO_TOOL_REQUEST` (base64 JSON), проверка полей (`tool`, `arguments` — объект, `workdir`), построение `ToolContext` и `Limits.from_env`, вызов обработчика, печать **одной** строки JSON в stdout, код выхода 0 при любом результате инструмента; исключения → `ok=false`, `tool_error`; невалидный запрос → `invalid_request`; неизвестный инструмент → `tool_not_found`. В stderr ничего, кроме диагностики.
- Служебные вызовы `get_instructions`, `get_skills_index`, `reset_instructions` обрабатываются тем же runner.
- Каталог: словари формата `ToolSpec` (`name`, `description`, `parameters`, `executor`, `available`, `unavailable_reason`) для семи моих инструментов и `run_shell`; JSON Schema с `additionalProperties: false`, лимитами длины. Описания для модели на русском, один абзац, без лишнего.

**Тесты:** запуск `python -m nemo_tools.runner` как подпроцесса со всеми инструментами; формат ответа совпадает с `runtime.tool_runner`/`ToolResult`; плохой base64; не-объект; все схемы проходят `Draft202012Validator.check_schema`; имена подходят под `[A-Za-z0-9_-]{1,64}`.

**Готово:** сквозной прогон `write_file` → `read_file` → `edit_file` через подпроцесс runner на временной папке.

## Этап 5. Связка с ядром (без Docker)

**Файлы:** `integrations/sandbox_tools.py` **[П2, новый]**, `tests/test_sandbox_tools_glue.py` **[П2]**; правка `api/integrated.py` **[П4]**: две строки.

- `register_sandbox_tools(registry, runtime, specs)`: для каждой записи каталога с `executor="sandbox"`, `available` создаётся `ToolDefinition` (описание из каталога, обработчик по разделу 6 основной спецификации): вызов `runtime.execute_tool` (для `run_shell` — `runtime.run_shell`), перевод результата в `ToolResult(data=...)` или `ErrorInfo`, исключения рантайма в `ErrorInfo`, проверка отмены до вызова.
- `SandboxInstructionLoader(runtime)`: протокол `InstructionLoader.load(context)`; кэш `task_id → кортеж строк`; ошибка песочницы даёт пустой результат и одно предупреждение в лог; очистка кэша по завершении задачи.
- `api/integrated.py`: в `IntegratedGateway.start` после `register_github_tools` вызвать `register_sandbox_tools(...)`; в конструктор `Agent(...)` передать `instructions=SandboxInstructionLoader(self.runtime)`. Кэш и регистрация включаются только при `NEMO_ROLE != "web"` (переменная появится на этапе 6; пока по умолчанию «обе роли»).

**Тесты (подмена `runtime`, который вызывает мой runner как функцию):** инструмент попадает в `ToolRegistry`; вызов через `ToolExecutor` возвращает JSON моего результата; ошибка инструмента становится `ErrorInfo`; `SandboxUnavailable` не падает наружу; загрузчик вызывает runtime один раз за задачу при многих итерациях; отмена до вызова. Дополнить `test_integrated_stack.py` одним сценарием «модель вызывает `write_file`, затем отвечает» (подмена модели уже есть в файле).

**Готово:** новый сквозной тест проходит на SQLite без Docker; существующие тесты не краснее базовой линии.

## Этап 6. Разделение `web` и `worker`

**Файлы (чужие):** `api/integrated.py`, `api/config.py`, `api/main.py` **[П4]**; `docker-compose.yml` **[П3, П4]**.

- `Settings.role`: `NEMO_ROLE` ∈ {`web`, `worker`, `all`}, по умолчанию `all` (локальная разработка и тесты не меняются).
- `IntegratedGateway.start`: `_worker` и `register_sandbox_tools` только при `role in {"worker","all"}`. При `role="web"` не создаётся `RuntimeService` с Docker (достаточно операций с диском).
- Новая точка входа `api/worker.py`: создаёт `IntegratedGateway` с `role="worker"`, запускает `_worker`, обрабатывает SIGTERM (останавливает цикл, ждёт текущие задачи до 5 с), без HTTP-сервера.
- Compose: сервис `web` (порт 8000, `NEMO_ROLE=web`, без сокета) и `worker` (`NEMO_ROLE=worker`, `command: python -m api.worker`, сокет и `group_add`, без портов); оба зависят от `memory-migrate`; общий bind mount рабочих папок с одинаковым путём (раздел 9 основной спецификации). Сервис `app` заменяется.
- Healthcheck `worker`: проверка Docker и образа.

**Тесты:** `role="web"` не запускает worker и не регистрирует инструменты; `role="worker"` запускает; `all` как раньше; `docker compose config` валиден (если Docker есть; иначе пропуск).

**Готово:** при `NEMO_ROLE=web` в процессе нет задач, при `worker` нет HTTP; все старые тесты проходят.

## Этап 7. Образ песочницы и путь рабочих папок

**Файлы:** `Dockerfile.sandbox` **[П2, новый]**; `docker-compose.yml`, `.env.example`, `scripts/setup_workspace_quota.sh`, `docs/deployment.md` **[П3]**.

- `Dockerfile.sandbox`: `python:3.12-slim`, `pip install` пакета `nemo_tools` из копии исходников, пользователь с `UID`/`GID` из аргументов сборки (по умолчанию 10001), `WORKDIR /workspace`, `HEALTHCHECK`, без лишних пакетов. Тег `nemo-sandbox:latest`.
- Compose: сервис `sandbox-image` с `profiles: ["build"]` (собирает образ; в обычный запуск не входит); в `worker` переменные `NEMO_SANDBOX_USER=<uid>:<gid>`, `DOCKER_GID`.
- `.env.example`: `NEMO_WORKSPACE_ROOT=/srv/nemo/workspaces` (для сервера), пояснение для dev.
- `setup_workspace_quota.sh`: исправить лимит по умолчанию с `100G` на `100m`; предупреждение о новых пользователях.
- `docs/deployment.md`: короткий раздел «как собрать образ и запустить sandbox».

**Тесты:** `hadolint` (если есть) или просмотр; `docker build` (если Docker есть). Без Docker этап проверяется только чтением и `docker compose config`.

**Готово:** образ собирается; `docker run --rm nemo-sandbox:latest python -m nemo_tools.runner` с запросом на `list_dir` возвращает JSON; процесс не root, корень только для чтения.

## Этап 8. Сквозная проверка и CI

- **CI** (`.github/workflows/ci.yml` **[П2 по задаче]**): добавить шаг сборки `Dockerfile.sandbox` и дымовой запуск runner; Python остаётся 3.12 (`requires-python >=3.12`).
- **Сквозной сценарий** из раздела 1 основной спецификации на машине с Docker: `docker compose --profile build up sandbox-image`, затем `web` и `worker`; регистрация, загрузка `AGENTS.md`, задача «создай и запусти `hello.py`», проверка вывода, списка файлов, `workspace_files`, отказа `../x`; на Linux с project quota — запись 200 МБ.
- Результат записывается в `2/e2e-report.md` с командами и фактическим выводом; чего не проверяли (например, квота на macOS), пишется явно.

**Готово:** отчёт заполнен; либо сценарий проходит, либо список расхождений оформлен как вопросы владельцам.

## Этап 9. Документы и передача

- Обновить `docs/to-agree.md`: решение A, путь рабочих папок, `binary_file`, `skills/<имя>/SKILL.md`, `reset_instructions`.
- Собрать список правок в чужих файлах (`git diff --stat` по ним) для передачи владельцам: что менялось, почему, как откатить.
- Обновить `code_participant2.md` в основном проекте и сопоставить с `spec_participant2.md`.

**Готово:** список правок готов; ветка `p2-integration` остаётся локальной до решения команды.

---

## Зависимости этапов

```
0 → 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8 → 9
                         └─ 5 можно проверять до 6/7 (без Docker)
```

Этапы 1–5 проверяются без Docker. 6 нужен для работы без риска сокета; 7–8 требуют Docker (на моей машине пока не установлен: этап 8 будет выполнен на любой машине команды или после установки).

## Находки (заполняется по ходу)

Сюда записываются расхождения с чужим кодом, найденные при правках (формат: что, где, чем мешает, предложение).
