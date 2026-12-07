from __future__ import annotations

import json

import pytest

from nemo_tools.limits import DEFAULT_TRUNCATION_HINT, Limits, json_size, truncate_for_json


def test_limits_defaults_match_participant_3_settings():
    limits = Limits()
    assert limits.max_file_bytes == 10 * 1024 * 1024
    assert limits.quota_bytes == 100 * 1024 * 1024
    assert limits.max_read_bytes == 2 * 1024 * 1024
    # Результат должен с запасом влезать в лимит ядра 32 КБ.
    assert limits.max_result_bytes < 32 * 1024


def test_limits_from_env_overrides():
    limits = Limits.from_env(
        {
            "NEMO_WORKSPACE_MAX_FILE_BYTES": "1000",
            "NEMO_WORKSPACE_QUOTA_BYTES": "5000",
            "NEMO_TOOL_LIST_MAX_ENTRIES": "7",
        }
    )
    assert limits.max_file_bytes == 1000
    assert limits.quota_bytes == 5000
    assert limits.list_max_entries == 7
    assert limits.max_read_bytes == Limits().max_read_bytes


@pytest.mark.parametrize("bad", ["abc", "", "0", "-5", "1.5"])
def test_limits_from_env_ignores_bad_values(bad):
    limits = Limits.from_env({"NEMO_WORKSPACE_QUOTA_BYTES": bad})
    assert limits.quota_bytes == Limits().quota_bytes


def test_short_text_is_untouched():
    text, truncated = truncate_for_json("привет", 1000)
    assert (text, truncated) == ("привет", False)


def test_long_text_fits_budget_and_has_hint():
    source = "строка с кириллицей\n" * 5000
    text, truncated = truncate_for_json(source, 2000)
    assert truncated is True
    assert json_size(text) <= 2000
    assert text.endswith(DEFAULT_TRUNCATION_HINT)
    assert source.startswith(text[: -len(DEFAULT_TRUNCATION_HINT)])


def test_multibyte_characters_are_not_split():
    source = "ё" * 5000
    text, truncated = truncate_for_json(source, 500)
    assert truncated is True
    assert "�" not in text
    text.encode("utf-8")  # не должно падать
    assert json_size(text) <= 500


def test_escaping_is_counted_worst_case():
    # Каждая кавычка и перевод строки удваиваются при экранировании в JSON.
    source = '"\n' * 20000
    text, truncated = truncate_for_json(source, 1000)
    assert truncated is True
    assert json_size(text) <= 1000
    assert len(json.dumps({"content": text}, ensure_ascii=False).encode()) < 1100


def test_exact_fit_is_not_truncated():
    source = "a" * 100
    budget = json_size(source)
    assert truncate_for_json(source, budget) == (source, False)
    text, truncated = truncate_for_json(source + "b", budget)
    assert truncated is True
    assert json_size(text) <= budget


def test_custom_hint_is_used():
    text, truncated = truncate_for_json("x" * 1000, 200, hint="...[ещё]")
    assert truncated is True
    assert text.endswith("...[ещё]")


def test_hint_larger_than_budget_is_dropped():
    text, truncated = truncate_for_json("x" * 1000, 64, hint="h" * 500)
    assert truncated is True
    assert json_size(text) <= 64
    assert "h" not in text


def test_budget_below_minimum_is_rejected():
    with pytest.raises(ValueError):
        truncate_for_json("abc", 10)
