from __future__ import annotations

from datetime import timedelta

from memory.context import ContextManager
from memory.repository import ShortTermMemory
from memory.snapshots import SnapshotStore


async def _seed_dialog(short_term: ShortTermMemory, ids, base_time):
    conversation = ids["conversation_id"]
    user = ids["user_id"]
    for turn in range(3):
        await short_term.add_message(
            user_id=user,
            conversation_id=conversation,
            role="user",
            content=("старый вопрос " + "x" * 700),
            created_at=base_time + timedelta(seconds=turn * 10),
        )
        await short_term.add_message(
            user_id=user,
            conversation_id=conversation,
            role="assistant",
            content=("старый ответ " + "y" * 700),
            created_at=base_time + timedelta(seconds=turn * 10 + 1),
        )
    latest_user = await short_term.add_message(
        user_id=user,
        conversation_id=conversation,
        role="user",
        content="прочитай файл и ответь",
        created_at=base_time + timedelta(seconds=100),
    )
    call = await short_term.add_tool_call(
        user_id=user,
        conversation_id=conversation,
        task_id=ids["task_id"],
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={"path": "a.txt"},
    )
    result = await short_term.add_tool_result(
        user_id=user,
        conversation_id=conversation,
        task_id=ids["task_id"],
        tool_call_id="call_1",
        tool_name="read_file",
        content="hello",
    )
    answer = await short_term.add_assistant_message(
        user_id=user,
        conversation_id=conversation,
        task_id=ids["task_id"],
        content="В файле hello",
    )
    return latest_user, call, result, answer


async def test_context_keeps_latest_turn_with_tool_pair(short_term, ids, base_time, token_counter):
    latest_user, call, result, answer = await _seed_dialog(short_term, ids, base_time)
    snapshots = SnapshotStore(short_term.session_factory)
    manager = ContextManager(
        short_term,
        snapshots,
        context_window=1280,
        max_output_tokens=256,
        safety_tokens=64,
        compaction_threshold=0.70,
        token_counter=token_counter,
    )
    bundle = await manager.build_context(
        ids["conversation_id"], system_prompt="Ты - Nemo"
    )
    assert bundle.messages[0] == {"role": "system", "content": "Ты - Nemo"}
    ids_in_bundle = set(bundle.included_message_ids)
    assert latest_user.id in ids_in_bundle
    assert call.id in ids_in_bundle
    assert result.id in ids_in_bundle
    assert answer.id in ids_in_bundle
    assert bundle.omitted_messages > 0
    assert bundle.needs_compaction is True

    for index, message in enumerate(bundle.messages):
        if message.get("role") == "tool":
            previous = bundle.messages[index - 1]
            assert previous.get("role") == "assistant"
            assert previous.get("tool_calls")


async def test_context_includes_summary_and_uses_budget(short_term, ids, base_time, token_counter):
    await _seed_dialog(short_term, ids, base_time)
    manager = ContextManager(
        short_term,
        context_window=4096,
        max_output_tokens=512,
        safety_tokens=64,
        token_counter=token_counter,
    )
    bundle = await manager.build_context(
        ids["conversation_id"], summary_override="Пользователь любит Python."
    )
    assert bundle.summary == "Пользователь любит Python."
    assert "Сводка" in bundle.messages[0]["content"]
    assert bundle.used_tokens <= bundle.budget_tokens


async def test_should_compact_threshold(short_term, ids, base_time, token_counter):
    await _seed_dialog(short_term, ids, base_time)
    manager = ContextManager(
        short_term,
        context_window=1024,
        max_output_tokens=256,
        safety_tokens=32,
        compaction_threshold=0.5,
        token_counter=token_counter,
    )
    assert await manager.should_compact(ids["conversation_id"]) is True
