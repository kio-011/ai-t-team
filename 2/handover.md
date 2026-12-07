# Передача: что изменено в ветке `p2-integration`

Ветка отходит от `nemo-integration` (`b5fe34a`), 10 коммитов, **локальная, не запушена**. Итого 53 файла, +6588 / −44 строк. Проверка: `ruff` чист, `pytest` 520 прошли и 1 пропущен (с Docker и PostgreSQL), сквозной прогон 18/18 (`2/e2e-report.md`).

## 1. Мои файлы (участник 2)

| Что | Объём |
|---|---|
| `nemo_tools/` (16 модулей): инструменты чтения и записи, загрузчик инструкций и навыков, runner, каталог, проверка путей, лимиты | 1822 строки |
| `integrations/sandbox_tools.py`: регистрация инструментов в ядре, `SandboxInstructionLoader` | 296 |
| `Dockerfile.sandbox`: образ песочницы (205 МБ) | 40 |
| Тесты: `tests/test_nemo_tools_*.py`, `test_sandbox_tools_*.py`, `test_sandbox_image.py`, `test_roles.py`, `sandbox_fakes.py` | 368 проверок |
| Документы и сквозная проверка: `2/` | спецификации, этапы, отчёт, `2/e2e/` |

## 2. Правки в чужих файлах

Откат одной правки: `git checkout b5fe34a -- <файл>`. Откат всего этапа: `git revert <коммит>`.

| Файл | Владелец | Что изменено | Зачем | Коммит |
|---|---|---|---|---|
| `memory/config.py` | участник 3 | `sandbox_runner_command` по умолчанию `python -P -m nemo_tools.runner` (1 строка) | Без `-P` файл из `/workspace` подменяет пакет `nemo_tools` | `6b4f3c6` |
| `scripts/setup_workspace_quota.sh` | участник 3 | Лимит по умолчанию `100m` вместо `100G` | Квота должна быть на каждого пользователя, а не 100 ГБ | `6b4f3c6` |
| `docs/tool-runner.md`, `docs/deployment.md` | участник 3 | Команда runner с `-P`; пример квоты; раздел 6.2 про образ; `app` → `web` и `worker` | Соответствие коду | `6b4f3c6`, `897d5aa` |
| `.env.example` | участник 3 | Переменные `NEMO_WORKSPACES_PATH`, `NEMO_SANDBOX_USER`, `DOCKER_GID`, образ и команда runner | Описание новых настроек | `897d5aa`, `6b4f3c6` |
| `api/config.py` | участник 4 | Поле `role` (`all`, `web`, `worker`), проверка значения, `NEMO_ROLE` | Разделение процессов | `897d5aa` |
| `api/integrated.py` | участник 4 | Роли в `start()`; создание `SandboxInstructionLoader` и `instructions=` у `Agent`; регистрация инструментов, если песочница доступна; очистка кэша в конце задачи; фоновая очистка простаивающих контейнеров (`_janitor`) | Подключение инструментов и разделение web/worker | `14f0f30`, `897d5aa`, `e25efda` |
| `api/worker.py` | участник 4 (новый файл) | Вход worker, остановка по SIGTERM, `--check` | Worker без HTTP | `897d5aa` |
| `integrations/agent_bridge.py` | участник 4 | `AgentContext(on_compacted=...)`, вызывается после сжатия контекста | Сброс вложенных инструкций | `14f0f30` |
| `Dockerfile.interface` | участник 4 | `COPY nemo_tools` | Каталог описаний подключается на стороне приложения | `14f0f30` |
| `README.md` | участник 4 | Команды `web worker` вместо `app` | Соответствие Compose | `897d5aa` |
| `docker-compose.yml` | участники 3 и 4 | Общий блок `x-nemo-app`; сервисы `web` и `worker` вместо `app`; сокет только у `worker`; bind mount рабочих папок с одинаковым путём; сервис `sandbox-image` (профиль `build`); именованный том `workspaces` убран | Решение A | `897d5aa`, `6b4f3c6` |
| `deploy/postgres/init.sql`, `docker-compose.yml` (сервис `litellm`) | участник 3 | LiteLLM получает **свою базу `litellm`** (создаётся в `init.sql`) вместо базы приложения | В общей базе LiteLLM отказывается стартовать: «cannot automatically baseline this database» (его миграции Prisma не принимают базу с чужими таблицами). Найдено при первом `docker compose up` | этот коммит |
| `storage/models.py`, `storage/migrations/versions/20261207_0003_tool_call_id_text.py` | участник 3 | `messages.tool_call_id`: `VARCHAR(128)` → `TEXT`, индекс по нему снят | Gemini 3 кладёт подпись размышления в идентификатор вызова (LiteLLM, родной провайдер `gemini/`): идентификатор длиннее 128 символов, запись tool-сообщения падала, задача заканчивалась `internal_error`. Поиска по полю нет, а B-tree индекс не принимает значения больше ~2,7 КБ. Найдено на настоящей модели | этот коммит |
| `config/litellm.gemini.yaml` | участник 1 (новый файл) | Конфиг LiteLLM для Google Gemini через родной провайдер; выбор `LITELLM_CONFIG=config/litellm.gemini.yaml` | Через OpenAI-совместимый адрес Google клиент ядра теряет подпись, второй запрос получает HTTP 400 | этот коммит |
| `api/static/app.js`, `api/static/style.css`, `api/integrated.py` (+1 поле), `.github/workflows/ci.yml`, `tests/frontend-markdown.test.cjs` | участник 4 | Безопасный рендер Markdown в ответах ассистента (жирный, курсив, код, блоки кода, списки, таблицы, цитаты, ссылки только http(s)/mailto, HTML не исполняется). Вызов инструмента и его результат стали одной сворачиваемой строкой («Запись файла demo/plan.md · Создан файл…») вместо сырого JSON и пустых пузырей NEMO. В API сообщений добавлено поле `tool_call_id` для сопоставления вызова и результата | Ответы показывались сырым текстом (`**`, ``` ```, `[ссылка](url)`), результаты инструментов как JSON. Найдено при ручной проверке на настоящей модели | этот коммит |
| `memory/long_term.py`, `tests/test_long_term.py` | участник 3 | Поиск без векторов теперь по основам слов запроса (раньше `ILIKE` по всему вопросу целиком, и «Что ты обо мне знаешь?» не находило ни одного факта); при включённых векторах результаты дополняются совпадениями по словам; новый `backfill_embeddings()` досчитывает векторы для записей, созданных до включения эмбеддингов | Долговременная память не работала между чатами. Найдено при ручной проверке | этот коммит |
| `config/litellm.gemini.yaml`, `api/integrated.py` | участники 1 и 4 | В конфиг добавлена модель `embedding` (`gemini-embedding-001`, 768 измерений под схему pgvector); worker при старте один раз досчитывает векторы (`_backfill_embeddings`); включается переменной `LITELLM_EMBEDDING_MODEL=embedding` | Векторный поиск был выключен: эмбеддинг-модель не была задана | этот коммит |
| `pyproject.toml` | общий | Пакет `nemo_tools*`; `pyyaml` в `dev` (для тестов Compose) | Сборка и тесты | `74db8d3`, `897d5aa` |
| `.github/workflows/ci.yml` | участник 2 по задаче | Job `sandbox`: сборка образа, проверка runner, тесты с Docker | Образ и CI | `e25efda` |
| `docs/to-agree.md` | участник 3 | Строки с решениями П2 и новый раздел «Шаг П2» | Согласование | этот коммит |

