"""Лимиты задачи агента: шаги и время настраиваются, сообщение понятное."""

from __future__ import annotations

import pytest

from agent_core.agent import Agent
from api.integrated import agent_max_iterations, env_int, task_timeout_seconds


def test_defaults_allow_long_multi_step_tasks(monkeypatch):
    monkeypatch.delenv("NEMO_AGENT_MAX_ITERATIONS", raising=False)
    monkeypatch.delenv("NEMO_TASK_TIMEOUT_SECONDS", raising=False)
    assert agent_max_iterations() == 24  # раньше было 8 и сложные запросы обрывались
    assert task_timeout_seconds() == 600


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("40", 40), ("0", 1), ("-5", 1), ("5000", 100), ("abc", 24), ("", 24)],
)
def test_iterations_are_clamped_and_bad_values_fall_back(monkeypatch, raw, expected):
    monkeypatch.setenv("NEMO_AGENT_MAX_ITERATIONS", raw)
    assert agent_max_iterations() == expected


def test_env_int_bounds(monkeypatch):
    monkeypatch.setenv("X", "7")
    assert env_int("X", 1, 3, 5) == 5
    monkeypatch.delenv("X")
    assert env_int("X", 4, 1, 9) == 4


def test_agent_accepts_the_configured_limit():
    class Stub:  # типы зависимостей не важны для проверки конструктора
        pass

    agent = Agent(Stub(), Stub(), memory=Stub(), context_manager=Stub(), max_iterations=24)
    assert agent._max_iterations == 24
    with pytest.raises(ValueError):
        Agent(Stub(), Stub(), memory=Stub(), context_manager=Stub(), max_iterations=0)
