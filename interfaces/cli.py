"""nemo CLI: uses exactly the same authenticated API as the website."""
import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path
from uuid import UUID

import httpx

from interfaces.chat import interactive_chat


def config_path():
    return Path(os.getenv("NEMO_CLI_CONFIG", str(Path.home() / ".config" / "nemo" / "cli.json")))


def read_config():
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_config(config):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(config, file)
    path.chmod(0o600)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nemo", description="nemo — персональный ассистент")
    parser.add_argument("--url", default=os.getenv("NEMO_URL"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="Привязать CLI одноразовым кодом с сайта")
    sub.add_parser("logout", help="Отозвать текущий CLI-токен")
    sub.add_parser("conversations", help="Показать чаты")
    create = sub.add_parser("new", help="Создать чат")
    create.add_argument("title", nargs="?", default="Новый чат")
    history = sub.add_parser("history", help="История чата")
    history.add_argument("conversation_id", type=UUID)
    send = sub.add_parser("send", help="Отправить сообщение")
    send.add_argument("conversation_id", type=UUID)
    send.add_argument("message")
    send.add_argument("--wait", action="store_true", help="Ждать результата до 5 минут")
    task = sub.add_parser("task", help="Статус задачи")
    task.add_argument("task_id", type=UUID)
    cancel = sub.add_parser("cancel", help="Отменить задачу")
    cancel.add_argument("task_id", type=UUID)
    sub.add_parser("files", help="Файлы пользователя")
    upload = sub.add_parser("upload", help="Загрузить файл")
    upload.add_argument("path", type=Path)
    sub.add_parser("reminders", help="Показать напоминания")
    sub.add_parser("notifications", help="Показать уведомления")
    chat = sub.add_parser("chat", help="Общаться с Nemo: выбрать чат и писать без ID")
    chat.add_argument("conversation_id", nargs="?", type=UUID)
    chat.add_argument("--new", action="store_true", help="Начать новый чат")
    serve = sub.add_parser("serve", help="Запустить сайт и backend на этом компьютере")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--backend", choices=("integrated", "local"))
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            import uvicorn
            from dotenv import load_dotenv
            load_dotenv()
            os.environ.setdefault("NEMO_DEV_MODE", "true")
            os.environ.setdefault("NEMO_SECURE_COOKIE", "false")
            os.environ.setdefault("NEMO_PUBLIC_URL", f"http://127.0.0.1:{args.port}")
            if args.backend:
                os.environ["NEMO_BACKEND"] = args.backend
            uvicorn.run("api.main:create_app", factory=True, host="127.0.0.1", port=args.port, access_log=False)
            return 0
        config = read_config()
        server = (args.url or config.get("url") or "http://127.0.0.1:8000").rstrip("/")
        if not server.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
            raise ValueError("Для удалённого сервера используйте HTTPS")
        headers = {"X-Nemo-Client": "1"}
        # Never send a stored token to a different server.
        if config.get("url") == server and config.get("token"):
            headers["Authorization"] = "Bearer " + config["token"]
        with httpx.Client(base_url=server + "/api/v1/", headers=headers, timeout=30) as client:
            def call(method, path, **kwargs):
                response = client.request(method, path, **kwargs)
                data = response.json()
                if response.is_error:
                    raise ValueError(data.get("error", {}).get("message", f"HTTP {response.status_code}"))
                return data

            if args.command == "login":
                code = getpass.getpass("Одноразовый код с сайта nemo: ").strip()
                result = call("POST", "auth/cli/pair", json={"code": code})
                save_config({"url": server, "token": result["access_token"]})
                print("nemo: CLI подключён. Команда nemo conversations покажет ваши чаты.")
                return 0
            if args.command == "logout":
                call("POST", "auth/logout")
                config_path().unlink(missing_ok=True)
                print("nemo: вы вышли из аккаунта")
                return 0
            if "Authorization" not in headers:
                raise ValueError("Сначала выполните nemo login для этого сервера")
            if args.command == "chat":
                if args.new and args.conversation_id:
                    raise ValueError("Выберите либо ID существующего чата, либо --new")
                return interactive_chat(call, conversation_id=args.conversation_id, new=args.new)
            if args.command == "conversations":
                result = call("GET", "conversations")
            elif args.command == "new":
                result = call("POST", "conversations", json={"title": args.title})
            elif args.command == "history":
                result = call("GET", f"conversations/{args.conversation_id}/messages")
            elif args.command == "send":
                result = call("POST", f"conversations/{args.conversation_id}/messages", json={"message": args.message})
                if args.wait:
                    deadline = time.monotonic() + 300
                    while result["status"] in ("queued", "running"):
                        if result.get("execution_available") is False:
                            print("nemo: сервис агента ещё не подключён; задача остаётся в очереди.", file=sys.stderr)
                            break
                        if time.monotonic() >= deadline:
                            print("nemo: время ожидания истекло; задача продолжает выполняться.", file=sys.stderr)
                            break
                        time.sleep(2)
                        result = call("GET", f"tasks/{result['task_id']}")
            elif args.command == "task":
                result = call("GET", f"tasks/{args.task_id}")
            elif args.command == "cancel":
                result = call("POST", f"tasks/{args.task_id}/cancel")
            elif args.command == "upload":
                if args.path.stat().st_size > 10 * 1024 * 1024:
                    raise ValueError("Максимальный размер файла — 10 МБ")
                with args.path.open("rb") as file:
                    result = call("POST", "files", files={"file": (args.path.name, file)})
            else:
                result = call("GET", args.command)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except (ValueError, OSError, httpx.HTTPError) as error:
        print(f"nemo: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
