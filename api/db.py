from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def now() -> int:
    return int(datetime.now(UTC).timestamp())


def uid() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "interface_users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(80), default="Europe/Moscow")


class Session(Base):
    __tablename__ = "interface_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"))
    kind: Mapped[str] = mapped_column(String(12))
    expires: Mapped[int] = mapped_column(Integer)


class PairCode(Base):
    __tablename__ = "interface_pair_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"))
    expires: Mapped[int] = mapped_column(Integer)


class OAuthState(Base):
    __tablename__ = "interface_oauth_states"
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"))
    session_hash: Mapped[str] = mapped_column(String(64))
    verifier: Mapped[str] = mapped_column(Text)
    expires: Mapped[int] = mapped_column(Integer)


class Connection(Base):
    __tablename__ = "interface_calendar_connections"
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"), primary_key=True)
    credentials: Mapped[str] = mapped_column(Text)


class GithubConnection(Base):
    """Личный токен GitHub пользователя: login открыт (для показа), токен зашифрован."""

    __tablename__ = "interface_github_connections"
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"), primary_key=True)
    login: Mapped[str] = mapped_column(String(80))
    credentials: Mapped[str] = mapped_column(Text)


class Reminder(Base):
    __tablename__ = "interface_reminders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    due_at: Mapped[int] = mapped_column(Integer, index=True)
    timezone: Mapped[str] = mapped_column(String(80))
    recurrence: Mapped[str] = mapped_column(String(12), default="none")
    status: Mapped[str] = mapped_column(String(12), default="active")


class Notification(Base):
    __tablename__ = "interface_notifications"
    __table_args__ = (UniqueConstraint("reminder_id", "due_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("interface_users.id"), index=True)
    reminder_id: Mapped[str] = mapped_column(ForeignKey("interface_reminders.id"))
    text: Mapped[str] = mapped_column(Text)
    due_at: Mapped[int] = mapped_column(Integer)


class DevRecord(Base):
    """Only used by the local development gateway, never by production integration."""
    __tablename__ = "interface_dev_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    parent: Mapped[str | None] = mapped_column(String(36), nullable=True)
    data: Mapped[str] = mapped_column(Text)
    created: Mapped[int] = mapped_column(Integer, default=now)


def database(url: str):
    engine = create_engine(url, **({"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}))
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def sqlite_settings(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=10000")
    return engine, sessionmaker(engine, expire_on_commit=False)
