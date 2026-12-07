from interfaces.chat import interactive_chat


def test_choose_chat_and_converse_without_ids():
    requests, output = [], []
    answers = iter(["1", "Привет из терминала", "/exit"])
    def call(method, path, **kwargs):
        requests.append((method, path, kwargs))
        if path == "conversations":
            return [{"id": "chat-web", "title": "Чат с сайта"}]
        if method == "GET" and path.endswith("/messages"):
            return [{"role": "user", "content": "Сообщение с сайта"}]
        if method == "POST" and path.endswith("/messages"):
            return {"task_id": "task-1", "status": "queued"}
        return {"task_id": "task-1", "status": "completed", "result": "Привет!"}
    assert interactive_chat(call, read=lambda _: next(answers), write=output.append, sleep=lambda _: None) == 0
    assert ("POST", "conversations/chat-web/messages", {"json": {"message": "Привет из терминала"}}) in requests
    assert "Вы: Сообщение с сайта" in output and "Nemo: Привет!" in output
    assert not any(method == "POST" and path == "conversations" for method, path, _ in requests)


def test_new_draft_is_created_only_on_first_message_and_reports_real_error():
    requests, output = [], []
    answers = iter(["", "/new", "/help", "Мой вопрос", "/exit"])
    def call(method, path, **kwargs):
        requests.append((method, path))
        if path == "conversations":
            return {"id": "new-chat", "title": kwargs["json"]["title"]}
        if path.endswith("/messages"):
            return {"task_id": "t", "status": "failed", "error": "LiteLLM недоступен"}
        raise AssertionError(path)
    assert interactive_chat(call, new=True, read=lambda _: next(answers), write=output.append) == 0
    assert requests.count(("POST", "conversations")) == 1
    assert "Nemo: LiteLLM недоступен" in output


def test_ctrl_c_during_wait_cancels_task_and_keeps_chat_open():
    requests, output = [], []
    answers = iter(["Вопрос", "/exit"])
    def call(method, path, **kwargs):
        requests.append((method, path))
        if path == "conversations":
            return {"id": "c", "title": "Вопрос"}
        if path.endswith("/messages"):
            return {"task_id": "t", "status": "queued"}
        if path.endswith("/cancel"):
            return {"status": "cancelled"}
        raise AssertionError(path)
    def interrupt(_):
        raise KeyboardInterrupt()
    assert interactive_chat(call, new=True, read=lambda _: next(answers), write=output.append, sleep=interrupt) == 0
    assert ("POST", "tasks/t/cancel") in requests