Участник 1 (`agent_core/`): правок нет.

## 3. Тексты вопросов (отправляете вы)

**Участнику 3.**
1. Принять флаг `-P` в команде runner и изменение значения по умолчанию в `memory/config.py`.
2. Перенести проверку `check_operation(shell)` внутрь `RuntimeService.run_shell`: сейчас её нет на этом пути, команда запускалась в заполненной папке (я закрыл это в склейке).
3. Вызывать `cleanup_idle_sandboxes` самим рантаймом: метод никто не вызывал, контейнеры копились бы (я добавил вызов в worker).
4. Имя контейнера получается `nemo-user--<uuid>` (двойной дефис): префикс уже заканчивается дефисом.
5. Принять код ошибки `binary_file`.
6. Проверить жёсткую квоту на Linux: на Mac проверяется только программная часть (файл 2 МБ остался на диске при квоте 1 МБ).

**Участнику 4.**
1. Принять разделение `web` и `worker` и три небольшие правки в `api/integrated.py`, `api/config.py`, `integrations/agent_bridge.py` (раздел 2).
2. Подтвердить расположение навыков `skills/<имя>/SKILL.md` и загрузку `AGENTS.md` в корень папки (так и работает сейчас).
3. Проверить `docker compose up` целиком: образ приложения и сервисы `web`/`worker` в контейнерах я не собирал.

## 4. Что осталось проверить

| Что | Где проверить |
|---|---|
| Жёсткая квота файловой системы (XFS, ext4) | Linux-сервер |
| Права на папки: uid из `NEMO_SANDBOX_USER` равен владельцу | Linux-сервер |
| ~~`docker compose up` с образами приложения~~ | Выполнено 2026-12-07 на Colima: все 8 сервисов поднялись, worker внутри Compose создаёт песочницы и пишет в папку хоста; не проверено только с настоящей моделью (нужен ключ) |
| Настоящая модель вместо сценарной | после поднятия LiteLLM или Ollama |
| Несколько пользователей одновременно, перезапуск worker посреди задачи | нагрузочная проверка |
| PowerShell 7 и образ под macOS | ждёт ответа преподавателя |

## 5. Как воспроизвести проверку

```bash
pip install -r requirements.lock && pip install -e ".[dev]"
docker build -f Dockerfile.sandbox -t nemo-sandbox:latest .
ruff check . && pytest -q                                   # без Docker и Postgres
NEMO_TEST_DOCKER=1 NEMO_TEST_POSTGRES_URL=postgresql+asyncpg://nemo@127.0.0.1:5433/nemo_test pytest -q
python 2/e2e/run_e2e.py --workdir ~/nemo-e2e --pg-url postgresql://nemo@127.0.0.1:5433
```
