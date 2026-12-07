"""User integrations shared by HTTP routes and the standalone agent worker."""
from datetime import UTC, datetime

import httpx
from icalendar import Calendar
from sqlalchemy import select

from .db import Reminder, now, uid
from .security import fail


def reminder_data(record):
    return {"id": record.id, "text": record.text,
            "due_at": datetime.fromtimestamp(record.due_at, UTC).isoformat(),
            "timezone": record.timezone, "recurrence": record.recurrence, "status": record.status}


def list_reminders(sessions, user_id):
    with sessions() as db:
        return [reminder_data(r) for r in db.scalars(select(Reminder)
            .where(Reminder.user_id == user_id).order_by(Reminder.due_at))]


def create_reminder(sessions, user_id, payload):
    if payload.due_at.timestamp() <= now():
        fail(422, "past_reminder", "Время напоминания должно быть в будущем")
    with sessions.begin() as db:
        record = Reminder(id=uid(), user_id=user_id, text=payload.text,
            due_at=int(payload.due_at.timestamp()), timezone=payload.timezone,
            recurrence=payload.recurrence, status="active")
        db.add(record)
        return reminder_data(record)


def cancel_reminder(sessions, user_id, reminder_id):
    with sessions.begin() as db:
        record = db.get(Reminder, str(reminder_id))
        if not record or record.user_id != user_id:
            fail(404, "not_found", "Напоминание не найдено")
        record.status = "cancelled"
    return {"ok": True}


async def external_calendar_events(settings):
    if not settings.external_calendar_url:
        fail(503, "calendar_not_configured", "Внешний календарь ещё не настроен")
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            async with client.stream("GET", settings.external_calendar_url) as response:
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 2 * 1024 * 1024:
                        fail(502, "calendar_too_large", "Слишком большой ответ календаря")
        calendar = Calendar.from_ical(bytes(content))
        events = []
        for event in calendar.walk("VEVENT")[:500]:
            start, end = event.decoded("DTSTART", None), event.decoded("DTEND", None)
            events.append({"id": str(event.get("UID", "")), "title": str(event.get("SUMMARY", "")),
                "starts_at": start.isoformat() if start else None,
                "ends_at": end.isoformat() if end else None,
                "recurrence": str(event.get("RRULE", "")), "location": str(event.get("LOCATION", ""))})
        return {"events": events, "updated_at": now()}
    except (httpx.HTTPError, ValueError):
        fail(502, "external_calendar_unavailable", "Не удалось прочитать внешний календарь")
