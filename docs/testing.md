# Тесты П3

Тесты проверяют контракты памяти, контекста, workspace, lease, sandbox и
наблюдаемости. По умолчанию запускаются unit-тесты на SQLite с фиктивными
LLM/embeddings. Тесты с реальными PostgreSQL и Docker включаются переменными
окружения.

## Что покрыто

| Файл | Проверяет |
|---|---|
| `test_repository.py` | сообщения, tool calls, tool results, пагинацию, выборку по задаче |
| `test_long_term.py` | add/search/update/delete, семантический поиск, изоляцию пользователей |
| `test_context.py` | бюджет токенов, группировку ходов, summary, отсутствие разрыва tool call/result |
| `test_compaction.py` | snapshot, сохранение исходной истории, порог, отмену до/после LLM |
| `test_llm_client.py` | LiteLLM-адаптер, usage, cost, rate limit, размерность embeddings |
| `test_observability.py` | JSON-логи, redaction, traceparent, аналитику расходов |
| `test_workspace.py` | path traversal, квоты, изоляцию, перезапись, метаданные без блобов |
| `test_leases.py` | acquire/renew/release, занятого пользователя, истечение TTL |
| `test_runtime_service.py` | фасад: upload/read/list/delete, lease |
| `test_sandbox.py` | валидацию cwd, разбор ответа tool-runner, таймаут |
| `test_tool_runner.py` | JSON-протокол, неизвестный инструмент, ошибки handler'а |
| `test_pg_integration.py` | pgvector на реальном PostgreSQL, поиск после «перезапуска» |
| `test_pg_runtime.py` | workspace и lease на реальном PostgreSQL |
| `test_sandbox_integration.py` | реальный Docker: команда, файл в workspace, таймаут, пересоздание |

## Unit-тесты

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Используется SQLite в памяти, `FakeLLM`, `FakeEmbedder` и временный workspace.
Docker и PostgreSQL не нужны. Интеграционные тесты помечаются `skip` без
переменных окружения.

## Интеграционные тесты PostgreSQL

Нужна отдельная тестовая БД:

```powershell
docker compose exec -T postgres createdb -U nemo nemo_test
$env:NEMO_TEST_POSTGRES_URL="postgresql+asyncpg://nemo:nemo@localhost:5432/nemo_test"
.\.venv\Scripts\python.exe -m pytest tests/test_pg_integration.py tests/test_pg_runtime.py -q
```

Тесты создают таблицы и данные в тестовой БД. Не запускайте их на production.

## Интеграционный тест Docker

```powershell
$env:NEMO_TEST_DOCKER="1"
$env:NEMO_TEST_SANDBOX_IMAGE="alpine:3.20"
.\.venv\Scripts\python.exe -m pytest tests/test_sandbox_integration.py -q
```

Образ должен быть локально. Тест создаёт контейнер, пишет файл в workspace,
проверяет таймаут и пересоздание контейнера.

## Полный прогон

```powershell
$env:NEMO_TEST_POSTGRES_URL="postgresql+asyncpg://nemo:nemo@localhost:5432/nemo_test"
$env:NEMO_TEST_DOCKER="1"
$env:NEMO_TEST_SANDBOX_IMAGE="alpine:3.20"
.\.venv\Scripts\python.exe -m pytest -q
```

## CI

GitHub Actions запускает только unit-тесты и `ruff`: в CI нет PostgreSQL и
Docker. Интеграционные тесты остаются для локальной проверки и серверного
smoke-теста. Это ожидаемое поведение, а не пропуск ошибок.

## Что тестами не покрыто

- реальный LiteLLM и Qwen;
- реальный `nemo_tools.runner` П2;
- сквозной путь П4 → П1 → П3;

Эти проверки требуют инфраструктуры и кода других участников.
