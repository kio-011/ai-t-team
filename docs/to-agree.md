# Что нужно согласовать

Все открытые вопросы по П3 собраны здесь. Детали контрактов - в
`docs/contract-p3.md`, стыки - в `docs/p3-scope.md`.

## Блокеры

| Вопрос | Предложение П3 | Кто подтверждает |
|---|---|---|
| Embedding-модель и размерность | `nomic-embed-text`, 768; смена только через миграцию pgvector | П1 |
| Alembic head | П4 - владелец общей истории; П3 даёт ревизию, П4 ставит `down_revision` | П4 |
| Tool-runner П2 | Готов: `python -P -m nemo_tools.runner`, протокол из `docs/tool-runner.md`, `metadata.changed_paths` у `write_file`/`edit_file`, `sync_workspace` у П3 (сквозной прогон: `2/e2e-report.md`) | П3 подтверждает флаг `-P` |
| Образ `nemo-sandbox` | Готов: `Dockerfile.sandbox`; сборка `docker compose --profile build build sandbox-image`, в CI job `sandbox`; П3 запускает | П3 |
| Загрузка файлов | П4 принимает файл и передаёт в `RuntimeService.upload_file`; П3 хранит на диске | П4, П3 |
| Очередь и lease | Глобальная очередь - П4; П3 выдаёт per-user lease, второй очереди нет | П4 |
| Payload задачи | `user_id`, `conversation_id`, `task_id`, `source`, `traceparent` в каждом запросе | П4, П1 |
| `run_agent` | П4 вызывает П1; П3 получает ID и отдаёт контекст/инструменты | П1, П4 |
| Dockerfile/порты/env/healthcheck | П1/П2/П4 отдают описания сервисов; П3 собирает общий compose | П1, П2, П4 |
| Реальная Qwen через LiteLLM | Smoke-тест после поднятия Ollama/LiteLLM | П1, П3 |

## Архитектура

| Вопрос | Предложение П3 | Кто подтверждает |
|---|---|---|
| Владение песочницей | П3 эксплуатирует runtime и per-user тома; П2 отвечает за sandbox-образ и безопасность инструментов | команда |
| `AGENTS.md` / `SKILL.md` | П4 загружает в workspace П3; П2-загрузчик читает внутри sandbox | П2, П4 |
| Календарь | П4 владеет credentials/API и инструментами; П2 не делает вторую реализацию | П2, П4 |
| MCP | П1 - клиент, П4 - OAuth/consent/права | П1, П4 |
| Статусы задач | П4 пишет `tasks`; П3 логирует и связывает по `trace_id` | П4 |
| Предпочтения пользователя | `users.timezone` - П4; остальные предпочтения - `memories` П3 (`kind='preference'`) | П4 |
| P3: библиотека или HTTP-сервис | Для MVP - Python-пакет; HTTP-адаптер только при разнесении сервисов | команда |
| Docker-доступ | Решение A: сервисы `web` (без Docker) и `worker` (единственный с `docker.sock`), роль в `NEMO_ROLE`, вход `python -m api.worker` | П3, П4 подтверждают |
| Формат Message API | Python-методы `MemoryService` / `ShortTermMemory` | П4 |
| Graceful shutdown worker | SIGTERM → worker завершает текущую задачу → `flush()` П3 → выход | П4, П3 |

## Лимиты и эксплуатация

| Вопрос | Предложение П3 | Кто подтверждает |
|---|---|---|
| Квоты | Жёсткая квота 100 МБ **на пользователя** через XFS/ext4 project quota на Linux (скрипт: `100m`, не `100G`); на dev только программная проверка. Жёсткую квоту ещё не проверяли на Linux | команда |
| `sandbox_user` | uid:gid владельца workspace на Linux; в Compose `NEMO_SANDBOX_USER`, по умолчанию `10001:10001` (пользователь образа приложения) | П3, П2 |
| Том workspace | Решено: bind mount с одинаковым путём на хосте и в `web`/`worker` (`NEMO_WORKSPACES_PATH`); named volume не подходит: демон Docker не видит путь внутри контейнера | П3, П4 подтверждают |
| Очистка workspace | П3 по TTL; П4 может запросить очистку через `RuntimeService` | П4 |
| Lease: таблица или advisory lock | Таблица `user_leases` в PostgreSQL | П3 |
| Пул соединений | Каждый сервис - свой пул; общий лимит PostgreSQL согласовать | П3, П4 |
| Хранение истории | Нужна ли архивация старых сообщений после compaction | команда |
| Наблюдаемость | Jaeger как backend; если команда выберет Langfuse/Phoenix - поменять exporter | команда |
| Сервер | Хост, домен, TLS, cron/systemd для бэкапов | команда |
| CI/CD | Сборка образов и деплой - П2; П3 даёт тесты и compose | П2, П3 |
| Бэкап per-user томов | Отдельно от `pg_dump`, тот же retention | П3, П4 |

## Шаг П2: решения, которые ждут подтверждения

Подробности и список правок в чужих файлах: `2/handover.md`.

| Вопрос | Решение П2 | Кто подтверждает |
|---|---|---|
| Запуск runner | `python -P -m nemo_tools.runner`: без `-P` файл `nemo_tools/` в `/workspace` подменяет пакет (проверено тестом); значение по умолчанию в `memory/config.py` изменено | П3 |
| Где лежат навыки | `skills/<имя>/SKILL.md` в рабочей папке; имя навыка равно имени каталога | П4 (загрузка), команда |
| Вложенные `AGENTS.md` | Подмешиваются в `extra_instructions` результатов `read_file`/`write_file`/`edit_file` один раз на задачу; лимит 8 КБ на файл, 14 КБ на ответ; состояние в `/tmp/nemo_state/<task_id>.json` внутри контейнера; сброс после сжатия контекста (`reset_instructions`) | П1, П3 |
| Код ошибки `binary_file` | Файл не текст в UTF-8; остальные коды из `docs/tool-runner.md` | П3 |
| Проверка shell до запуска | `run_shell` идёт мимо `execute_tool`, поэтому проверка `check_operation(shell)` делается в склейке; лучше перенести в `RuntimeService.run_shell` | П3 |
| Очистка простаивающих песочниц | `cleanup_idle_sandboxes` никто не вызывал: `worker` вызывает раз в 5 минут; лучше перенести в рантайм | П3, П4 |
| Лимит `write_file` | Ядро не пропускает аргументы больше 64 КБ, поэтому большие файлы создаются через `run_shell` или загрузку | П1 |

## Правило

Если вопрос решён - переносим формулировку в `docs/contract-p3.md` или
`docs/p3-scope.md` и удаляем строку отсюда.
