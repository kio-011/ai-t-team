"""Сквозная проверка шага участника 2: web и worker отдельными процессами.

Поднимает на отдельной базе PostgreSQL: миграции, сценарную модель, процесс `web`
(без доступа к Docker) и процесс `worker` (с Docker и образом nemo-sandbox), затем
через HTTP проходит сценарии. Реальная модель не нужна.

Запуск (из корня репозитория, образ nemo-sandbox:latest уже собран):

    python 2/e2e/run_e2e.py --workdir ~/nemo-e2e --pg-url postgresql://nemo@127.0.0.1:5433

Папка workdir должна быть доступна демону Docker под тем же путём (на Linux так и есть).
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from fake_llm import FakeLLM  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HEADERS = {"X-Nemo-Client": "1"}
PASSWORD = "e2e-strong-password"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""), flush=True)
    return bool(ok)


def sh(*args, env=None, check_rc=True):
    process = subprocess.run(args, env=env, capture_output=True, text=True, cwd=ROOT)
    if check_rc and process.returncode:
        raise RuntimeError(f"{args}: {process.stdout}\n{process.stderr}")
    return process


def prepare_database(pg_url: str, db: str, env: dict) -> None:
    import psycopg

    with psycopg.connect(f"{pg_url}/postgres", autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        admin.execute(f'CREATE DATABASE "{db}"')
    with psycopg.connect(f"{pg_url}/{db}", autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    sh(sys.executable, "-m", "alembic", "upgrade", "head", env=env)


def wait_task(client: httpx.Client, task_id: str, timeout: float = 60.0, until=("completed", "failed", "cancelled")):
    deadline = time.monotonic() + timeout
    task = {}
    while time.monotonic() < deadline:
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        if task["status"] in until:
            return task
        time.sleep(0.3)
    return task


def ask(client: httpx.Client, chat: str, text: str, **wait):
    task = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": text}).json()
    return task["task_id"], wait_task(client, task["task_id"], **wait)


def tool_messages(client: httpx.Client, chat: str) -> list[dict]:
    return [m for m in client.get(f"/api/v1/conversations/{chat}/messages").json() if m["role"] == "tool"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--pg-url", default="postgresql://nemo@127.0.0.1:5433")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--quota-bytes", type=int, default=1_048_576)
    args = parser.parse_args()

    workdir = args.workdir.expanduser().resolve()
    workspaces = workdir / "workspaces"
    workspaces.mkdir(parents=True, exist_ok=True)
    db = "nemo_e2e"
    llm = FakeLLM().start()

    base = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "DATABASE_URL": f"postgresql+psycopg://{args.pg_url.split('//', 1)[1]}/{db}",
        "NEMO_DATABASE_URL": f"postgresql+asyncpg://{args.pg_url.split('//', 1)[1]}/{db}",
        "NEMO_BACKEND": "integrated",
        "NEMO_DEV_MODE": "false",
        "NEMO_SECURE_COOKIE": "false",
        "NEMO_PUBLIC_URL": f"http://127.0.0.1:{args.port}",
        "LITELLM_BASE_URL": f"http://127.0.0.1:{llm.port}/v1",
        "LITELLM_API_KEY": "e2e",
        "NEMO_WORKSPACE_ROOT": str(workspaces),
        "NEMO_WORKSPACE_QUOTA_BYTES": str(args.quota_bytes),
        "NEMO_SANDBOX_USER": f"{os.getuid()}:{os.getgid()}",
    }
    web_env = {**base, "NEMO_ROLE": "web"}
    web_env.pop("DOCKER_HOST", None)
    web_env["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"  # у web Docker недоступен намеренно
    worker_env = {**base, "NEMO_ROLE": "worker"}

    processes: list[subprocess.Popen] = []
    stale = sh("docker", "ps", "-aq", "--filter", "label=nemo.managed=true", check_rc=False).stdout.split()
    if stale:  # контейнеры прошлых запусков мешают проверке отмены
        sh("docker", "rm", "-f", *stale, check_rc=False)
    try:
        prepare_database(args.pg_url, db, base)
        logs = {name: open(workdir / f"{name}.log", "w") for name in ("web", "worker")}
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "api.main:create_app", "--factory",
             "--host", "127.0.0.1", "--port", str(args.port), "--no-access-log"],
            env=web_env, cwd=ROOT, stdout=logs["web"], stderr=subprocess.STDOUT))
        processes.append(subprocess.Popen(
            [sys.executable, "-m", "api.worker"],
            env=worker_env, cwd=ROOT, stdout=logs["worker"], stderr=subprocess.STDOUT))

        client = httpx.Client(base_url=f"http://127.0.0.1:{args.port}", headers=HEADERS, timeout=30)
        for _ in range(60):
            try:
                if client.get("/api/v1/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError("web не поднялся")
        time.sleep(2)  # worker выполняет проверку песочницы при старте

        user = client.post("/api/v1/auth/register", json={"username": "e2e", "password": PASSWORD}).json()
        chat = client.post("/api/v1/conversations", json={"title": "e2e"}).json()["id"]
        check("web и worker запущены отдельными процессами", processes[0].poll() is None and processes[1].poll() is None)

        # --- A. AGENTS.md, создать и запустить программу
        rules = "Всегда отвечай по-русски. Проектное правило E2E-42."
        up = client.post("/api/v1/files", files={"file": ("AGENTS.md", rules.encode())})
        check("загрузка AGENTS.md через web", up.status_code == 201, str(up.status_code))
        _, task = ask(client, chat, "Создай hello.py и запусти его")
        check("A: задача выполнена worker'ом", task["status"] == "completed", json.dumps(task, ensure_ascii=False)[:300])
        check("A: вывод программы дошёл до ответа", "привет из песочницы" in (task.get("result") or ""), task.get("result") or "")
        hello = workspaces / user["id"] / "hello.py"
        check("A: файл создан на диске в папке пользователя", hello.is_file(), str(hello))
        check("A: список файлов сайта видит hello.py и AGENTS.md",
              {"hello.py", "AGENTS.md"} <= {f["name"] for f in client.get("/api/v1/files").json()})
        first = llm.requests[0]
        names = {t["function"]["name"] for t in first["tools"]}
        check("A: модели доступны все 8 инструментов песочницы",
              {"read_file", "list_dir", "find_files", "search_text", "write_file", "edit_file", "load_skill", "run_shell"} <= names,
              ", ".join(sorted(names)))
        check("A: AGENTS.md пользователя попал в запрос к модели", "E2E-42" in json.dumps(first["messages"], ensure_ascii=False))
        check("A: AGENTS.md присутствует в каждом запросе к модели за задачу",
              all("E2E-42" in json.dumps(r["messages"], ensure_ascii=False) for r in llm.requests[:3]))

        # --- B. выход за пределы папки
        _, task = ask(client, chat, "Прочитай passwd")
        errors = [m["content"] for m in tool_messages(client, chat) if "path_outside_workspace" in m["content"]]
        check("B: выход за папку заблокирован с кодом path_outside_workspace", bool(errors), (errors or [""])[0][:160])
        check("B: задача при этом завершилась штатно", task["status"] == "completed", task["status"])

        # --- C. квота (программная проверка участника 3; жёсткая квота ФС только на Linux с XFS)
        _, task = ask(client, chat, "Заполни диск")
        big = workspaces / user["id"] / "big.bin"
        quota_errors = [m["content"] for m in tool_messages(client, chat) if "quota_exceeded" in m["content"]]
        check("C: превышение квоты замечено после команды", bool(quota_errors), (quota_errors or [""])[0][:160])
        check("C: файл остался на диске (мягкая проверка, не жёсткая квота)",
              big.is_file() and big.stat().st_size > args.quota_bytes, f"{big.stat().st_size if big.is_file() else 0} байт")
        _, task = ask(client, chat, "ещё команда")
        shell_blocked = [m["content"] for m in tool_messages(client, chat)[-1:] if "уже заполнена" in m["content"]]
        check("C: следующий запуск shell в заполненной папке отклонён до выполнения", bool(shell_blocked),
              (shell_blocked or [""])[0][:160])

        # --- D. отмена выполняющейся команды
        big.unlink()  # администратор освобождает место: иначе shell отклонит команду по квоте
        task_id = client.post(f"/api/v1/conversations/{chat}/messages", json={"message": "Подожди, не отвечай"}).json()["task_id"]
        running = wait_task(client, task_id, timeout=20, until=("running", "completed", "failed", "cancelled"))
        time.sleep(4)
        client.post(f"/api/v1/tasks/{task_id}/cancel")
        final = wait_task(client, task_id, timeout=30, until=("cancelled", "completed", "failed"))
        check("D: отмена из web дошла до worker", final["status"] == "cancelled", f"{running['status']} -> {final['status']}")
        time.sleep(2)
        leftover = sh("docker", "ps", "--filter", f"label=nemo.user_id={user['id']}", "-q", check_rc=False).stdout.split()
        check("D: контейнер пользователя остановлен и удалён после отмены", not leftover, f"контейнеров: {len(leftover)}")

        # --- E. учёт файлов
        db_rows = sh("psql", f"{args.pg_url}/{db}", "-At", "-c",
                     "select path||':'||size_bytes from workspace_files order by path", check_rc=False).stdout
        disk = {p.relative_to(workspaces / user['id']).as_posix(): p.stat().st_size
                for p in (workspaces / user["id"]).rglob("*") if p.is_file()}
        recorded = dict(line.rsplit(":", 1) for line in db_rows.split() if ":" in line)
        check("E: размеры в workspace_files совпадают с диском",
              all(str(disk.get(path)) == size for path, size in recorded.items()) and "hello.py" in recorded,
              db_rows.replace("\n", "; ")[:200])
    except Exception as exc:  # noqa: BLE001
        check("сквозная проверка дошла до конца", False, repr(exc))
    finally:
        for process in processes:
            process.send_signal(signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
        stopped = [p.returncode for p in processes]
        if processes:
            check("web и worker остановились по SIGTERM", all(code is not None for code in stopped), str(stopped))
        rest = sh("docker", "ps", "-aq", "--filter", "label=nemo.managed=true", check_rc=False).stdout.split()
        if rest:
            sh("docker", "rm", "-f", *rest, check_rc=False)
        llm.stop()

    (workdir / "results.json").write_text(
        json.dumps([{"name": n, "ok": ok, "detail": d} for n, ok, d in RESULTS], ensure_ascii=False, indent=2),
        encoding="utf-8")
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\nИтого: {len(RESULTS) - len(failed)} из {len(RESULTS)} проверок прошли")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
