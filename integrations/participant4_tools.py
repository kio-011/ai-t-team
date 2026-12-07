"""Tool definitions for participant 1. Adapt register() to the actual ToolRegistry.

Only schemas go to the LLM. user_id comes from the authenticated task context.
No LLM client or agent loop is implemented here.
"""
import json
from uuid import UUID

import httpx

TOOLS = [
    {"name": "reminders_create", "description": "Создать напоминание пользователя",
     "read_only": False, "parameters": {"type": "object", "additionalProperties": False,
        "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 2000},
            "due_at": {"type": "string", "format": "date-time", "description": "ISO 8601, обязательно со смещением часового пояса"},
            "timezone": {"type": "string", "description": "Часовой пояс IANA, например Europe/Moscow"},
            "recurrence": {"type": "string", "enum": ["none", "daily", "weekly"]}},
        "required": ["text", "due_at", "timezone"]}},
    {"name": "reminders_list", "description": "Получить напоминания пользователя", "read_only": True,
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "reminders_cancel", "description": "Отменить напоминание пользователя", "read_only": False,
     "parameters": {"type": "object", "properties": {"reminder_id": {"type": "string", "format": "uuid"}},
                    "required": ["reminder_id"], "additionalProperties": False}},
    {"name": "external_calendar_list_events", "description": "Прочитать события настроенного внешнего ICS-календаря", "read_only": True,
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
]


class Participant4Tools:
    def __init__(self, base_url: str, service_key: str):
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"),
            headers={"Authorization": "Bearer " + service_key}, timeout=30)

    async def close(self):
        await self.client.aclose()

    async def execute(self, name: str, arguments: dict, *, user_id: str):
        try:
            base = f"/internal/v1/users/{UUID(user_id)}"
            if "user_id" in arguments:
                raise ValueError("user_id is task context, not an LLM argument")
            if name == "reminders_create":
                method, path, body = "POST", base + "/reminders", arguments
            elif name == "reminders_list" and not arguments:
                method, path, body = "GET", base + "/reminders", None
            elif name == "reminders_cancel" and set(arguments) == {"reminder_id"}:
                method, path, body = "DELETE", base + f"/reminders/{UUID(arguments['reminder_id'])}", None
            elif name == "external_calendar_list_events" and not arguments:
                method, path, body = "GET", base + "/external-calendar/events", None
            else:
                raise ValueError("Unknown tool or invalid arguments")
            response = await self.client.request(method, path, json=body)
            data = response.json()
            if response.is_error:
                return {"ok": False, "content": data.get("error", {}).get("message", "Ошибка сервиса интеграций"),
                        "error_code": data.get("error", {}).get("code", "integration_error")}
            return {"ok": True, "content": json.dumps(data, ensure_ascii=False)}
        except (ValueError, KeyError, TypeError):
            return {"ok": False, "content": "Некорректные аргументы инструмента", "error_code": "invalid_args"}
        except httpx.HTTPError:
            return {"ok": False, "content": "Сервис интеграций временно недоступен", "error_code": "integration_unavailable"}


def register_application_tools(registry, sessions, settings):
    """Register in the executing process, including a worker without FastAPI."""
    from fastapi import HTTPException
    from pydantic import ValidationError

    from agent_core.contracts import ErrorInfo, ToolDefinition, ToolResult
    from api import user_services
    from api.db import User
    from api.schemas import ReminderInput

    def handler(name):
        async def execute(arguments, context):
            context.check_cancelled()
            with sessions() as db:
                if db.get(User, context.user_id) is None:
                    return ToolResult(error=ErrorInfo("not_found", "Пользователь не найден"))
            try:
                if name == "reminders_create":
                    data = user_services.create_reminder(sessions, context.user_id,
                        ReminderInput.model_validate(arguments))
                elif name == "reminders_list":
                    data = user_services.list_reminders(sessions, context.user_id)
                elif name == "reminders_cancel":
                    data = user_services.cancel_reminder(sessions, context.user_id,
                        UUID(arguments["reminder_id"]))
                else:
                    data = await user_services.external_calendar_events(settings)
                return ToolResult(data=data)
            except HTTPException as exc:
                return ToolResult(error=ErrorInfo(exc.detail["code"], exc.detail["message"]))
            except (ValidationError, ValueError):
                return ToolResult(error=ErrorInfo("invalid_args", "Проверьте параметры инструмента"))
        return execute

    for tool in TOOLS:
        registry.register(ToolDefinition(tool["name"], tool["description"], tool["parameters"], handler(tool["name"])))
