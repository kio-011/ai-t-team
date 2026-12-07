# Схема БД Бурмалды

Одна PostgreSQL, но владение таблицами разделено между участниками. Файлы
пользователя в БД **не хранятся** - только метаданные; содержимое лежит в
per-user workspace на диске.

## Владение

| Таблица | Владелец | Назначение |
|---|---|---|
| `users`, `conversations`, `tasks` | П4 | Аккаунты, диалоги, очередь задач |
| `messages` | П3 | История сообщений, tool calls, tool results |
| `memories` | П3 | Долговременная память + pgvector |
| `context_snapshots` | П3 | Сжатые резюме старой истории |
| `spend_logs` | П3 | Токены, стоимость, ошибки LLM |
| `workspace_files` | П3 | Метаданные файлов пользователя |
| `user_leases` | П3 | Один активный task на пользователя |

## ER-диаграмма

```mermaid
erDiagram
    users ||--o{ messages : "user_id"
    users ||--o{ memories : "user_id"
    users ||--o{ workspace_files : "user_id"
    users ||--o{ user_leases : "user_id"
    users ||--o{ spend_logs : "user_id"
    conversations ||--o{ messages : "conversation_id"
    conversations ||--o{ context_snapshots : "conversation_id"
    tasks ||--o{ messages : "task_id"

    users {
        uuid id PK
    }
    conversations {
        uuid id PK
    }
    tasks {
        uuid id PK
    }
    messages {
        uuid id PK
        uuid user_id FK
        uuid conversation_id FK
        uuid task_id FK
        string role
        text content
        jsonb tool_calls
        string tool_call_id
        string name
        jsonb metadata
        int token_count
        timestamptz created_at
    }
    memories {
        uuid id PK
        uuid user_id FK
        string kind
        text content
        jsonb metadata
        vector embedding
        timestamptz created_at
        timestamptz updated_at
    }
    context_snapshots {
        uuid id PK
        uuid conversation_id FK
        text summary
        uuid from_message_id
        uuid to_message_id
        timestamptz covers_until
        int token_count
        jsonb metadata
        timestamptz created_at
    }
    spend_logs {
        uuid id PK
        uuid user_id
        uuid conversation_id
        uuid task_id
        string model
        int prompt_tokens
        int completion_tokens
        int total_tokens
        numeric cost_usd
        int latency_ms
        string status
        string error_code
        string trace_id
        jsonb metadata
        timestamptz created_at
    }
    workspace_files {
        uuid id PK
        uuid user_id FK
        string path
        bigint size_bytes
        string sha256
        string content_type
        timestamptz created_at
        timestamptz updated_at
    }
    user_leases {
        uuid user_id PK
        uuid task_id
        timestamptz acquired_at
        timestamptz lease_until
        jsonb metadata
    }
```

## Где смотреть глазами

Adminer запущен локально:

- URL: http://localhost:8080
- System: **PostgreSQL**
- Server: **postgres**
- Username: **nemo**
- Password: **nemo**
- Database: **nemo**

Демо-данные создаёт `scripts/seed_demo.py`:

- `user_id = 11111111-1111-1111-1111-111111111111`
- `conversation_id = 22222222-2222-2222-2222-222222222222`
- `task_id = 33333333-3333-3333-3333-333333333333`

Быстрые запросы в Adminer → SQL command:

```sql
SELECT role, content, created_at
FROM messages
WHERE user_id = '11111111-1111-1111-1111-111111111111'
ORDER BY created_at;

SELECT kind, content
FROM memories
WHERE user_id = '11111111-1111-1111-1111-111111111111';

SELECT path, size_bytes, sha256, content_type
FROM workspace_files
WHERE user_id = '11111111-1111-1111-1111-111111111111';

SELECT model, prompt_tokens, completion_tokens, total_tokens, cost_usd, status
FROM spend_logs
ORDER BY created_at DESC;

SELECT * FROM user_leases;
```

Файлы на диске:

```text
data/workspaces/11111111-1111-1111-1111-111111111111/
├── AGENTS.md
├── notes/profile.md
└── artifacts/report.txt
```

Важно: в `workspace_files` нет колонки с содержимым файла. Если открыть
`notes/profile.md` в Adminer, там будут только путь, размер и sha256. Сам текст
лежит в файловой системе.
