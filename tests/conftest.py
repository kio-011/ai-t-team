from __future__ import annotations

import errno
import os

os.environ.setdefault("NEMO_EMBEDDING_DIM", "8")
os.environ.setdefault("NEMO_DATABASE_URL", "sqlite+aiosqlite://")

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import Column, Table, Uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import storage.models
from memory.llm import ModelConfig
from memory.schemas import CallContext
from memory.tokens import ConservativeTokenCounter
from observability.usage import LLMUsage
from storage.base import Base

_ = storage.models


@pytest.fixture(autouse=True)
def isolate_local_credentials(monkeypatch):
    # Unit tests must not load a developer's real .env or activate live GitHub MCP.
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("GITHUB_MCP_TOKEN", raising=False)


@pytest.fixture
def symlink_support(tmp_path):
    """Only skip link tests when the OS denies creating test symlinks."""
    target = tmp_path / "symlink-capability-target"
    link = tmp_path / "symlink-capability-link"
    target.touch()
    try:
        link.symlink_to(target)
    except OSError as exc:
        if os.name == "nt" and (exc.winerror == 1314 or exc.errno in (errno.EPERM, errno.EACCES)):
            pytest.skip("Windows requires Developer Mode or symlink privileges")
        raise
    finally:
        link.unlink(missing_ok=True)
        target.unlink(missing_ok=True)

Table("users", Base.metadata, Column("id", Uuid, primary_key=True))
Table("conversations", Base.metadata, Column("id", Uuid, primary_key=True))
Table("tasks", Base.metadata, Column("id", Uuid, primary_key=True))


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(engine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


@pytest.fixture
def ids() -> dict[str, str]:
    return {
        "user_id": str(uuid.uuid4()),
        "conversation_id": str(uuid.uuid4()),
        "task_id": str(uuid.uuid4()),
    }


@pytest.fixture
def token_counter() -> ConservativeTokenCounter:
    return ConservativeTokenCounter()


@pytest.fixture
def base_time() -> datetime:
    return datetime(2026, 1, 1, 10, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def short_term(session_factory, token_counter):
    from memory.repository import ShortTermMemory

    return ShortTermMemory(session_factory, token_counter)


class FakeEmbedder:
    DIM = 8
    KEYWORDS = {
        "python": 0,
        "код": 0,
        "программ": 0,
        "сад": 1,
        "растен": 1,
        "музык": 2,
        "гитар": 2,
        "работ": 3,
    }

    def __init__(self) -> None:
        self.calls = 0

    async def embed(
        self,
        texts: list[str],
        *,
        model: str | None = None,
        context: CallContext | None = None,
    ) -> list[list[float]]:
        self.calls += 1
        vectors: list[list[float]] = []
        for text in texts:
            lower = text.lower()
            vector = [0.0] * self.DIM
            for keyword, index in self.KEYWORDS.items():
                if keyword in lower:
                    vector[index] += 1.0
            if not any(vector):
                vector[7] = 1.0
            vectors.append(vector)
        return vectors


class FakeLLM:
    def __init__(
        self,
        summary: str = "Факты: пользователь любит Python.\nНезавершённые задачи: нет.",
        *,
        context_window: int = 1000,
        max_output_tokens: int = 200,
        on_complete=None,
    ) -> None:
        self.summary = summary
        self.calls: list[dict] = []
        self.on_complete = on_complete
        self.model_config = ModelConfig(
            chat_model="fake-chat",
            embedding_model="fake-embed",
            embedding_dim=FakeEmbedder.DIM,
            context_window=context_window,
            max_output_tokens=max_output_tokens,
        )
        self.embedder = FakeEmbedder()

    async def embed(self, texts, *, model=None, context=None):
        return await self.embedder.embed(texts, model=model, context=context)

    async def complete(
        self,
        messages,
        *,
        model=None,
        max_tokens=None,
        temperature=0.0,
        context=None,
    ):
        from memory.llm import LLMResponse

        self.calls.append(
            {
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "context": context,
            }
        )
        if self.on_complete is not None:
            self.on_complete()
        usage = LLMUsage(model="fake-chat", prompt_tokens=10, completion_tokens=5, total_tokens=15)
        return LLMResponse(content=self.summary, model="fake-chat", usage=usage)

    def count_tokens(self, messages):
        return ConservativeTokenCounter().count_messages(messages)
