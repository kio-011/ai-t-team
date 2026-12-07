# Базовая линия до правок участника 2

Клон: ветка `nemo-integration`, коммит `b5fe34a`. Python 3.13.16, зависимости из `requirements.lock` (+ pytest, pytest-asyncio, ruff).

| Проверка | Результат |
|---|---|
| `ruff check .` | замечаний нет |
| `pytest -q` без Postgres и Docker | 149 прошли, 4 пропущены |
| `pytest -q` с `NEMO_TEST_POSTGRES_URL` (PostgreSQL 18 + pgvector 0.8.7, порт 5433) | 151 прошёл, 2 пропущены |
| `tests/test_sandbox_integration.py` с `NEMO_TEST_DOCKER=1`, образ `python:3.12-slim` | проходит, если рабочая папка доступна демону Docker |

Пропуски: живая проверка GitHub (`test_github_mcp.py`); сквозной тест песочницы без `NEMO_TEST_DOCKER`.

Целевая среда: Linux-сервер. Особенности dev-запуска на macOS (Colima) в план не входят.
