# Миграции П3

## Важно

В общем проекте **единая история Alembic принадлежит участнику 4**. Этот каталог
нужен для автономной разработки модуля памяти и как готовый набор ревизий,
который П4 переносит/мержит в общую историю.

При переносе:

1. Не создавайте второй `alembic.ini` и второй каталог `versions/` в репозитории.
2. Скопируйте файл ревизии в общий `migrations/versions/`.
3. Замените `down_revision = None` на head участника 4 (например,
   `"p4_0001_core"`).
4. Убедитесь, что таблицы `users`, `conversations`, `tasks` созданы раньше.
5. Проверьте `alembic upgrade head` на чистой базе.

## Автономный запуск (только для разработки П3)

```bash
# 1. Поднять PostgreSQL с pgvector
docker compose up -d postgres

# 2. Создать минимальные заглушки users/conversations/tasks
python -m storage.dev_bootstrap

# 3. Применить миграции П3
alembic upgrade head
```

## Почему down_revision = None

Это позволяет прогнать миграции на пустой базе в отрыве от backend П4.
В общем репозитории это значение обязательно меняется.

## `alembic check` и autogenerate

В автономном режиме `alembic check` не работает: `Base.metadata` П3 содержит
внешние ключи на `users` / `conversations` / `tasks`, но сами таблицы П4 в
метаданные не импортированы. В общем репозитории `storage/migrations/env.py`
должен импортировать ORM-модели участника 4 рядом с `storage.models`, тогда
autogenerate увидит полную схему.

`alembic upgrade head` от этого не зависит и работает в обоих режимах.
