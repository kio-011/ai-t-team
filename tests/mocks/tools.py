"""Обработчики инструментов с готовыми JSON-результатами для тестов."""

from asyncio import CancelledError
from copy import deepcopy

from agent_core.contracts import ExecutionContext, JsonObject, ToolDefinition, ToolResult


class MockToolHandler:
    def __init__(self, result: ToolResult) -> None:
        self._result = deepcopy(result)
        self.calls: list[tuple[JsonObject, ExecutionContext]] = []

    async def __call__(self, arguments: JsonObject, context: ExecutionContext) -> ToolResult:
        if context.cancel_event.is_set():
            raise CancelledError
        self.calls.append((deepcopy(arguments), context))
        return deepcopy(self._result)


def _tool(
    name: str, description: str, required: tuple[str, ...], data: JsonObject,
) -> ToolDefinition:
    parameters: JsonObject = {
        "type": "object",
        "properties": {name: {"type": "string"} for name in required},
        "required": list(required),
        "additionalProperties": False,
    }
    return ToolDefinition(name, description, parameters, MockToolHandler(ToolResult(data=data)))


def mock_tool_definitions() -> tuple[ToolDefinition, ...]:
    return (
        _tool(
            "filesystem__read_file", "Прочитать тестовый файл.", ("path",),
            {"path": "notes.txt", "content": "Тестовое содержимое"},
        ),
        _tool(
            "filesystem__write_file", "Записать тестовый файл.", ("path", "content"),
            {"path": "notes.txt", "written": True},
        ),
        _tool(
            "shell__run", "Получить тестовый вывод команды.", ("command",),
            {"exit_code": 0, "stdout": "Результат из заглушки", "stderr": ""},
        ),
        _tool(
            "web_search", "Получить тестовую выдачу Tavily.", ("query",),
            {"results": [{
                "title": "Инструкция проекта",
                "url": "https://example.test/guide",
                "snippet": "Описание тестового результата поиска",
            }]},
        ),
        _tool(
            "calendar__list_events", "Получить тестовые события личного календаря.", (),
            {"events": [{"title": "Встреча команды", "starts_at": "2030-01-15T10:00:00Z"}]},
        ),
        _tool(
            "external_calendar__list_events", "Получить тестовые события внешнего календаря.", (),
            {"events": [{"title": "Лекция", "starts_at": "2030-01-15T12:00:00Z"}]},
        ),
        _tool(
            "reminders__create", "Вернуть идентификатор тестового напоминания.",
            ("text", "due_at"), {"reminder_id": "mock-reminder"},
        ),
    )
