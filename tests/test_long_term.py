from __future__ import annotations

from memory.long_term import LongTermMemory


async def test_semantic_search_update_delete(session_factory, ids):
    from tests.conftest import FakeEmbedder

    memory = LongTermMemory(session_factory, embedder=FakeEmbedder())
    python = await memory.add(
        user_id=ids["user_id"],
        content="Пользователь пишет код на Python",
        kind="fact",
    )
    garden = await memory.add(
        user_id=ids["user_id"],
        content="У пользователя есть сад и растения",
    )
    music = await memory.add(
        user_id=ids["user_id"],
        content="Пользователь играет на гитаре",
        kind="preference",
    )

    hits = await memory.search(user_id=ids["user_id"], query="python", limit=2)
    assert hits[0].memory.id == python.id
    assert hits[0].score > 0.9
    assert all(hit.memory.user_id == ids["user_id"] for hit in hits)
    assert garden.id != hits[0].memory.id
    assert music.id != hits[0].memory.id

    updated = await memory.update(
        music.id,
        user_id=ids["user_id"],
        content="Пользователь любит музыку и играет на гитаре",
        kind="preference",
    )
    assert updated is not None
    assert "музыку" in updated.content

    hits = await memory.search(user_id=ids["user_id"], query="музыка", limit=1)
    assert hits[0].memory.id == music.id

    assert await memory.delete(music.id, user_id=ids["user_id"]) is True
    assert await memory.get(music.id, user_id=ids["user_id"]) is None
    assert await memory.delete(music.id, user_id=ids["user_id"]) is False

    assert await memory.get(python.id, user_id="00000000-0000-0000-0000-000000000001") is None
    assert (
        await memory.update(
            python.id,
            user_id="00000000-0000-0000-0000-000000000001",
            content="hacked",
        )
        is None
    )


async def test_keyword_fallback_without_embedder(session_factory, ids):
    memory = LongTermMemory(session_factory)
    await memory.add(user_id=ids["user_id"], content="Любимый язык - Python")
    hits = await memory.search(user_id=ids["user_id"], query="Python")
    assert len(hits) == 1
    assert "Python" in hits[0].memory.content


async def test_list_and_kind_filter(session_factory, ids):
    from tests.conftest import FakeEmbedder

    memory = LongTermMemory(session_factory, embedder=FakeEmbedder())
    await memory.add(user_id=ids["user_id"], content="Факт", kind="fact")
    await memory.add(user_id=ids["user_id"], content="Предпочтение", kind="preference")

    all_items = await memory.list(user_id=ids["user_id"])
    prefs = await memory.list(user_id=ids["user_id"], kind="preference")
    assert len(all_items) == 2
    assert [item.content for item in prefs] == ["Предпочтение"]
