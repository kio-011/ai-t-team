"""Заполняет dev-базу демонстрационными данными П3.

Скрипт идемпотентен: удаляет старые данные фиксированного demo-пользователя,
затем создаёт сообщения, память, snapshot, spend_logs, workspace-файлы и
истёкший lease. Пользователь/диалог/задача - заглушки П4 для локального
просмотра.

Запуск:
    $env:NEMO_DATABASE_URL="postgresql+asyncpg://nemo:nemo@localhost:5432/nemo"
    python scripts/seed_demo.py
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text

from memory.config import get_settings
from memory.long_term import LongTermMemory
from memory.repository import ShortTermMemory
from memory.snapshots import SnapshotStore
from observability.usage import DbUsageRecorder, LLMUsage
from runtime.workspace import WorkspaceManager
from storage.database import Database
from storage.dev_bootstrap import bootstrap
from storage.models import (
    ContextSnapshotRow,
    MemoryRow,
    MessageRow,
    SpendLogRow,
    UserLeaseRow,
    WorkspaceFileRow,
)
from storage.shared_stubs import register_shared_stubs

register_shared_stubs()

DEMO_USER = uuid.UUID("11111111-1111-1111-1111-111111111111")
DEMO_CONVERSATION = uuid.UUID("22222222-2222-2222-2222-222222222222")
DEMO_TASK = uuid.UUID("33333333-3333-3333-3333-333333333333")


class DemoEmbedder:
    """Детерминированные векторы: ключевые слова попадают в разные измерения."""

    KEYWORDS = {
        "python": 0,
        "код": 0,
        "санкт": 1,
        "петербург": 1,
        "музык": 2,
        "гитар": 2,
        "работ": 3,
        "напомин": 4,
    }

    def __init__(self, dim: int) -> None:
        self.dim = dim

    async def embed(self, texts, *, model=None, context=None):
        vectors: list[list[float]] = []
        for item in texts:
            lower = item.lower()
            vector = [0.0] * self.dim
            for keyword, index in self.KEYWORDS.items():
                if keyword in lower and index < self.dim:
                    vector[index] += 1.0
            if not any(vector):
                vector[hashlib.sha256(lower.encode()).digest()[0] % self.dim] = 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


async def main() -> None:
    settings = get_settings()
    await bootstrap(settings.async_database_url)
    db = Database(settings.async_database_url)
    now = datetime.now(UTC)
    old = now - timedelta(hours=2)

    async with db.session_factory() as session:
        await session.execute(
            text("INSERT INTO users (id) VALUES (:id) ON CONFLICT (id) DO NOTHING"),
            {"id": DEMO_USER},
        )
        await session.execute(
            text(
                "INSERT INTO conversations (id) VALUES (:id) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {"id": DEMO_CONVERSATION},
        )
        await session.execute(
            text("INSERT INTO tasks (id) VALUES (:id) ON CONFLICT (id) DO NOTHING"),
            {"id": DEMO_TASK},
        )
        await session.commit()

    # Чистим только demo-данные.
    async with db.session_factory() as session:
        await session.execute(delete(MessageRow).where(MessageRow.user_id == DEMO_USER))
        await session.execute(
            delete(ContextSnapshotRow).where(
                ContextSnapshotRow.conversation_id == DEMO_CONVERSATION
            )
        )
        await session.execute(delete(MemoryRow).where(MemoryRow.user_id == DEMO_USER))
        await session.execute(delete(SpendLogRow).where(SpendLogRow.user_id == DEMO_USER))
        await session.execute(delete(UserLeaseRow).where(UserLeaseRow.user_id == DEMO_USER))
        await session.commit()

    workspace = WorkspaceManager(
        db.session_factory,
        settings.workspace_root,
        container_path=settings.workspace_container_path,
        max_file_bytes=settings.workspace_max_file_bytes,
        quota_bytes=settings.workspace_quota_bytes,
        max_read_bytes=settings.workspace_max_read_bytes,
    )
    await workspace.cleanup(str(DEMO_USER))

    short_term = ShortTermMemory(db.session_factory)
    snapshots = SnapshotStore(db.session_factory)
    long_term = LongTermMemory(
        db.session_factory,
        embedder=DemoEmbedder(settings.embedding_dim),
    )

    # Старая часть диалога - её потом скроет compaction.
    await short_term.add_message(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        role="user",
        content="Привет! Меня зовут Алёша, я живу в Санкт-Петербурге и пишу на Python.",
        created_at=old,
    )
    await short_term.add_message(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        role="assistant",
        content="Запомнил: Алёша, Санкт-Петербург, Python.",
        created_at=old + timedelta(seconds=5),
    )
    await snapshots.add(
        conversation_id=str(DEMO_CONVERSATION),
        summary=(
            "Факты: пользователя зовут Алёша, он живёт в Санкт-Петербурге, "
            "пишет на Python.\nПредпочтения: общение на русском.\n"
            "Незавершённые задачи: нет."
        ),
        from_message_id=None,
        to_message_id=None,
        covers_until=old + timedelta(seconds=5),
        token_count=45,
        metadata={"strategy": "demo", "seed": True},
    )

    # Свежая часть диалога - её увидит Context Manager.
    await short_term.add_message(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        role="user",
        content="Прочитай мой профиль и скажи, что ты обо мне помнишь.",
        created_at=now - timedelta(minutes=2),
    )
    await short_term.add_tool_call(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        tool_call_id="call_demo_1",
        tool_name="read_file",
        arguments={"path": "notes/profile.md"},
    )
    await short_term.add_tool_result(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        tool_call_id="call_demo_1",
        tool_name="read_file",
        content="# Профиль\nИмя: Алёша\nГород: Санкт-Петербург\nСтек: Python",
    )
    await short_term.add_message(
        user_id=str(DEMO_USER),
        conversation_id=str(DEMO_CONVERSATION),
        task_id=str(DEMO_TASK),
        role="assistant",
        content="Ты Алёша из Санкт-Петербурга, пишешь на Python. В профиле всё совпадает.",
        created_at=now - timedelta(minutes=1),
    )

    for content, kind in (
        ("Пользователь живёт в Санкт-Петербурге", "fact"),
        ("Пользователь пишет код на Python", "fact"),
        ("Пользователь предпочитает общение на русском языке", "preference"),
        ("Пользователь играет на гитаре", "preference"),
        ("Пользователь просил напомнить про встречу в среду", "fact"),
    ):
        await long_term.add(
            user_id=str(DEMO_USER),
            content=content,
            kind=kind,
            metadata={"source": "demo"},
        )

    await workspace.write_text(
        user_id=str(DEMO_USER),
        path="notes/profile.md",
        content="# Профиль\nИмя: Алёша\nГород: Санкт-Петербург\nСтек: Python\n",
        content_type="text/markdown",
    )
    await workspace.write_text(
        user_id=str(DEMO_USER),
        path="AGENTS.md",
        content="# Правила проекта\nОтвечай кратко, обращайся по имени.\n",
        content_type="text/markdown",
    )
    await workspace.write_text(
        user_id=str(DEMO_USER),
        path="artifacts/report.txt",
        content="Демонстрационный файл, созданный агентом.\n",
    )

    recorder = DbUsageRecorder(db.session_factory)
    await recorder.record(
        LLMUsage(
            model="qwen2.5:7b-instruct",
            prompt_tokens=1200,
            completion_tokens=300,
            total_tokens=1500,
            cost_usd=0.0,
            latency_ms=850,
            user_id=str(DEMO_USER),
            conversation_id=str(DEMO_CONVERSATION),
            task_id=str(DEMO_TASK),
            trace_id="a" * 32,
            metadata={"demo": True},
        )
    )
    await recorder.record(
        LLMUsage(
            model="nomic-embed-text",
            prompt_tokens=120,
            completion_tokens=0,
            total_tokens=120,
            cost_usd=0.0,
            latency_ms=40,
            user_id=str(DEMO_USER),
            conversation_id=str(DEMO_CONVERSATION),
            task_id=str(DEMO_TASK),
            trace_id="b" * 32,
            metadata={"demo": True},
        )
    )

    # Истёкший lease: видно, как выглядит строка; он не блокирует пользователя.
    async with db.session_factory() as session:
        session.add(
            UserLeaseRow(
                user_id=DEMO_USER,
                task_id=DEMO_TASK,
                acquired_at=old,
                lease_until=old + timedelta(minutes=1),
                meta={"demo": True},
            )
        )
        await session.commit()

    print("Demo data seeded.")
    print(f"user_id         = {DEMO_USER}")
    print(f"conversation_id = {DEMO_CONVERSATION}")
    print(f"task_id         = {DEMO_TASK}")
    print(f"workspace       = {workspace.user_root(str(DEMO_USER))}")
    print()
    for label, model in (
        ("messages", MessageRow),
        ("memories", MemoryRow),
        ("context_snapshots", ContextSnapshotRow),
        ("spend_logs", SpendLogRow),
        ("workspace_files", WorkspaceFileRow),
        ("user_leases", UserLeaseRow),
    ):
        async with db.session_factory() as session:
            count = (await session.execute(select(func.count()).select_from(model))).scalar_one()
        print(f"{label:20} {count}")
    await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
