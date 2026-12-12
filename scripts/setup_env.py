#!/usr/bin/env python3
"""Подготовка и проверка файла .env: единственного места настроек Nemo.

    python scripts/setup_env.py            создать/дополнить .env, сгенерировать секреты,
                                           определить пути, показать отчёт
    python scripts/setup_env.py --check    только отчёт, файл не меняется
    python scripts/setup_env.py --online   отчёт + живая проверка ключей (запросы к сервисам)

Только стандартная библиотека. Значения секретов в отчёт и вывод не попадают
(показываются первые символы). Существующие значения в .env не перезаписываются.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")

# Секреты, которые приложение использует только внутри себя: создаются автоматически.
GENERATED = {
    "NEMO_ENCRYPTION_KEY": lambda: base64.urlsafe_b64encode(os.urandom(32)).decode(),
    "NEMO_INTERNAL_KEY": lambda: secrets.token_urlsafe(32),
    "SEARXNG_SECRET": lambda: secrets.token_hex(24),
}
DEFAULT_SANDBOX_USER = "10001:10001"


# --- чтение и запись .env ----------------------------------------------------


def parse_env(text: str) -> dict[str, str]:
    """Незакомментированные строки KEY=VALUE (последнее значение побеждает)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = KEY_LINE.match(line.strip())
        if match:
            values[match.group(1)] = match.group(2).strip().strip('"').strip("'")
    return values


