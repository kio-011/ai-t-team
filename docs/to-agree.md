# Что нужно согласовать

Все открытые вопросы по П3 собраны здесь. Детали контрактов - в
`docs/contract-p3.md`, стыки - в `docs/p3-scope.md`.

## Блокеры

| Вопрос | Предложение П3 | Кто подтверждает |
|---|---|---|
| Embedding-модель и размерность | `nomic-embed-text`, 768; смена только через миграцию pgvector | П1 |
| Alembic head | П4 - владелец общей истории; П3 даёт ревизию, П4 ставит `down_revision` | П4 |
| Tool-runner П2 | JSON-протокол из `docs/tool-runner.md`; P2 добавляет `metadata.changed_paths`, P3 уже делает `sync_workspace` | П2 |
| Образ `nemo-sandbox` | П2 даёт `Dockerfile.sandbox` и код инструментов; П3 собирает и запускает | П2, П3 |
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
| Docker-доступ | Сокет только у P3 runtime; P1/P2/P4 и sandbox без сокета | П3, П4 |
| Формат Message API | Python-методы `MemoryService` / `ShortTermMemory` | П4 |
| Graceful shutdown worker | SIGTERM → worker завершает текущую задачу → `flush()` П3 → выход | П4, П3 |

## Лимиты и эксплуатация

| Вопрос | Предложение П3 | Кто подтверждает |
|---|---|---|
| Квоты | Жёсткая квота 100 МБ через XFS/ext4 project quota на Linux; на dev только polling без гарантии | команда |
| `sandbox_user` | uid:gid владельца workspace на Linux; пусто на Windows | П3, П2 |
| Том workspace | Named volume `workspaces` / одинаковый host path для runtime и Docker | П3, П4 |
| Очистка workspace | П3 по TTL; П4 может запросить очистку через `RuntimeService` | П4 |
| Lease: таблица или advisory lock | Таблица `user_leases` в PostgreSQL | П3 |
| Пул соединений | Каждый сервис - свой пул; общий лимит PostgreSQL согласовать | П3, П4 |
| Хранение истории | Нужна ли архивация старых сообщений после compaction | команда |
| Наблюдаемость | Jaeger как backend; если команда выберет Langfuse/Phoenix - поменять exporter | команда |
| Сервер | Хост, домен, TLS, cron/systemd для бэкапов | команда |
| CI/CD | Сборка образов и деплой - П2; П3 даёт тесты и compose | П2, П3 |
| Бэкап per-user томов | Отдельно от `pg_dump`, тот же retention | П3, П4 |

## Правило

Если вопрос решён - переносим формулировку в `docs/contract-p3.md` или
`docs/p3-scope.md` и удаляем строку отсюда.
