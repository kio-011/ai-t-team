"""Interactive terminal client sharing the same conversations and history as the website."""
import time

import httpx

HELP = "/new — новый чат · /chats — выбрать чат · /history — история · /cancel — отмена · /exit — выход"


def interactive_chat(call, *, conversation_id=None, new=False, read=None, write=print, sleep=time.sleep):
    read = read or input
    current = str(conversation_id) if conversation_id else None
    title = "Новый чат"
    last_task = None

    def history():
        if not current:
            return
        messages = call("GET", f"conversations/{current}/messages")
        for message in messages:
            if message["role"] in ("user", "assistant") and message.get("content"):
                write(("Вы: " if message["role"] == "user" else "Nemo: ") + message["content"])

    def choose():
        chats = call("GET", "conversations")
        chats = sorted(reversed(chats), key=lambda chat: not chat.get("pinned", False))
        write("\nВаши чаты:")
        for number, chat in enumerate(chats, 1):
            write(f"  {number}. {chat['title']}" + (" [закреплён]" if chat.get("pinned") else ""))
        write("  n. Новый чат\n  q. Выход")
        while True:
            answer = read("Выберите номер или n: ").strip().lower()
            if answer in ("q", "/exit"):
                return None, None
            if answer == "n" or (not answer and not chats):
                return None, "Новый чат"
            if answer.isdigit() and 1 <= int(answer) <= len(chats):
                chat = chats[int(answer) - 1]
                return chat["id"], chat["title"]
            write("Введите номер из списка, n или q.")

    write("Nemo — чат в терминале")
    write(HELP)
    try:
        if current:
            title = next((chat["title"] for chat in call("GET", "conversations") if chat["id"] == current), "Чат")
        if not current and not new:
            current, title = choose()
            if title is None:
                return 0
        write("\n" + title)
        history()
        while True:
            text = read("\nВы: ").strip()
            if not text:
                continue
            if text in ("/exit", "/quit"):
                return 0
            if text == "/help":
                write(HELP)
                continue
            if text == "/new":
                current, title, last_task = None, "Новый чат", None
                write("\nНовый чат. Напишите первое сообщение.")
                continue
            if text == "/chats":
                current, title = choose()
                if title is None:
                    return 0
                last_task = None
                write("\n" + title)
                history()
                continue
            if text == "/history":
                history()
                continue
            if text == "/cancel":
                if last_task:
                    call("POST", f"tasks/{last_task}/cancel")
                    write("Nemo: запрос на отмену отправлен.")
                else:
                    write("Nemo: нет задачи для отмены.")
                continue
            if text.startswith("/"):
                write(HELP)
                continue
            try:
                if not current:
                    chat = call("POST", "conversations", json={"title": text[:60]})
                    current, title = chat["id"], chat["title"]
                task = call("POST", f"conversations/{current}/messages", json={"message": text})
                last_task = task["task_id"]
                deadline = time.monotonic() + 300
                if task.get("execution_available") is not False:
                    write("Nemo думает… Ctrl+C — отменить запрос.")
                try:
                    while task["status"] in ("queued", "running"):
                        if task.get("execution_available") is False:
                            write("Nemo: сервис агента не подключён. Сообщение сохранено; задача ожидает выполнения.")
                            break
                        if time.monotonic() >= deadline:
                            write("Nemo: ожидание закончилось. Задача продолжает выполняться; /cancel — отменить.")
                            break
                        sleep(.5)
                        task = call("GET", f"tasks/{last_task}")
                except KeyboardInterrupt:
                    call("POST", f"tasks/{last_task}/cancel")
                    write("\nNemo: запрос на отмену отправлен.")
                    continue
                if task["status"] == "completed":
                    write("Nemo: " + (task.get("result") or "Готово."))
                elif task["status"] == "failed":
                    write("Nemo: " + str(task.get("error") or "Не удалось выполнить запрос"))
                elif task["status"] == "cancelled":
                    write("Nemo: запрос отменён.")
            except (ValueError, OSError, httpx.HTTPError) as error:
                write("Nemo: " + str(error))
    except (EOFError, KeyboardInterrupt):
        write("\nДо встречи!")
        return 0
