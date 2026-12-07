"""Durable in-app notifications; scheduler does not depend on an open browser."""
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, update

from .db import Notification, Reminder, now


def deliver_due(sessions):
    current = now()
    with sessions.begin() as db:
        due = db.scalars(select(Reminder).where(
            Reminder.status == "active", Reminder.due_at <= current
        ).order_by(Reminder.due_at).limit(100).with_for_update(skip_locked=True)).all()
        for reminder in due:
            old_due = reminder.due_at
            next_due = old_due
            status = "delivered"
            if reminder.recurrence != "none":
                local = datetime.fromtimestamp(old_due, ZoneInfo(reminder.timezone))
                step = timedelta(days=1 if reminder.recurrence == "daily" else 7)
                # Collapse missed recurrences into one notification after downtime.
                days = max(0, (datetime.fromtimestamp(current, local.tzinfo).date() - local.date()).days)
                local += step * max(1, days // step.days)
                while local.timestamp() <= current:
                    local += step
                next_due, status = int(local.timestamp()), "active"
            claimed = db.execute(update(Reminder).where(
                Reminder.id == reminder.id, Reminder.status == "active", Reminder.due_at == old_due
            ).values(due_at=next_due, status=status).execution_options(synchronize_session=False))
            if claimed.rowcount:
                db.add(Notification(user_id=reminder.user_id, reminder_id=reminder.id,
                                    text=reminder.text, due_at=old_due))


async def scheduler(sessions):
    while True:
        try:
            await asyncio.to_thread(deliver_due, sessions)
        except Exception as error:
            logging.getLogger("nemo").error('{"service":"nemo-api","event":"scheduler_error","error_type":"%s"}', type(error).__name__)
        await asyncio.sleep(5)
