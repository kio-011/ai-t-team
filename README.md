# Nemo

Персональный ассистент: веб, CLI, агент, память и файловое хранилище.

В ветке `participant-4` соединены код участника 1 (`agent_core`) и участника 3
(`memory`, `storage`, `runtime`, `observability`) из `origin/main`.

```text
Веб / CLI → FastAPI + авторизация → очередь tasks → Agent участника 1
                                                       ↓
                                LiteLLM + инструменты + память участника 3
```

Участник 3 реализовал Python-библиотеки. Адаптеры в `api/integrated.py` и
`integrations/agent_bridge.py` связывают их с агентом. Один аккаунт и одна база
обеспечивают общие чаты для веба и CLI.

## Запуск на Windows

Из корня `ai-t-team`. Нужен Python 3.12+. Обёртка `nemo.cmd` использует `.venv`,
затем уже установленный `.tools/python`, затем системный Python.

Для новой установки:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
Copy-Item .env.example .env
```

Если уже используется `.tools/python`, обновить зависимости можно так:

```powershell
.\.tools\python\python.exe -m pip install -r requirements.lock
.\.tools\python\python.exe -m pip install -e ".[test]" --no-build-isolation
```

Запуск сайта и общего backend:

```powershell
.\nemo serve
```

Открыть **http://127.0.0.1:8000**. В локальном режиме SQLite и таблицы создаются
автоматически. При переходе со старого режима переносятся чаты, сообщения,
закрепления и файлы; исходные записи сохраняются. Старые ожидающие задачи
отменяются, чтобы случайно не запустить их повторно. Перед первым запуском с
ценными данными сохраните копию `var/interface.db` при остановленном сервере.

## Чтобы Nemo отвечал

Нужен доступный LiteLLM Proxy с моделью из `config/litellm.yaml`. В `.env`:

```dotenv
NEMO_BACKEND=integrated
LITELLM_BASE_URL=http://127.0.0.1:4000/v1
LITELLM_API_KEY=sk-nemo-dev
LITELLM_CHAT_MODEL=qwen2.5:7b-instruct
```

Ключ должен совпадать с ключом прокси. Можно использовать другой настроенный
прокси и его alias модели. Все вызовы модели проходят через клиент участника 1.
Без доступного прокси сообщение сохраняется, а задача завершается ошибкой.

Для локальной модели через запущенный Docker Desktop:

```powershell
docker compose --profile local up -d postgres ollama litellm
docker compose exec ollama ollama pull qwen2.5:7b-instruct
```

Загрузка модели требует места на диске и времени. По умолчанию долговременная
память использует поиск по подстроке. Для векторного поиска дополнительно загрузите
`nomic-embed-text` в Ollama и установите `LITELLM_EMBEDDING_MODEL=nomic-embed-text`.
Размерность `NEMO_EMBEDDING_DIM` должна соответствовать модели и схеме БД.

Для проверки только интерфейса без агента: `.\nemo serve --backend local`.

## Чат из терминала

В вебе откройте настройки и получите одноразовый код подключения CLI.
В другом терминале из той же папки:

```powershell
.\nemo login
.\nemo chat
```

Выберите чат по номеру или введите `n`. Затем пишите сообщения обычным текстом:
CLI сам отправляет их, ждёт задачу и показывает ответ. История этого же чата видна
на сайте после обновления.

Команды внутри чата: `/new`, `/chats`, `/history`, `/cancel`, `/exit`.
`Ctrl+C` во время ожидания отменяет запрос. Новый чат создаётся с первым сообщением.
Для нового чата сразу: `.\nemo chat --new`.

Команды автоматизации сохранены: `.\nemo conversations`, `.\nemo new "Название"`,
`.\nemo history <id>`, `.\nemo send <id> "Текст" --wait`, `.\nemo files`, `.\nemo --help`.

## Что подключено

- Цикл агента участника 1, вызовы LiteLLM и обработка инструментов.
- История, долговременная память, сборка контекста и compaction участника 3.
- Файлы в workspace участника 3 и блокировка одновременных задач пользователя.
- Общая очередь в БД, отмена, проверка владельца чатов и задач.
- Инструменты напоминаний, внешнего ICS-календаря и сохранения фактов в память.
- Учёт токенов и задержек в `spend_logs`. Стоимость адаптер не рассчитывает;
  финансовую статистику берите из LiteLLM.
- При заданном `GITHUB_MCP_TOKEN` подключаются инструменты чтения GitHub участника 1.

Google OAuth и интерфейс интеграций сохранены. Инструментов участника 2 и его
образа песочницы в подтянутом коде нет; исполнение произвольного кода не подключено.

## База и Docker

Для запуска из Python вся интеграция использует **DATABASE_URL**, включая модули
участника 3. По умолчанию это `sqlite:///var/interface.db`.
Для PostgreSQL используйте `postgresql+psycopg://user:password@host:5432/nemo`.
Async-драйвер для модулей участника 3 выбирается автоматически.

Единая цепочка миграций создаёт таблицы интерфейса, чатов, задач, памяти и runtime:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Для существующей dev-базы, созданной через `create_all`, не запускайте миграции
поверх неё вслепую: dev-запуск сам добавляет недостающие таблицы.
`NEMO_DEV_MODE=false` требует заранее применённых миграций.

Полный локальный Docker-стек: `docker compose --profile local up -d --build`.
Сервис `memory-migrate` применяет общие миграции до старта `app`. Этот вариант
использует PostgreSQL и отдельные Docker volumes; локальные SQLite-чаты туда
автоматически не переносятся. Для публичного размещения нужны HTTPS и
`NEMO_SECURE_COOKIE=true`; compose публикует API только на loopback.

Старый HTTP-адаптер `NEMO_GATEWAY_URL` сохранён как альтернативный вариант
развёртывания; для встроенной интеграции оставьте это поле пустым.

## Проверки

```powershell
.\.tools\python\python.exe -m pytest -q
.\.tools\python\python.exe -m ruff check .
node --check api/static/app.js
node --test tests/frontend-chat.test.cjs
```

`tests/test_integrated_stack.py` запускает настоящий агент, память, runtime и API;
подменяется только HTTP-ответ модели. Проверяются веб/CLI, история, файлы,
отмена, инструменты, порядок задач и перенос старых данных. Проверки PostgreSQL
и Docker требуют отдельного окружения.

Первоначальные описания частей: [участник 3](docs/participant3-overview.md),
[участник 4](docs/participant4-overview.md). Их инструкции про раздельные сервисы
и bootstrap относятся к состоянию до интеграции; текущий запуск описан выше.
