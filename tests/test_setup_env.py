"""scripts/setup_env.py: заполнение .env, отчёт и живые проверки (на подменённых ответах)."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("setup_env", ROOT / "scripts" / "setup_env.py")
setup_env = importlib.util.module_from_spec(spec)
sys.modules["setup_env"] = setup_env
spec.loader.exec_module(setup_env)

TEMPLATE = (ROOT / ".env.example").read_text(encoding="utf-8")
SECRET_KEY = "AIza-test-only-not-real"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_env, "default_workspaces", lambda: tmp_path / "ws")
    return tmp_path / ".env", ROOT / ".env.example"


def prepare(paths, gid="991"):
    return setup_env.prepare(*paths, detect_gid=lambda: gid)


def values(env: Path) -> dict[str, str]:
    return setup_env.parse_env(env.read_text(encoding="utf-8"))


def test_parse_and_set_value_roundtrip():
    text = "# comment\nA=1\nB=\"two\"\n# C=3\n"
    assert setup_env.parse_env(text) == {"A": "1", "B": "two"}
    assert setup_env.set_value(text, "A", "9").splitlines()[1] == "A=9"
    assert setup_env.set_value(text, "NEW", "x").rstrip().splitlines()[-1] == "NEW=x"


def test_new_env_is_created_with_generated_secrets_and_paths(paths):
    env, _ = paths
    changes = prepare(paths)
    data = values(env)
    assert any(change.key == ".env" for change in changes)
    Fernet(data["NEMO_ENCRYPTION_KEY"].encode())  # валидный ключ Fernet
    assert len(data["NEMO_INTERNAL_KEY"]) >= 32 and data["SEARXNG_SECRET"]
    assert data["DOCKER_GID"] == "991"
    assert Path(data["NEMO_WORKSPACES_PATH"]).is_dir()
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_existing_values_are_never_overwritten_and_missing_keys_are_added(paths):
    env, _ = paths
    env.write_text(f"CLOUD_LLM_API_KEY={SECRET_KEY}\nNEMO_INTERNAL_KEY=keep-me\nDOCKER_GID=5\n")
    changes = prepare(paths, gid="999")
    data = values(env)
    assert data["CLOUD_LLM_API_KEY"] == SECRET_KEY
    assert data["NEMO_INTERNAL_KEY"] == "keep-me"
    assert data["DOCKER_GID"] == "5"
    assert "TAVILY_API_KEY" in data and "GITHUB_MCP_TOKEN" in data  # добавлены пустыми
    assert not any(change.key in ("NEMO_INTERNAL_KEY", "DOCKER_GID") for change in changes)


def test_second_run_changes_nothing(paths):
    env, _ = paths
    prepare(paths)
    first = env.read_text(encoding="utf-8")
    assert prepare(paths) == []
    assert env.read_text(encoding="utf-8") == first


def test_unknown_docker_gid_is_left_empty(paths):
    env, _ = paths
    setup_env.prepare(*paths, detect_gid=lambda: None)
    assert values(env)["DOCKER_GID"] == ""


def by_name(items):
    return {item.name: item for item in items}


def test_report_flags_missing_required_and_optional(paths):
    env, _ = paths
    prepare(paths)
    report = by_name(setup_env.evaluate(values(env)))
    assert report["Модель"].status == "missing" and report["Модель"].required
    assert report["GitHub и MCP"].status == "ok"  # личные токены подключают пользователи
    assert report["Папка файлов пользователей"].status == "ok"
    assert report["Внутренние секреты"].status == "ok"


def test_report_ok_with_keys_and_validates_formats(paths):
    env, _ = paths
    prepare(paths)
    data = values(env) | {
        "CLOUD_LLM_API_KEY": SECRET_KEY,
        "GITHUB_MCP_TOKEN": "github_pat_FAKE",
        "TAVILY_API_KEY": "tvly-FAKE",
        "EXTERNAL_CALENDAR_URL": "https://example.org/cal.ics",
        "GOOGLE_CLIENT_ID": "id",
        "GOOGLE_CLIENT_SECRET": "secret",
    }
    report = by_name(setup_env.evaluate(data | {"GITHUB_MCP_TOKEN": ""}))
    assert {item.status for item in report.values()} == {"ok"}
    shared = by_name(setup_env.evaluate(data))["GitHub и MCP"]
    assert shared.status == "warn" and "ОБЩИЙ" in shared.detail
    wrong = by_name(
        setup_env.evaluate(
            data | {"CLOUD_LLM_API_KEY": "nope", "GITHUB_MCP_TOKEN": "x", "GOOGLE_CLIENT_SECRET": ""}
        )
    )
    assert wrong["Модель"].status == "warn"
    assert wrong["GitHub и MCP"].status == "warn"
    assert wrong["Личный календарь (OAuth)"].status == "warn"


def test_report_never_prints_secrets(paths, capsys):
    env, _ = paths
    prepare(paths)
    data = values(env) | {"CLOUD_LLM_API_KEY": SECRET_KEY, "GITHUB_MCP_TOKEN": "ghp_" + "S" * 36}
    setup_env.print_report(setup_env.evaluate(data))
    out = capsys.readouterr().out
    for secret in (SECRET_KEY, "ghp_" + "S" * 36, data["NEMO_ENCRYPTION_KEY"], data["NEMO_INTERNAL_KEY"]):
        assert secret not in out


def test_ollama_config_needs_no_key():
    items = by_name(setup_env.evaluate({"LITELLM_CONFIG": "config/litellm.yaml"}))
    assert items["Модель"].status == "ok"


def test_online_checks_with_fake_responses(monkeypatch):
    calls = []

    def fake_fetch(url, *, headers=None, body=None, timeout=20.0):
        calls.append(url)
        if "generativelanguage" in url:
            return 200, {}, json.dumps({"models": [{"name": "models/gemini-3.5-flash"}]}).encode()
        if "api.github.com" in url:
            return 200, {}, json.dumps({"login": "octocat"}).encode()
        if "tavily" in url:
            return 200, {}, b"{}"
        return 200, {}, b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VEVENT\nBEGIN:VEVENT\nEND:VEVENT\nEND:VCALENDAR"

    monkeypatch.setattr(setup_env, "fetch", fake_fetch)
    data = {
        "LITELLM_CONFIG": "config/litellm.gemini.yaml",
        "CLOUD_LLM_API_KEY": SECRET_KEY,
        "CLOUD_LLM_MODEL": "gemini/gemini-3.5-flash",
        "GITHUB_MCP_TOKEN": "ghp_" + "A" * 36,
        "TAVILY_API_KEY": "tvly-FAKE",
        "EXTERNAL_CALENDAR_URL": "https://example.org/cal.ics",
    }
    report = by_name(setup_env.online_checks(data))
    assert {item.status for item in report.values()} == {"ok"}
    assert "octocat" in report["GitHub: токен"].detail
    assert "событий: 2" in report["Внешний календарь: ссылка"].detail
    assert all(SECRET_KEY not in item.detail for item in report.values())


def test_online_checks_report_rejected_keys_and_missing_model(monkeypatch):
    def fake_fetch(url, *, headers=None, body=None, timeout=20.0):
        if "generativelanguage" in url:
            return 200, {}, json.dumps({"models": [{"name": "models/other"}]}).encode()
        return 401, {}, b"denied"

    monkeypatch.setattr(setup_env, "fetch", fake_fetch)
    report = by_name(
        setup_env.online_checks(
            {
                "LITELLM_CONFIG": "gemini",
                "CLOUD_LLM_API_KEY": SECRET_KEY,
                "CLOUD_LLM_MODEL": "gemini/gemini-3.5-flash",
                "GITHUB_MCP_TOKEN": "ghp_x",
                "EXTERNAL_CALENDAR_URL": "https://example.org/not-a-calendar",
            }
        )
    )
    assert report["Gemini: ключ и модель"].status == "warn"
    assert report["GitHub: токен"].status == "missing"
    assert report["Внешний календарь: ссылка"].status == "missing"


def test_main_check_does_not_modify_file(paths, capsys):
    env, _ = paths
    env.write_text("CLOUD_LLM_API_KEY=\n")
    before = env.read_text()
    code = setup_env.main(["--check", "--env", str(env)])
    assert code == 1  # обязательное не готово
    assert env.read_text() == before
    assert "Модель" in capsys.readouterr().out


def test_main_without_env_file_in_check_mode_explains(tmp_path, capsys):
    assert setup_env.main(["--check", "--env", str(tmp_path / "missing.env")]) == 1
    assert "setup_env.py" in capsys.readouterr().out


def test_template_keys_are_documented_in_template():
    keys = set(setup_env.parse_env(TEMPLATE))
    assert {"CLOUD_LLM_API_KEY", "TAVILY_API_KEY", "GITHUB_MCP_TOKEN", "EXTERNAL_CALENDAR_URL",
            "GOOGLE_CLIENT_ID", "NEMO_ENCRYPTION_KEY", "NEMO_WORKSPACES_PATH", "DOCKER_GID"} <= keys
