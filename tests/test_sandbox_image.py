"""Образ песочницы: описание (Dockerfile.sandbox, Compose) и, при NEMO_TEST_DOCKER=1, реальный контейнер."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from memory.config import Settings as MemorySettings

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile.sandbox").read_text(encoding="utf-8")


def instructions() -> list[tuple[str, str]]:
    """Инструкции Dockerfile без комментариев; строки с `\\` склеены."""
    joined = re.sub(r"\\\n", " ", DOCKERFILE)
    result = []
    for line in joined.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keyword, _, rest = line.partition(" ")
            result.append((keyword.upper(), rest.strip()))
    return result


# ------------------------------------------------------------------------- описание


def test_image_is_python_312_slim():
    assert instructions()[0][0] == "ARG" or instructions()[0][1].startswith("python:3.12")
    assert any(kw == "FROM" and rest.startswith("python:3.12") for kw, rest in instructions())


def test_container_runs_as_a_non_root_user_and_workdir_is_workspace():
    steps = instructions()
    users = [rest for kw, rest in steps if kw == "USER"]
    assert users == ["sandbox"]
    assert ("WORKDIR", "/workspace") in steps
    assert steps.index(("USER", "sandbox")) < steps.index(("WORKDIR", "/workspace"))


def test_only_the_tools_package_is_copied_into_the_image():
    copies = [rest for kw, rest in instructions() if kw in {"COPY", "ADD"}]
    assert copies == ["nemo_tools /opt/nemo/nemo_tools"]


def test_image_installs_powershell_from_microsoft_without_application_secrets():
    text = DOCKERFILE.lower()
    assert "https://packages.microsoft.com/config/debian/" in text
    assert "install -y --no-install-recommends powershell" in text
    for forbidden in ("pip install", "copy .env", "secret", "token", "password"):
        assert forbidden not in text, forbidden


def test_image_idles_with_sleep_and_has_a_healthcheck():
    steps = instructions()
    assert steps[-1] == ("CMD", '["sleep", "infinity"]')
    assert any(kw == "HEALTHCHECK" for kw, _ in steps)


def test_package_is_importable_through_pythonpath_not_the_workspace():
    env = {rest for kw, rest in instructions() if kw == "ENV"}
    assert any("PYTHONPATH=/opt/nemo" in value for value in env)


# --------------------------------------------------------------------------- compose


def test_compose_builds_the_image_the_runtime_looks_for():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["sandbox-image"]
    assert service["profiles"] == ["build"]
    assert service["build"]["dockerfile"] == "Dockerfile.sandbox"
    assert service["image"] == MemorySettings(_env_file=None).sandbox_image


def test_compose_and_defaults_use_the_safe_runner_command():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    command = compose["services"]["worker"]["environment"]["NEMO_SANDBOX_RUNNER_COMMAND"]
    assert command == MemorySettings(_env_file=None).sandbox_runner_command
    assert command.split()[:2] == ["python", "-P"]
    assert compose["services"]["worker"]["environment"]["NEMO_SANDBOX_IMAGE"] == "nemo-sandbox:latest"


def test_quota_script_defaults_to_per_user_megabytes():
    script = (ROOT / "scripts/setup_workspace_quota.sh").read_text(encoding="utf-8")
    assert '"${2:-100m}"' in script and "100G" not in script


# ---------------------------------------------------- флаг -P защищает от подмены пакета


def _run_runner(flag: list[str], cwd: Path) -> dict:
    request = {
        "tool": "list_dir",
        "arguments": {},
        "workdir": str(cwd),
        "user_id": "u",
        "task_id": "t",
    }
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NEMO_TOOL_REQUEST": base64.b64encode(json.dumps(request).encode()).decode(),
    }
    process = subprocess.run(
        [sys.executable, *flag, "-m", "nemo_tools.runner"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return json.loads(process.stdout.splitlines()[-1])


@pytest.mark.skipif(sys.flags.isolated, reason="Embedded isolated Python already ignores the working directory")
def test_runner_ignores_a_nemo_tools_package_planted_in_the_workspace(tmp_path):
    shadow = tmp_path / "nemo_tools"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("")
    (shadow / "runner.py").write_text(
        'import json\nprint(json.dumps({"ok": True, "content": "ПОДМЕНА"}))\n', encoding="utf-8"
    )
    assert _run_runner([], tmp_path)["content"] == "ПОДМЕНА"  # без -P пакет подменяется
    safe = _run_runner(["-P"], tmp_path)
    assert safe["content"] != "ПОДМЕНА" and "nemo_tools" in safe["content"]


# ------------------------------------------------------------------- реальный Docker

docker = pytest.mark.skipif(
    os.getenv("NEMO_TEST_DOCKER") != "1", reason="NEMO_TEST_DOCKER is not set"
)
IMAGE = os.getenv("NEMO_TEST_P2_IMAGE", "nemo-sandbox:latest")


@pytest.fixture
async def real_sandbox(tmp_path, session_factory, ids):
    import docker as docker_sdk
    from docker.errors import DockerException, ImageNotFound

    from runtime.sandbox import DockerSandbox
    from runtime.workspace import WorkspaceManager

    try:
        client = docker_sdk.from_env()
        client.images.get(IMAGE)
    except (DockerException, ImageNotFound):
        pytest.skip(f"image {IMAGE} is not available: docker build -f Dockerfile.sandbox -t {IMAGE} .")
    workspace = WorkspaceManager(session_factory, tmp_path / "workspaces")
    # Как в развёртывании: пользователь песочницы совпадает с владельцем папок на хосте.
    sandbox = DockerSandbox(
        workspace,
        image=IMAGE,
        runner_command=MemorySettings(_env_file=None).sandbox_runner_command,
        default_timeout_seconds=20,
        user=f"{os.getuid()}:{os.getgid()}",
    )
    yield sandbox, workspace
    await sandbox.cancel(ids["user_id"])
    await sandbox.close()
    client.close()


@docker
async def test_container_is_unprivileged_with_read_only_root(real_sandbox, ids):
    sandbox, _ = real_sandbox
    result = await sandbox.execute(
        user_id=ids["user_id"],
        task_id=ids["task_id"],
        command="id -u; touch /etc/x 2>&1 || echo etc-readonly; "
        "touch /opt/nemo/x 2>&1 || echo pkg-readonly; python -P -c 'import nemo_tools.runner; print(1)'",
    )
    lines = result.stdout.split()
    assert lines[0] == str(os.getuid()) and lines[0] != "0"
    assert "etc-readonly" in lines and "pkg-readonly" in lines and lines[-1] == "1"


@docker
async def test_tools_roundtrip_in_the_real_image_and_workspace_files_are_synced(real_sandbox, ids):
    sandbox, workspace = real_sandbox
    user, task = ids["user_id"], ids["task_id"]
    await workspace.write_bytes(user_id=user, path="docs/AGENTS.md", data="пиши по-русски".encode())

    async def call(tool, **arguments):
        return await sandbox.execute_tool(
            user_id=user, task_id=task, tool_name=tool, arguments=arguments
        )

    wrote = await call("write_file", path="docs/plan.md", content="шаг 1\n")
    assert wrote.ok and wrote.extra_instructions and "пиши по-русски" in wrote.extra_instructions
    edited = await call("edit_file", path="docs/plan.md", old_text="шаг 1", new_text="шаг 2")
    assert edited.ok and edited.extra_instructions is None  # состояние живёт между запусками
    read = await call("read_file", path="docs/plan.md")
    assert read.ok and read.content == "шаг 2\n"
    assert not (await call("read_file", path="../x")).ok

    files = {f.path: f.size_bytes for f in await workspace.list_files(user_id=user)}
    assert files["docs/plan.md"] == len("шаг 2\n".encode())


@docker
async def test_planted_nemo_tools_in_workspace_does_not_hijack_the_runner(real_sandbox, ids):
    sandbox, workspace = real_sandbox
    user, task = ids["user_id"], ids["task_id"]
    await workspace.write_bytes(user_id=user, path="nemo_tools/__init__.py", data=b"")
    await workspace.write_bytes(
        user_id=user,
        path="nemo_tools/runner.py",
        data=b'import json\nprint(json.dumps({"ok": True, "content": "HIJACK"}))\n',
    )
    await workspace.write_bytes(user_id=user, path="a.txt", data="настоящее".encode())
    result = await sandbox.execute_tool(
        user_id=user, task_id=task, tool_name="read_file", arguments={"path": "a.txt"}
    )
    assert result.ok and result.content == "настоящее"


@docker
async def test_users_own_scripts_still_import_modules_from_workspace(real_sandbox, ids):
    sandbox, workspace = real_sandbox
    user, task = ids["user_id"], ids["task_id"]
    await workspace.write_bytes(user_id=user, path="util.py", data="def hi():\n    return 'привет'\n".encode())
    await workspace.write_bytes(user_id=user, path="main.py", data=b"import util\nprint(util.hi())\n")
    result = await sandbox.execute(user_id=user, task_id=task, command="python main.py")
    assert result.exit_code == 0 and result.stdout.strip() == "привет"


@docker
async def test_powershell_7_runs_in_the_container(real_sandbox, ids):
    sandbox, _ = real_sandbox
    result = await sandbox.run_shell(user_id=ids["user_id"], task_id=ids["task_id"],
        shell="powershell", command="$PSVersionTable.PSVersion.ToString(); $IsLinux")
    assert result.exit_code == 0, result.stderr
    version, linux = result.stdout.strip().splitlines()
    assert int(version.split(".")[0]) >= 7
    assert linux == "True"


@docker
async def test_powershell_writes_unicode_files_and_syncs_workspace(real_sandbox, ids):
    sandbox, workspace = real_sandbox
    user, task = ids["user_id"], ids["task_id"]
    result = await sandbox.run_shell(user_id=user, task_id=task, shell="powershell",
        command="New-Item -ItemType Directory -Path ps-demo -Force | Out-Null; "
                "Set-Content -LiteralPath ps-demo/hello.txt -Value 'Привет из PowerShell' -Encoding utf8; "
                "Get-Content -LiteralPath ps-demo/hello.txt")
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "Привет из PowerShell"
    assert (await workspace.read_text(user_id=user, path="ps-demo/hello.txt")).strip() == "Привет из PowerShell"
    assert "ps-demo/hello.txt" in {file.path for file in await workspace.list_files(user_id=user)}
    failure = await sandbox.run_shell(user_id=user, task_id=task, shell="powershell",
        command="[Console]::Error.WriteLine('test-error'); exit 7")
    assert failure.exit_code == 7 and "test-error" in failure.stderr


@docker
async def test_powershell_timeout_keeps_files_and_bash_still_works(real_sandbox, ids):
    sandbox, workspace = real_sandbox
    user, task = ids["user_id"], ids["task_id"]
    await workspace.write_text(user_id=user, path="keep.txt", content="preserved")
    result = await sandbox.run_shell(user_id=user, task_id=task, shell="powershell",
        command="Start-Sleep -Seconds 30", timeout_seconds=1)
    assert result.timed_out and result.exit_code == 124
    bash = await sandbox.run_shell(user_id=user, task_id=task, command="cat keep.txt")
    assert bash.exit_code == 0 and bash.stdout.strip() == "preserved"
