from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=128)

    @field_validator("username")
    @classmethod
    def normalize(cls, value):
        return value.lower()


class ConversationInput(BaseModel):
    title: str = Field(default="Новый чат", min_length=1, max_length=120)

    @field_validator("title")
    @classmethod
    def nonempty_title(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Название чата пустое")
        return value


class ConversationRenameInput(ConversationInput):
    title: str = Field(min_length=1, max_length=120)


class ConversationPinInput(BaseModel):
    pinned: bool


class MessageInput(BaseModel):
    message: str = Field(min_length=1, max_length=32000)

    @field_validator("message")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Сообщение пустое")
        return value


class PairInput(BaseModel):
    code: str = Field(min_length=20, max_length=128)


class TimezoneInput(BaseModel):
    timezone: str = Field(max_length=80)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Неизвестный часовой пояс IANA") from None
        return value


class ReminderInput(TimezoneInput):
    text: str = Field(min_length=1, max_length=2000)
    due_at: datetime
    recurrence: Literal["none", "daily", "weekly"] = "none"

    @field_validator("due_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Укажите время с часовым поясом")
        return value
