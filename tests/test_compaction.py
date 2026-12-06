from __future__ import annotations

from datetime import timedelta

import pytest

from memory.cancellation import CompactionCancelled, EventCancellationToken
from memory.compaction import Compactor
from memory.context import ContextManager
from memory.snapshots import SnapshotStore


async def _seed(short_term, ids, base_time):
    conversation = ids["conversation_id"]
    for turn in range(3):
        await short_term.add_message(
            user_id=ids["user_id"],
            conversation_id=conversation,
            role="user",
            content=f"вопрос {turn} " + "x" * 500,
            created_at=base_time + timedelta(seconds=turn * 10),
        )
        await short_term.add_message(
            user_id=ids["user_id"],
            conversation_id=conversation,
            role="assistant",
            content=f"ответ {turn} " + "y" * 500,
            created_at=base_time + timedelta(seconds=turn * 10 + 1),
        )


def _compactor(short_term, session_factory, llm):
    snapshots = SnapshotStore(session_factory)
    compactor = Compactor(
        short_term,
        snapshots,
        llm,
        context_window=llm.model_config.context_window,
        keep_turns=1,
        max_output_tokens=100,
    )
    return compactor, snapshots


async def test_compaction_saves_snapshot_and_keeps_original(
    short_term, session_factory, ids, base_time
):
    from tests.conftest import FakeLLM

    await _seed(short_term, ids, base_time)
    llm = FakeLLM(summary="Факты: пользователь любит Python.")
    compactor, snapshots = _compactor(short_term, session_factory, llm)

    result = await compactor.compact(ids["conversation_id"])
    assert result is not None
    assert result.summarized_messages == 4
    assert result.snapshot.summary.startswith("Факты")
    assert result.snapshot.covers_until is not None

    latest = await snapshots.get_latest(ids["conversation_id"])
    assert latest is not None
    assert latest.id == result.snapshot.id

    assert await short_term.count_messages(ids["conversation_id"]) == 6

    managers = ContextManager(
        short_term,
        snapshots,
        context_window=4096,
        max_output_tokens=512,
    )
    bundle = await managers.build_context(ids["conversation_id"])
    assert bundle.summary == "Факты: пользователь любит Python."
    contents = "\n".join(str(m.get("content")) for m in bundle.messages)
    assert "вопрос 2" in contents
    assert "вопрос 0" not in contents
    assert "Сводка" in contents
    assert len(bundle.included_message_ids) == 2


async def test_compaction_cancelled_before_llm_does_not_save(
    short_term, session_factory, ids, base_time
):
    from tests.conftest import FakeLLM

    await _seed(short_term, ids, base_time)
    llm = FakeLLM()
    compactor, snapshots = _compactor(short_term, session_factory, llm)
    token = EventCancellationToken()
    token.cancel()

    with pytest.raises(CompactionCancelled):
        await compactor.compact(ids["conversation_id"], cancellation=token)
    assert await snapshots.get_latest(ids["conversation_id"]) is None
    assert llm.calls == []


async def test_compaction_cancelled_after_llm_does_not_save(
    short_term, session_factory, ids, base_time
):
    from tests.conftest import FakeLLM

    await _seed(short_term, ids, base_time)
    token = EventCancellationToken()
    llm = FakeLLM(on_complete=token.cancel)
    compactor, snapshots = _compactor(short_term, session_factory, llm)

    with pytest.raises(CompactionCancelled):
        await compactor.compact(ids["conversation_id"], cancellation=token)
    assert await snapshots.get_latest(ids["conversation_id"]) is None


async def test_maybe_compact_respects_threshold(short_term, session_factory, ids, base_time):
    from tests.conftest import FakeLLM

    llm = FakeLLM(context_window=1000, max_output_tokens=200)
    compactor, snapshots = _compactor(short_term, session_factory, llm)

    assert await compactor.maybe_compact(ids["conversation_id"]) is None

    await _seed(short_term, ids, base_time)
    result = await compactor.maybe_compact(ids["conversation_id"])
    assert result is not None
    assert await snapshots.get_latest(ids["conversation_id"]) is not None


async def test_empty_llm_summary_is_rejected(short_term, session_factory, ids, base_time):
    from memory.llm import LLMInvalidResponse
    from tests.conftest import FakeLLM

    await _seed(short_term, ids, base_time)
    llm = FakeLLM(summary="   ")
    compactor, snapshots = _compactor(short_term, session_factory, llm)

    with pytest.raises(LLMInvalidResponse):
        await compactor.compact(ids["conversation_id"])
    assert await snapshots.get_latest(ids["conversation_id"]) is None
