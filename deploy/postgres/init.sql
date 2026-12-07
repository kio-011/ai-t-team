-- Инициализация общей PostgreSQL nemo.
-- Выполняется один раз при создании тома pgdata.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Отдельная база для LiteLLM Proxy: у него свои миграции (Prisma), и в базе с таблицами
-- приложения он отказывается запускаться («cannot automatically baseline this database»).
CREATE DATABASE litellm;

-- Таблицы users / conversations / tasks создаёт Alembic участника 4.
-- Таблицы messages / memories / context_snapshots / spend_logs создаёт
-- миграция участника 3 (storage/migrations).
