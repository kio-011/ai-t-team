from __future__ import annotations

import dataclasses

import pytest

from nemo_tools.context import ToolContext
from nemo_tools.errors import INVALID_REQUEST, NOT_FOUND, PATH_OUTSIDE_WORKSPACE
from nemo_tools.limits import Limits
from nemo_tools.skills import (
    MAX_DESCRIPTION_CHARS,
    MAX_SKILLS,
    get_skills_index,
    list_skills,
    load_skill,
    parse_description,
    valid_skill_name,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def make_ctx(workspace, **overrides) -> ToolContext:
    limits = dataclasses.replace(Limits(), **overrides)
    return ToolContext(user_id="u1", task_id="t1", workdir=str(workspace), limits=limits)


def skill(root, name, text):
    target = root / "skills" / name / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="")
    return target


# --------------------------------------------------------------- parse_description


def test_description_from_front_matter():
    text = "---\nname: x\ndescription: Делает отчёты\n---\n# Заголовок\nтекст"
    assert parse_description(text) == "Делает отчёты"


def test_description_quotes_are_removed():
    assert parse_description('---\ndescription: "В кавычках"\n---\n') == "В кавычках"
    assert parse_description("---\ndescription: 'В одинарных'\n---\n") == "В одинарных"


def test_description_folded_over_several_lines():
    text = "---\ndescription: >\n  первая часть\n  вторая часть\nname: y\n---\nтело"
    assert parse_description(text) == "первая часть вторая часть"


def test_description_falls_back_to_first_text_line():
    assert parse_description("\n# Мой навык\nподробности") == "Мой навык"
    assert parse_description("---\nname: z\n---\n\nПервая строка тела") == "Первая строка тела"


def test_description_unclosed_front_matter_uses_body():
    assert parse_description("---\ndescription: не закрыт\nтекст") == "description: не закрыт"


def test_description_empty_returns_none():
    assert parse_description("") is None
    assert parse_description("---\nname: z\n---\n\n   \n") is None


def test_description_is_truncated():
    result = parse_description("---\ndescription: " + "я" * 500 + "\n---\n")
    assert len(result) == MAX_DESCRIPTION_CHARS and result.endswith("…")


@pytest.mark.parametrize("name", ["report", "a-b_c.1", "A9"])
def test_valid_skill_names(name):
    assert valid_skill_name(name)


@pytest.mark.parametrize("name", ["", ".hidden", "../x", "a/b", "a b", "x" * 65, "a..b", None, 5])
def test_invalid_skill_names(name):
    assert not valid_skill_name(name)


# ------------------------------------------------------------------ get_skills_index


def test_index_without_skills_dir(workspace):
    result = get_skills_index({}, make_ctx(workspace))
    assert result.ok and result.content == "" and result.metadata["count"] == 0


def test_index_lists_names_and_descriptions_sorted(workspace):
    skill(workspace, "zeta", "---\ndescription: Последний\n---\nтело")
    skill(workspace, "alpha", "---\ndescription: Первый\n---\nтело")
    result = get_skills_index({}, make_ctx(workspace))
    assert result.content == "- alpha: Первый\n- zeta: Последний"
    assert result.metadata["count"] == 2


def test_index_skips_broken_entries_and_counts_them(workspace):
    skill(workspace, "good", "---\ndescription: ok\n---\n")
    skill(workspace, "empty", "")
    (workspace / "skills" / "no-file").mkdir()
    (workspace / "skills" / "bad name").mkdir()
    (workspace / "skills" / "note.txt").write_text("не каталог", encoding="utf-8", newline="")
    result = get_skills_index({}, make_ctx(workspace))
    assert result.content == "- good: ok"
    assert result.metadata["skipped"] == 3


@pytest.mark.usefixtures("symlink_support")
def test_index_ignores_symlinked_skill_pointing_outside(workspace, tmp_path):
    outside = tmp_path / "outside"
    (outside / "evil").mkdir(parents=True)
    (outside / "evil" / "SKILL.md").write_text("---\ndescription: чужой\n---\n", encoding="utf-8", newline="")
    (workspace / "skills").mkdir()
    (workspace / "skills" / "evil").symlink_to(outside / "evil")
    assert get_skills_index({}, make_ctx(workspace)).content == ""
    assert list_skills(str(workspace)) == ([], 0)


def test_index_limits_number_of_skills(workspace):
    for index in range(MAX_SKILLS + 5):
        skill(workspace, f"s{index:03d}", f"---\ndescription: d{index}\n---\n")
    result = get_skills_index({}, make_ctx(workspace))
    assert result.metadata["count"] == MAX_SKILLS


# ------------------------------------------------------------------------ load_skill


def test_load_skill_returns_full_text(workspace):
    text = "---\ndescription: d\n---\n# Навык\n1. Делай раз\n2. Делай два\n"
    skill(workspace, "demo", text)
    result = load_skill({"name": "demo"}, make_ctx(workspace))
    assert result.ok and result.content == text


def test_load_skill_big_file_is_read_in_portions(workspace):
    body = "строка навыка\n" * 5000
    skill(workspace, "big", "---\ndescription: d\n---\n" + body)
    first = load_skill({"name": "big"}, make_ctx(workspace))
    assert first.truncated and "next_offset" in first.metadata
    second = load_skill({"name": "big", "offset": first.metadata["next_offset"]}, make_ctx(workspace))
    assert second.ok and second.metadata["offset"] == first.metadata["next_offset"]


def test_load_skill_not_found_lists_available(workspace):
    skill(workspace, "one", "---\ndescription: d\n---\n")
    skill(workspace, "two", "---\ndescription: d\n---\n")
    result = load_skill({"name": "three"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, NOT_FOUND)
    assert "one, two" in result.content


def test_load_skill_not_found_without_skills(workspace):
    result = load_skill({"name": "any"}, make_ctx(workspace))
    assert result.error_code == NOT_FOUND and "Навыков нет" in result.content


@pytest.mark.parametrize("name", ["../secret", "a/b", "", ".hidden", "x y"])
def test_load_skill_rejects_bad_names(workspace, name):
    result = load_skill({"name": name}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, INVALID_REQUEST)


def test_load_skill_requires_string_name(workspace):
    assert load_skill({}, make_ctx(workspace)).error_code == INVALID_REQUEST
    assert load_skill({"name": 5}, make_ctx(workspace)).error_code == INVALID_REQUEST


@pytest.mark.usefixtures("symlink_support")
def test_load_skill_blocks_symlink_to_outside(workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("секрет", encoding="utf-8", newline="")
    (workspace / "skills").mkdir()
    (workspace / "skills" / "evil").symlink_to(outside)
    result = load_skill({"name": "evil"}, make_ctx(workspace))
    assert (result.ok, result.error_code) == (False, PATH_OUTSIDE_WORKSPACE)
