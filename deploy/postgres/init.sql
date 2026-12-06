-- Инициализация общей PostgreSQL Бурмалды.
-- Выполняется один раз при создании тома pgdata.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Таблицы users / conversations / tasks создаёт Alembic участника 4.
-- Таблицы messages / memories / context_snapshots / spend_logs создаёт
-- миграция участника 3 (storage/migrations).
