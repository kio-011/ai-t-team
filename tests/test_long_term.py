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


async def test_natural_question_finds_the_fact_by_word_stems(session_factory, ids):
    """Раньше искали подстроку всего вопроса целиком, и вопрос не находил ни одного факта."""
    memory = LongTermMemory(session_factory)
    await memory.add(
        user_id=ids["user_id"],
        content="Пользователя зовут Тимур. Он учится в Т-Академии. Его любимый вид спорта — шахматы.",
    )
    await memory.add(user_id=ids["user_id"], content="У пользователя есть кошка по имени Муся")
    hits = await memory.search(
        user_id=ids["user_id"], query="Что ты обо мне знаешь? Какой мой любимый вид спорта?"
    )
    assert [hit.memory.content.split(".")[0] for hit in hits] == ["Пользователя зовут Тимур"]


async def test_russian_word_forms_share_a_stem(session_factory, ids):
    memory = LongTermMemory(session_factory)
    await memory.add(user_id=ids["user_id"], content="Любит играть в шахматы")
    for query in ("шахматах", "про шахмат", "Шахматный клуб"):
        assert len(await memory.search(user_id=ids["user_id"], query=query)) == 1, query


async def test_more_matching_words_rank_higher(session_factory, ids):
    memory = LongTermMemory(session_factory)
    one = await memory.add(user_id=ids["user_id"], content="Любит шахматы")
    both = await memory.add(user_id=ids["user_id"], content="Любит шахматы и турниры по шахматам")
    await memory.add(user_id=ids["user_id"], content="Любит борщ")
    hits = await memory.search(user_id=ids["user_id"], query="шахматы турниры")
    assert [hit.memory.id for hit in hits] == [both.id, one.id]
    assert hits[0].score > hits[1].score


async def test_question_words_only_find_nothing_and_other_users_are_isolated(session_factory, ids):
    memory = LongTermMemory(session_factory)
    await memory.add(user_id=ids["user_id"], content="Любит шахматы")
    assert await memory.search(user_id=ids["user_id"], query="что это такое?") == []
    other = "00000000-0000-0000-0000-000000000002"
    assert await memory.search(user_id=other, query="шахматы") == []


async def test_rows_without_vectors_are_still_found_when_embeddings_are_on(session_factory, ids):
    from tests.conftest import FakeEmbedder

    plain = LongTermMemory(session_factory)  # записано, пока эмбеддинги были выключены
    old = await plain.add(user_id=ids["user_id"], content="Любит гитару и музыку")
    memory = LongTermMemory(session_factory, embedder=FakeEmbedder())
    new = await memory.add(user_id=ids["user_id"], content="Пишет код на Python")

    hits = await memory.search(user_id=ids["user_id"], query="музыка гитара")
    assert old.id in [hit.memory.id for hit in hits]
    assert new.id in [hit.memory.id for hit in await memory.search(user_id=ids["user_id"], query="python")]


async def test_backfill_computes_missing_vectors_in_batches(session_factory, ids):
    from sqlalchemy import select

    from storage.models import MemoryRow
    from tests.conftest import FakeEmbedder

    plain = LongTermMemory(session_factory)
    for text in ("код 1", "код 2", "сад 3", "музыка 4", "работа 5"):
        await plain.add(user_id=ids["user_id"], content=text)
    embedder = FakeEmbedder()
    memory = LongTermMemory(session_factory, embedder=embedder)

    assert await memory.backfill_embeddings(batch_size=2) == 5
    assert embedder.calls == 3  # 2 + 2 + 1
    assert await memory.backfill_embeddings() == 0  # повторный запуск ничего не делает
    async with session_factory() as session:
        rows = (await session.execute(select(MemoryRow))).scalars().all()
    assert all(row.embedding is not None for row in rows)
    assert await plain.backfill_embeddings() == 0  # без модели эмбеддингов ничего не делает