def set_value(text: str, key: str, value: str) -> str:
    """Подставляет значение в первую строку KEY=..., иначе добавляет в конец файла."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = KEY_LINE.match(line.strip())
        if match and match.group(1) == key:
            lines[index] = f"{key}={value}"
            return "\n".join(lines) + "\n"
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def mask(value: str) -> str:
    if not value:
        return "(пусто)"
    return value[:4] + "…" if len(value) > 8 else "задано"


# --- определение путей --------------------------------------------------------


def run(command: list[str], timeout: float = 15.0) -> str | None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def detect_docker_gid() -> str | None:
    """gid группы, которой принадлежит docker.sock там, где работает Docker."""
    if platform.system() == "Linux":
        try:
            return str(os.stat("/var/run/docker.sock").st_gid)
        except OSError:
            return None
    if shutil.which("colima"):
        out = run(["colima", "ssh", "--", "stat", "-c", "%g", "/var/run/docker.sock"])
        if out and out.isdigit():
            return out
    return None


def default_workspaces() -> Path:
    return Path.home() / "nemo-data" / "workspaces"


# --- подготовка ---------------------------------------------------------------


@dataclass
class Change:
    key: str
    action: str


def prepare(env_path: Path, example_path: Path, *, detect_gid=detect_docker_gid) -> list[Change]:
    """Создаёт .env из шаблона, добавляет недостающие ключи и заполняет автоматические."""
    changes: list[Change] = []
    template = example_path.read_text(encoding="utf-8")
    if env_path.exists():
        text = env_path.read_text(encoding="utf-8")
    else:
        text = template
        changes.append(Change(".env", "создан из .env.example"))
    values = parse_env(text)

    for key, default in parse_env(template).items():
        if key not in values and key not in GENERATED:
            text = set_value(text, key, default)
            values[key] = default
            changes.append(Change(key, "добавлен (в файле его не было)"))

    for key, make in GENERATED.items():
        if not values.get(key):
            text = set_value(text, key, make())
            values[key] = "x"
            changes.append(Change(key, "сгенерирован"))

    if not values.get("NEMO_WORKSPACES_PATH"):
        path = default_workspaces()
        text = set_value(text, "NEMO_WORKSPACES_PATH", str(path))
        values["NEMO_WORKSPACES_PATH"] = str(path)
        changes.append(Change("NEMO_WORKSPACES_PATH", f"определён: {path}"))
    workspace = Path(values["NEMO_WORKSPACES_PATH"]).expanduser()
    if not workspace.exists():
        workspace.mkdir(parents=True, exist_ok=True)
        changes.append(Change("NEMO_WORKSPACES_PATH", "папка создана"))

    if not values.get("DOCKER_GID"):
        gid = detect_gid()
        if gid:
            text = set_value(text, "DOCKER_GID", gid)
            values["DOCKER_GID"] = gid
            changes.append(Change("DOCKER_GID", f"определён: {gid}"))

    if not env_path.exists() or env_path.read_text(encoding="utf-8") != text:
        env_path.write_text(text, encoding="utf-8")
        env_path.chmod(0o600)
    return changes


# --- отчёт ---------------------------------------------------------------------


@dataclass
class Item:
    name: str
    status: str  # ok | warn | missing
    detail: str
    required: bool = False


def evaluate(values: dict[str, str]) -> list[Item]:
    """Что включено при текущем .env (без обращений к сети)."""
    get = values.get
    items: list[Item] = []

    key = get("CLOUD_LLM_API_KEY", "")
    config = get("LITELLM_CONFIG", "")
    if "ollama" in config or config.endswith("litellm.yaml"):
        items.append(Item("Модель", "ok", "локальная Qwen через Ollama: ключ не нужен", True))
    elif not key:
        items.append(Item("Модель", "missing", "задайте CLOUD_LLM_API_KEY (docs/setup.md, раздел 1)", True))
    elif "gemini" in config and not key.startswith("AIza"):
        items.append(Item("Модель", "warn", "ключ не похож на ключ Gemini (обычно начинается с AIza)", True))
    else:
        items.append(Item("Модель", "ok", f"{get('CLOUD_LLM_MODEL', '?')}, ключ {mask(key)}", True))

    items.append(
        Item("Эмбеддинги памяти", "ok", get("LITELLM_EMBEDDING_MODEL"), False)
        if get("LITELLM_EMBEDDING_MODEL")
        else Item("Эмбеддинги памяти", "warn", "LITELLM_EMBEDDING_MODEL пуст: память работает без векторов")
    )

    tavily = get("TAVILY_API_KEY", "")
    if tavily and not tavily.startswith("tvly-"):
        items.append(Item("Веб-поиск", "warn", "ключ Tavily обычно начинается с tvly-"))
    elif tavily:
        items.append(Item("Веб-поиск", "ok", f"SearXNG (в compose) + запасной Tavily {mask(tavily)}"))
    else:
        items.append(Item("Веб-поиск", "ok", "SearXNG (в compose); запасной Tavily не задан, рекомендуется"))

    token = get("GITHUB_MCP_TOKEN", "")
    if not token:
        items.append(Item("GitHub и MCP", "ok", "каждый пользователь подключает свой токен в приложении (Настройки, GitHub)"))
    elif not token.startswith(("ghp_", "github_pat_", "gho_")):
        items.append(Item("GitHub и MCP", "warn", "общий токен не похож на GitHub PAT"))
    else:
        items.append(Item("GitHub и MCP", "warn", f"задан ОБЩИЙ токен {mask(token)}: его используют все, у кого нет личного"))

    url = get("EXTERNAL_CALENDAR_URL", "")
    if not url:
        items.append(Item("Внешний календарь", "missing", "задайте EXTERNAL_CALENDAR_URL (ссылка на .ics)"))
    elif not url.startswith(("http://", "https://")):
        items.append(Item("Внешний календарь", "warn", "ссылка должна начинаться с http:// или https://"))
    else:
        items.append(Item("Внешний календарь", "ok", url if len(url) < 60 else url[:57] + "…"))

    google = [get(k, "") for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")]
    if all(google):
        items.append(Item("Личный календарь (OAuth)", "ok", "ключи Google заданы"))
    elif any(google):
        items.append(Item("Личный календарь (OAuth)", "warn", "заданы не оба: нужны GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET"))
    else:
        items.append(Item("Личный календарь (OAuth)", "missing", "ключи Google не заданы (docs/setup.md, раздел 5)"))

    workspace = get("NEMO_WORKSPACES_PATH", "")
    if workspace and Path(workspace).expanduser().is_dir():
        items.append(Item("Папка файлов пользователей", "ok", workspace, True))
    else:
        items.append(Item("Папка файлов пользователей", "missing", "NEMO_WORKSPACES_PATH не задан или нет папки", True))
    if get("DOCKER_GID"):
        items.append(Item("Доступ к Docker (gid)", "ok", f"DOCKER_GID={get('DOCKER_GID')}", True))
    else:
        items.append(Item("Доступ к Docker (gid)", "missing", "DOCKER_GID не определён: Docker запущен?", True))

    secrets_ok = all(get(k) for k in ("NEMO_ENCRYPTION_KEY", "NEMO_INTERNAL_KEY"))
    items.append(Item("Внутренние секреты", "ok" if secrets_ok else "missing", "сгенерированы" if secrets_ok else "запустите без --check"))
    return items


MARKS = {"ok": "[ok]     ", "warn": "[внимание]", "missing": "[нет]    "}


def print_report(items: list[Item], *, live: bool = False) -> bool:
    print()
    for item in items:
        print(f"  {MARKS[item.status]} {item.name}: {item.detail}")
    if live:
        failed = [i.name for i in items if i.status != "ok"]
        print()
        print("Живая проверка пройдена." if not failed else "Не прошли: " + ", ".join(failed) + ".")
        return not failed
    required_missing = [i for i in items if i.required and i.status != "ok"]
    print()
    if required_missing:
        print("Обязательные настройки не готовы: " + ", ".join(i.name for i in required_missing))
        return False
    optional = [i.name for i in items if i.status != "ok"]
    print("Обязательное готово." + (f" Не включено: {', '.join(optional)}." if optional else " Всё настроено."))
    return True


# --- живая проверка ------------------------------------------------------------


def fetch(url: str, *, headers: dict[str, str] | None = None, body: bytes | None = None, timeout: float = 20.0):
    request = urllib.request.Request(url, data=body, headers=headers or {}, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, {}, str(error).encode()


def online_checks(values: dict[str, str]) -> list[Item]:
    """Реальные запросы с ключами. Тексты ключей в вывод не попадают."""
    items: list[Item] = []
    key = values.get("CLOUD_LLM_API_KEY", "")
    if key and "gemini" in values.get("LITELLM_CONFIG", ""):
        status, _, body = fetch(f"https://generativelanguage.googleapis.com/v1beta/models?pageSize=200&key={key}")
        if status == 200:
            names = {m["name"].split("/")[-1] for m in json.loads(body).get("models", [])}
            model = values.get("CLOUD_LLM_MODEL", "").split("/")[-1]
            if model in names:
                items.append(Item("Gemini: ключ и модель", "ok", f"ключ принят, модель {model} доступна"))
            else:
                items.append(Item("Gemini: ключ и модель", "warn", f"ключ принят, но модели {model} в списке нет"))
        else:
            items.append(Item("Gemini: ключ и модель", "missing", f"HTTP {status}: ключ отклонён или нет сети"))
    token = values.get("GITHUB_MCP_TOKEN", "")
    if token:  # проверяется только общий токен: личные токены хранятся в БД
        status, headers, body = fetch(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "nemo-setup"},
        )
        if status == 200:
            login = json.loads(body).get("login", "?")
            items.append(Item("GitHub: токен", "ok", f"принят, пользователь {login}"))
        else:
            items.append(Item("GitHub: токен", "missing", f"HTTP {status}: токен отклонён или истёк"))
    tavily = values.get("TAVILY_API_KEY", "")
    if tavily:
        payload = json.dumps({"query": "test", "max_results": 1}).encode()
        status, _, _ = fetch(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {tavily}", "Content-Type": "application/json"},
            body=payload,
        )
        items.append(
            Item("Tavily: ключ", "ok" if status == 200 else "missing",
                 "принят (потрачен 1 кредит)" if status == 200 else f"HTTP {status}: ключ отклонён")
        )
    url = values.get("EXTERNAL_CALENDAR_URL", "")
    if url.startswith(("http://", "https://")):
        status, _, body = fetch(url)
        events = body.count(b"BEGIN:VEVENT") if status == 200 else 0
        if status == 200 and b"BEGIN:VCALENDAR" in body:
            items.append(Item("Внешний календарь: ссылка", "ok", f"доступна, событий: {events}"))
        else:
            items.append(Item("Внешний календарь: ссылка", "missing", f"HTTP {status}: это не календарь .ics или ссылка недоступна"))
    return items


# --- запуск ---------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подготовка и проверка .env для Nemo")
    parser.add_argument("--check", action="store_true", help="только отчёт, файл не менять")
    parser.add_argument("--online", action="store_true", help="живая проверка ключей (файл не менять)")
    parser.add_argument("--env", type=Path, default=ROOT / ".env", help="путь к .env")
    args = parser.parse_args(argv)
    example = ROOT / ".env.example"

    if not args.check and not args.online:
        changes = prepare(args.env, example)
        print(f"Файл: {args.env}")
        for change in changes:
            print(f"  изменено: {change.key}: {change.action}")
        if not changes:
            print("  изменений нет: всё уже заполнено")
    elif not args.env.exists():
        print(f"Файла {args.env} нет: запустите `python scripts/setup_env.py` без флагов.")
        return 1

    values = parse_env(args.env.read_text(encoding="utf-8"))
    ready = print_report(evaluate(values))
    if args.online:
        print("\nЖивая проверка:")
        live = online_checks(values)
        ok_live = print_report(live, live=True) if live else True
        if not live:
            print("  нечего проверять: ключи не заданы")
        ready = ready and ok_live
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
