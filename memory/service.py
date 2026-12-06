"""Фасад модуля памяти для Agent Core и Worker (участник 3)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from memory.compaction import Compactor
from memory.config import Settings, get_settings
from memory.context import ContextManager
from memory.llm import LLMClient, ModelConfig, build_client_from_settings
from memory.long_term import LongTermMemory
from memory.repository import ShortTermMemory
from memory.snapshots import SnapshotStore
from memory.tokens import DEFAULT_TOKEN_COUNTER, TokenCounter
from observability.logging import configure_logging
from observability.tracing import setup_tracing
from observability.usage import DbUsageRecorder, UsageRecorder
from storage.database import Database

logger = logging.getLogger(__name__)


@dataclass
class MemoryService:
    """Одна точка сборки: short-term, long-term, context, compaction, учёт."""

    db: Database
    settings: Settings
    short_term: ShortTermMemory
    long_term: LongTermMemory
    snapshots: SnapshotStore
    context: ContextManager
    compactor: Compactor
    llm: LLMClient
    usage_recorder: UsageRecorder

    @classmethod
    def create(
        cls,
        settings: Settings | None = None,
        *,
        llm: LLMClient | None = None,
        embedder: Any | None = None,
        recorder: UsageRecorder | None = None,
        database: Database | None = None,
        token_counter: TokenCounter | None = None,
    ) -> MemoryService:
        settings = settings or get_settings()
        configure_logging(settings.service_name, settings.log_level)
        if settings.otel_enabled:
            setup_tracing(
                settings.service_name,
                settings.otel_endpoint,
                settings.otel_sample_ratio,
            )
        tokens = token_counter or DEFAULT_TOKEN_COUNTER
        db = database or Database(settings.async_database_url)
        recorder = recorder or DbUsageRecorder(db.session_factory)

        client = llm or build_client_from_settings(settings, recorder)
        if client.model_config.embedding_dim != settings.embedding_dim:
            raise ValueError(
                "Размерность embedding в LLM-клиенте и в схеме БД не совпадает: "
                f"client={client.model_config.embedding_dim}, "
                f"settings={settings.embedding_dim}. "
                "Смена размерности требует миграции pgvector и переиндексации."
            )
        model_config = ModelConfig(
            chat_model=client.model_config.chat_model,
            embedding_model=client.model_config.embedding_model,
            embedding_dim=client.model_config.embedding_dim,
            context_window=settings.context_window,
            max_output_tokens=settings.max_output_tokens,
        )

        short_term = ShortTermMemory(db.session_factory, tokens)
        snapshots = SnapshotStore(db.session_factory)
        long_term = LongTermMemory(
            db.session_factory,
            embedder=embedder if embedder is not None else client,
        )
        context = ContextManager(
            short_term,
            snapshots,
            model_config=model_config,
            token_counter=tokens,
            safety_tokens=settings.context_safety_tokens,
            compaction_threshold=settings.compaction_threshold,
        )
        compactor = Compactor(
            short_term,
            snapshots,
            client,
            token_counter=tokens,
            context_window=settings.context_window,
            compaction_threshold=settings.compaction_threshold,
            keep_turns=settings.compaction_keep_turns,
            max_output_tokens=settings.compaction_max_output_tokens,
        )
        return cls(
            db=db,
            settings=settings,
            short_term=short_term,
            long_term=long_term,
            snapshots=snapshots,
            context=context,
            compactor=compactor,
            llm=client,
            usage_recorder=recorder,
        )

    async def healthcheck(self) -> bool:
        try:
            async with self.db.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            logger.exception("memory database healthcheck failed")
            return False

    async def close(self) -> None:
        aclose = getattr(self.llm, "aclose", None)
        if aclose is not None:
            await aclose()
        await self.db.dispose()
