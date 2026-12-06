from __future__ import annotations

from datetime import timedelta

from memory.repository import ShortTermMemory


async def test_message_and_tool_roundtrip(short_term: ShortTermMemory, ids, base_time):
    user = await short_term.add_user_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=ids["task_id"],
        content="Прочитай файл a.txt",
        metadata={"source": "cli"},
    )
    call = await short_term.add_tool_call(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=ids["task_id"],
        tool_call_id="call_1",
        tool_name="read_file",
        arguments={"path": "a.txt"},
    )
    result = await short_term.add_tool_result(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=ids["task_id"],
        tool_call_id="call_1",
        tool_name="read_file",
        content="hello",
    )
    answer = await short_term.add_assistant_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=ids["task_id"],
        content="В файле написано hello",
    )

    history = await short_term.get_history(ids["conversation_id"])
    assert [m.id for m in history] == [user.id, call.id, result.id, answer.id]
    assert [m.role for m in history] == ["user", "assistant", "tool", "assistant"]
    assert history[1].tool_calls[0].name == "read_file"
    assert history[1].tool_calls[0].arguments == {"path": "a.txt"}
    assert history[2].tool_call_id == "call_1"
    assert history[2].name == "read_file"
    assert history[0].metadata["source"] == "cli"

    openai = [m.to_openai() for m in history]
    assert openai[1]["tool_calls"][0]["function"]["name"] == "read_file"
    assert openai[2]["tool_call_id"] == "call_1"


async def test_pagination_returns_chronological_page(short_term: ShortTermMemory, ids, base_time):
    for index in range(5):
        await short_term.add_message(
            user_id=ids["user_id"],
            conversation_id=ids["conversation_id"],
            role="user",
            content=f"m{index}",
            created_at=base_time + timedelta(seconds=index),
        )
    latest = await short_term.get_messages(ids["conversation_id"], limit=2)
    assert [m.content for m in latest] == ["m3", "m4"]
    older = await short_term.get_messages(
        ids["conversation_id"], limit=2, before_id=latest[0].id
    )
    assert [m.content for m in older] == ["m1", "m2"]


async def test_get_task_messages_filters(short_term: ShortTermMemory, ids):
    other_task = "00000000-0000-0000-0000-000000000099"
    await short_term.add_user_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=ids["task_id"],
        content="task one",
    )
    await short_term.add_user_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        task_id=other_task,
        content="task two",
    )
    first = await short_term.get_task_messages(ids["task_id"])
    second = await short_term.get_task_messages(other_task)
    assert [m.content for m in first] == ["task one"]
    assert [m.content for m in second] == ["task two"]


async def test_messages_after_snapshot_boundary(short_term: ShortTermMemory, ids, base_time):
    first = await short_term.add_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        role="user",
        content="old",
        created_at=base_time,
    )
    second = await short_term.add_message(
        user_id=ids["user_id"],
        conversation_id=ids["conversation_id"],
        role="assistant",
        content="new",
        created_at=base_time + timedelta(seconds=1),
    )
    after = await short_term.get_messages_after(
        ids["conversation_id"], after=first.created_at, after_id=first.id
    )
    assert [m.id for m in after] == [second.id]
