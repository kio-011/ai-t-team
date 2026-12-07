# Nemo

Персональный ассистент: веб, CLI, агент, память и файловое хранилище.

В ветке `nemo-integration` подключены обновления `origin/core`: агент участника 1,
инструменты участника 2, память и runtime участника 3, веб и CLI участника 4.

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

## Инструменты и отдельный worker

Ветка `core` добавляет инструменты участника 2: чтение, создание и правку файлов,
поиск по workspace, запуск команд, инструкции `AGENTS.md` и навыки `SKILL.md`.
Для них нужен запущенный Docker Desktop и собранный образ:

```powershell
docker compose --profile build build sandbox-image
.\nemo serve
```

Локальная команда `nemo serve` по умолчанию использует `NEMO_ROLE=all`: HTTP и
агент работают в одном процессе. Без Docker или образа чат остаётся доступен,
но файловые инструменты и shell не подключаются.

В полном Docker-стеке роли разделены: `web` принимает запросы, а `worker` исполняет
их через общую БД. Docker-сокет доступен только worker. Напоминания и внешний
календарь подключаются к агенту в обоих вариантах запуска. На Windows отдельный
worker также запускается командой `.\.tools\python\python.exe -m api.worker`;
при раздельном запуске задайте `NEMO_ROLE=web` для веб-процесса.

Рекомендации по одинаковым путям workspace и правам в Linux Compose — в
[docs/deployment.md](docs/deployment.md). Жёсткие дисковые квоты требуют Linux;
на Windows действуют программные проверки размера.

Песочница содержит **Bash и PowerShell 7**. Агент выбирает оболочку аргументом
`shell` инструмента `run_shell`: `bash` по умолчанию или `powershell`.
Пример запроса в вебе или CLI:

> Через PowerShell покажи `$PSVersionTable.PSVersion`, создай `ps-demo/hello.txt`
> командой `Set-Content` и прочитай его через `Get-Content`.

PowerShell работает внутри того же Linux-контейнера, с общим workspace, тайм-аутом
и ограничениями. Windows-специфичные cmdlets, реестр и COM недоступны.
Установка в образ — из [официального репозитория Microsoft](https://learn.microsoft.com/en-us/powershell/scripting/install/install-debian).

После обновления выполните `docker compose --profile build build sandbox-image`
и перезапустите `nemo serve` (либо пересоберите `worker` для Docker-развёртывания).
При следующем обращении старая песочница заменится контейнером нового образа;
файлы в подключённом workspace сохраняются.

## Облачная модель

Облачный вариант использует ту же цепочку агента через LiteLLM. Веса модели на
компьютер скачивать не требуется. Нужны доступ к API провайдера и его API-ключ.
Пример для OpenAI; URL и модель можно заменить на другой OpenAI-совместимый API:

```dotenv
LITELLM_CONFIG=config/litellm.cloud.yaml
LITELLM_CHAT_MODEL=cloud
LITELLM_BASE_URL=http://127.0.0.1:4000/v1
LITELLM_MASTER_KEY=sk-nemo-dev
LITELLM_API_KEY=sk-nemo-dev
CLOUD_LLM_MODEL=openai/gpt-4.1-mini
CLOUD_LLM_BASE_URL=https://api.openai.com/v1
CLOUD_LLM_API_KEY=ваш_API_ключ_провайдера
LITELLM_EMBEDDING_MODEL=
```

Скопируйте `.env.example` в `.env`, если этого файла ещё нет, и измените значения
в `.env`. `CLOUD_LLM_API_KEY` — ключ провайдера, а `LITELLM_API_KEY` — ключ вашего
локального прокси, совпадающий с `LITELLM_MASTER_KEY`. Они используются на разных
участках цепочки. Ключ провайдера остаётся на сервере, браузер его не получает.
У выбранной модели должна быть поддержка function/tool calling для инструментов
агента. В облачном конфиге нет embedding-модели; оставьте её поле пустым для поиска
по подстроке.

После запуска Docker Desktop:

```powershell
docker compose up -d postgres litellm
```

Затем перезапустите `nemo serve` (сначала `Ctrl+C` в его терминале). Если весь
backend запущен в Docker, примените настройки через
`docker compose up -d --build web worker`. Для нового сообщения будет использована
выбранная облачная модель; история чатов в прежней базе сохраняется.
Ollama в этом режиме не требуется. Если она уже была запущена, её можно остановить:
`docker compose --profile local stop ollama`.

Для возврата к локальной Qwen установите `LITELLM_CONFIG=config/litellm.yaml`,
`LITELLM_CHAT_MODEL=qwen2.5:7b-instruct`, запустите профиль `local` и перезапустите
прокси/backend. При смене режима используйте ту же базу, чтобы видеть свои чаты.

Схема конфигурации: [LiteLLM YAML](https://docs.litellm.ai/docs/proxy/configs),
[OpenAI-совместимые API](https://docs.litellm.ai/docs/providers/openai_compatible).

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

Ошибка подключения GitHub MCP не останавливает запуск Nemo: в консоли появляется
предупреждение, а повторная попытка выполняется каждые 60 секунд до подключения.
Чат и локальные инструменты продолжают работать. Успешное подключение отмечается
строкой `GitHub MCP подключён: 5 инструментов`.

Google OAuth и интерфейс интеграций сохранены. Инструменты участника 2 выполняются
в пользовательской Docker-песочнице: без сети, с ограничениями CPU/памяти и
доступом только к своему workspace. На сайте ответы отображаются как Markdown,
а вызовы инструментов — сворачиваемыми строками.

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

Перед первым запуском полного стека соберите `sandbox-image` командой выше.
Полный локальный Docker-стек: `docker compose --profile local up -d --build`.
Сервис `memory-migrate` применяет общие миграции до старта `web` и `worker`. Этот вариант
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
node --test tests/frontend-chat.test.cjs tests/frontend-markdown.test.cjs
```

`tests/test_integrated_stack.py` запускает настоящий агент, память, runtime и API;
подменяется только HTTP-ответ модели. Проверяются веб/CLI, история, файлы,
отмена, инструменты, порядок задач и перенос старых данных. Проверки PostgreSQL
и Docker требуют отдельного окружения.

Первоначальные описания частей: [участник 3](docs/participant3-overview.md),
[участник 4](docs/participant4-overview.md). Их инструкции про раздельные сервисы
и bootstrap относятся к состоянию до интеграции; текущий запуск описан выше.
