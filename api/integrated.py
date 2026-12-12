"""Application gateway joining the web API to P1 Agent and P3 Memory/Runtime."""
import asyncio
import json
import logging
import os
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, inspect, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from agent_core.agent import Agent
from agent_core.contracts import AgentRequest, ToolDefinition, ToolResult
from agent_core.github import github_mcp_client, register_github_tools
from agent_core.litellm import LiteLLMClient, LiteLLMConfig
from agent_core.mcp import MCPError
from agent_core.tools import ToolExecutor, ToolRegistry
from integrations.agent_bridge import (
    AgentContext,
    AgentMemory,
    MemoryLLM,
    RecordedLLM,
    active_context,
    active_input,
    call_context,
)
from integrations.participant4_tools import register_application_tools
from integrations.sandbox_tools import SandboxInstructionLoader, register_sandbox_tools
from integrations.web_search import register_web_search
from memory.config import Settings as MemorySettings
from memory.service import MemoryService
from observability.tracing import mark_span_error, set_span_attributes, span_from_traceparent
from observability.usage import DbUsageRecorder
from runtime.errors import RuntimeFailure
from runtime.service import RuntimeService
from storage.database import Database
from storage.models import MessageRow

from .db import DevRecord, GithubConnection, User
from .security import fail
from .shared import Conversation, SharedUser, Task, upgrade_dev_attachments, utcnow

log = logging.getLogger("nemo")


def env_int(name, default, low, high):
    """Целое из переменной окружения в пределах [low, high]; при ошибке значение по умолчанию."""
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return default
    return min(max(value, low), high)


def agent_max_iterations():
    """Сколько обращений к модели допускается в одной задаче (NEMO_AGENT_MAX_ITERATIONS)."""
    return env_int("NEMO_AGENT_MAX_ITERATIONS", 24, 1, 100)


def task_timeout_seconds():
    """Общий предел времени одной задачи (NEMO_TASK_TIMEOUT_SECONDS)."""
    return env_int("NEMO_TASK_TIMEOUT_SECONDS", 600, 30, 3600)


def aware(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def async_url(url):
    if url.startswith("sqlite://"):
        return url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return url.replace(prefix, "postgresql+asyncpg://", 1)
    return url


class IntegratedGateway:
    execution = "integrated"
    def __init__(self, settings, sessions, *, llm=None, memory_settings=None, http_client=None):
        self.settings, self.auth_sessions = settings, sessions
        self.memory_settings = memory_settings or MemorySettings(database_url=async_url(settings.database_url))
        self.db = Database(async_url(settings.database_url))
        self.http = http_client or httpx.AsyncClient()
        if llm is None:
            config = LiteLLMConfig(base_url=settings.llm_url, chat_model=settings.llm_model,
                embedding_model=settings.embedding_model or None, api_key=settings.llm_key or None,
                timeout=60, max_retries=1)
            llm = LiteLLMClient(self.http, config)
        self.llm = RecordedLLM(llm, DbUsageRecorder(self.db.session_factory))
        memory_llm = MemoryLLM(self.llm, self.memory_settings,
                               embeddings_enabled=bool(settings.embedding_model))
        self.memory = MemoryService.create(self.memory_settings, llm=memory_llm, database=self.db)
        if not settings.embedding_model:
            self.memory.long_term.embedder = None
        self.runtime = RuntimeService.create(self.db.session_factory, self.memory_settings)
        self.registry = ToolRegistry()
        if settings.role != "web":
            register_application_tools(self.registry, sessions, settings)
            register_web_search(self.registry, self.http)
        self.registry.register(ToolDefinition("memory_remember", "Сохранить факт по просьбе пользователя",
            {"type": "object", "properties": {"content": {"type": "string", "minLength": 1, "maxLength": 4000}},
             "required": ["content"], "additionalProperties": False}, self._remember))
        self.github = None
        self.github_error = None
        self.github_retry = None
        self.github_retry_interval = 60.0
        self.instructions = SandboxInstructionLoader(self.runtime)
        self.agent = self._build_agent(self.registry)
        self.worker_id = str(uuid4())
        self.running = {}
        self.worker = None
        self.janitor = None
        self.backfill = None
        self.janitor_interval = 300.0
        self.stop = asyncio.Event()

    def _build_agent(self, registry):
        return Agent(self.llm, ToolExecutor(registry), memory=AgentMemory(self.memory),
                     context_manager=AgentContext(self.memory, on_compacted=self.instructions.on_compacted),
                     instructions=self.instructions, max_iterations=agent_max_iterations())

    async def _user_github_token(self, user_id):
        """Личный токен GitHub пользователя из БД (расшифрованный) или None."""
        if not self.settings.encryption_key:
            return None

        def read():
            with self.auth_sessions() as db:
                record = db.get(GithubConnection, user_id)
                return record.credentials if record else None

        encrypted = await asyncio.to_thread(read)
        if not encrypted:
            return None
        try:
            data = Fernet(self.settings.encryption_key.encode()).decrypt(encrypted.encode())
            return json.loads(data)["token"]
        except (InvalidToken, ValueError, KeyError, TypeError):
            log.warning("Токен GitHub пользователя не расшифрован: проверьте NEMO_ENCRYPTION_KEY")
            return None

    async def _agent_for(self, user_id):
        """Агент задачи. Если у пользователя есть свой токен GitHub, инструменты GitHub
        создаются под него и действуют только в этой задаче; общие (глобальные) убираются,
        чтобы чужой токен не использовался вместо личного. Возвращает (агент, MCP-клиент)."""
        token = await self._user_github_token(user_id)
        if not token:
            return self.agent, None
        registry = ToolRegistry()
        registry.register_many(d for d in self.registry.definitions() if not d.name.startswith("github__"))
        client = github_mcp_client(self.http, token=token)
        try:
            await register_github_tools(client, registry)
        except asyncio.CancelledError:
            await self._close_mcp(client)
            raise
        except (MCPError, httpx.HTTPError, ValueError) as exc:
            log.warning("GitHub пользователя недоступен (%s): задача продолжится без него",
                        exc.info.code if isinstance(exc, MCPError) else "github_unavailable")
            await self._close_mcp(client)
            client = None
        return self._build_agent(registry), client

    async def start(self):
        role = self.settings.role
        if self.settings.dev_mode:
            await self.db.create_all()
            async with self.db.engine.begin() as connection:
                await connection.run_sync(upgrade_dev_attachments)
        if role != "worker":
            await self.import_legacy()
        if role == "web":
            # Веб-часть только пишет задачи в БД и читает результаты: Docker, агента и
            # очередь запускает worker (отдельный контейнер с доступом к Docker).
            return
        if os.getenv("GITHUB_MCP_TOKEN", "").strip():
            if not await self._connect_github():
                self.github_retry = asyncio.create_task(self._retry_github(), name="nemo-github-reconnect")
        if await self.runtime.sandbox.health():
            register_sandbox_tools(self.registry, self.runtime, loader=self.instructions)
            self.janitor = asyncio.create_task(self._janitor(), name="nemo-sandbox-janitor")
        else:
            self.instructions.enabled = False
            log.warning("Песочница недоступна: файловые инструменты и shell отключены")
        if self.memory.long_term.embedder is not None:
            self.backfill = asyncio.create_task(self._backfill_embeddings(), name="nemo-embedding-backfill")
        self.worker = asyncio.create_task(self._worker(), name="nemo-worker")

    async def _close_mcp(self, client):
        try:
            await asyncio.wait_for(client.aclose(), timeout=3)
        except Exception as exc:
            # Session termination can also be denied by the remote server.
            log.warning("Не удалось закрыть сессию GitHub MCP: %s", type(exc).__name__)

    async def _connect_github(self):
        client = github_mcp_client(self.http)
        try:
            names = await register_github_tools(client, self.registry)
        except asyncio.CancelledError:
            await self._close_mcp(client)
            raise
        except (MCPError, httpx.HTTPError, ValueError) as exc:
            self.github_error = exc.info.code if isinstance(exc, MCPError) else "github_unavailable"
            await self._close_mcp(client)
            log.warning("GitHub MCP не подключён (%s). Nemo продолжает работу; повтор через %s сек.",
                self.github_error, self.github_retry_interval)
            return False
        self.github, self.github_error = client, None
        log.info("GitHub MCP подключён: %s инструментов", len(names))
        return True

    async def _retry_github(self):
        while not self.stop.is_set():
            await asyncio.sleep(self.github_retry_interval)
            if await self._connect_github():
                return

    async def _backfill_embeddings(self):
        """Один раз при старте: векторы для записей памяти, созданных до включения эмбеддингов."""
        try:
            done = await self.memory.long_term.backfill_embeddings()
            if done:
                log.info("Векторы посчитаны для записей памяти: %s", done)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Не удалось досчитать векторы памяти: %s", type(exc).__name__)

    async def _janitor(self):
        """Останавливает контейнеры, в которых давно нет работы (иначе они копятся)."""
        while not self.stop.is_set():
            await asyncio.sleep(self.janitor_interval)
            try:
                removed = await self.runtime.cleanup_idle_sandboxes()
                if removed:
                    log.info("Удалено простаивающих песочниц: %s", removed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Очистка песочниц не удалась: %s", type(exc).__name__)

    async def _remember(self, arguments, context):
        context.check_cancelled()
        fact = await self.memory.long_term.add(user_id=context.user_id, content=arguments["content"],
                                               context=call_context(context))
        return ToolResult(data={"id": fact.id, "content": fact.content})

    async def close(self):
        self.stop.set()
        for background in (self.github_retry, self.janitor, self.backfill, self.worker):
            if background:
                if background is self.worker and not background.done():
                    # Let a polling DB transaction finish before cancelling the worker.
                    with suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(background), timeout=1)
                background.cancel()
                with suppress(asyncio.CancelledError):
                    await background
        for _, signal in self.running.values():
            signal.set()
        jobs = [job for job, _ in self.running.values()]
        if jobs:
            _, pending = await asyncio.wait(jobs, timeout=5)
            for job in pending:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        if self.github:
            await self._close_mcp(self.github)
            self.github = None
        try:
            await self.runtime.sandbox.close()
        finally:
            try:
                await self.http.aclose()
            finally:
                await self.memory.close()

    @staticmethod
    def chat_data(row):
        return {"id": str(row.id), "title": row.title, "created_at": aware(row.created_at).isoformat(),
                "pinned": row.pinned, "pinned_at": int(aware(row.pinned_at).timestamp()) if row.pinned_at else None}

    @staticmethod
    def task_data(row):
        return {"task_id": str(row.id), "conversation_id": str(row.conversation_id),
                "status": row.status, "result": row.content, "error": row.error,
                "source": row.source, "execution_available": True}

    async def _provision(self, user_id):
        async with self.db.session() as db:
            insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
            await db.execute(insert(SharedUser).values(id=UUID(user_id)).on_conflict_do_nothing())

    async def _chat(self, db, chat_id, user_id):
        row = await db.get(Conversation, UUID(chat_id))
        if not row or str(row.user_id) != user_id or row.deleted_at:
            fail(404, "not_found", "Чат не найден")
        return row

    async def _task(self, db, task_id, user_id):
        row = await db.get(Task, UUID(task_id))
        if not row or str(row.user_id) != user_id:
            fail(404, "not_found", "Задача не найдена")
        await self._chat(db, str(row.conversation_id), user_id)
        return row

    async def call(self, method, path, user_id, payload=None, upload=None, request_id="", traceparent=""):
        await self._provision(user_id)
        payload = payload or {}
        parts = path.strip("/").split("/")
        async with self.db.session() as db:
            if parts == ["conversations"]:
                if method == "POST":
                    row = Conversation(id=uuid4(), user_id=UUID(user_id), title=payload["title"],
                                       created_at=utcnow(), pinned=False)
                    db.add(row)
                    return self.chat_data(row)
                rows = (await db.scalars(select(Conversation).where(Conversation.user_id == UUID(user_id),
                    Conversation.deleted_at.is_(None)).order_by(Conversation.created_at, Conversation.id))).all()
                activity = {}
                for model in (MessageRow, Task):
                    query = select(model.conversation_id, func.max(model.created_at)).where(
                        model.user_id == UUID(user_id)).group_by(model.conversation_id)
                    for chat_id, timestamp in await db.execute(query):
                        if timestamp:
                            activity[chat_id] = max(activity.get(chat_id, aware(timestamp)), aware(timestamp))
                result = [{**self.chat_data(row), "last_message_at":
                    max(aware(row.created_at), activity.get(row.id, aware(row.created_at))).isoformat()} for row in rows]
                return sorted(result, key=lambda chat: chat["last_message_at"])
            if parts[0] == "conversations" and len(parts) >= 2:
                chat = await self._chat(db, parts[1], user_id)
                if len(parts) == 2 and method == "PATCH":
                    chat.title = payload["title"]
                    return self.chat_data(chat)
                if len(parts) == 2 and method == "DELETE":
                    chat.deleted_at = utcnow()
                    await db.execute(update(Task).where(Task.conversation_id == chat.id,
                        Task.status.in_(("queued", "running"))).values(status="cancelled", cancel_requested=True))
                    return {"ok": True}
                if len(parts) == 3 and parts[2] == "pin":
                    if payload["pinned"] and not chat.pinned:
                        chat.pinned_at = utcnow()
                    elif not payload["pinned"]:
                        chat.pinned_at = None
                    chat.pinned = payload["pinned"]
                    return self.chat_data(chat)
                if len(parts) == 3 and parts[2] == "messages":
                    if method == "GET":
                        return await self._messages(db, chat)
                    files = {str(file.id): file for file in await self.runtime.list_files(user_id=user_id)} if payload.get("file_ids") else {}
                    attachments = []
                    for file_id in dict.fromkeys(map(str, payload.get("file_ids", []))):
                        file = files.get(file_id)
                        if not file:
                            fail(404, "file_not_found", "Прикреплённый файл не найден")
                        attachments.append({"id": str(file.id), "name": file.path, "size": file.size_bytes})
                    task = Task(id=uuid4(), user_id=UUID(user_id), conversation_id=chat.id,
                        message=payload["message"], source=payload.get("source", "web"), status="queued",
                        created_at=utcnow(), traceparent=traceparent, request_id=request_id, attachments=attachments)
                    db.add(task)
                    return self.task_data(task)
            if parts[0] == "tasks" and len(parts) in (2, 3):
                task = await self._task(db, parts[1], user_id)
                if len(parts) == 3 and parts[2] == "cancel" and task.status in ("queued", "running"):
                    task.status, task.cancel_requested = "cancelled", True
                    if str(task.id) in self.running:
                        self.running[str(task.id)][1].set()
                return self.task_data(task)
            if parts == ["files"]:
                try:
                    if method == "GET":
                        files = await self.runtime.list_files(user_id=user_id)
                        return [{"id": f.id, "name": f.path, "size": f.size_bytes} for f in files]
                    name, content = upload
                    file = await self.runtime.upload_file(user_id=user_id, path=name, data=content)
                    return {"id": file.id, "name": file.path, "size": file.size_bytes}
                except RuntimeFailure as exc:
                    fail(400, getattr(exc, "code", "file_error"), "Не удалось выполнить операцию с файлом")
        fail(404, "not_found", "Операция не найдена")

    async def _messages(self, db, chat):
        messages = await self.memory.short_term.get_messages(str(chat.id), limit=500)
        result = [{"id": m.id, "role": m.role, "content": m.metadata.get("user_content", m.content),
                   "attachments": m.metadata.get("attachments", []),
                   "task_id": m.task_id, "created_at": aware(m.created_at).isoformat(),
                   "tool_calls": [c.to_openai() for c in m.tool_calls],
                   "tool_call_id": m.tool_call_id} for m in messages]
        # Pending requests are durable queue entries. Agent writes real history through P3.
        represented = {m.task_id for m in messages if m.role == "user"}
        tasks = (await db.scalars(select(Task).where(Task.conversation_id == chat.id)
                                 .order_by(Task.created_at).limit(500))).all()
        for task in tasks:
            if str(task.id) not in represented:
                result.append({"id": str(uuid5(task.id, "queued-user")), "role": "user",
                    "content": task.message, "task_id": str(task.id),
                    "attachments": task.attachments or [],
                    "created_at": aware(task.created_at).isoformat()})
        return sorted(result, key=lambda message: message["created_at"])

    async def _worker(self):
        while not self.stop.is_set():
            try:
                for tid, (job, _) in list(self.running.items()):
                    if job.done():
                        if not job.cancelled() and job.exception():
                            log.error("Worker task failed: %s", type(job.exception()).__name__)
                        del self.running[tid]
                async with self.db.session() as db:
                    await db.execute(update(Task).where(Task.status == "running", Task.lease_until < utcnow())
                        .values(status="failed", error="Worker был остановлен. Повторите запрос.", finished_at=utcnow()))
                    candidates = (await db.scalars(select(Task.id).where(Task.status == "queued")
                        .order_by(Task.created_at, Task.id).limit(20))).all()
                for task_id in candidates:
                    if len(self.running) >= 2:
                        break
                    async with self.db.session() as db:
                        claimed = await db.execute(update(Task).where(Task.id == task_id, Task.status == "queued")
                            .values(status="running", worker_id=self.worker_id,
                                    lease_until=utcnow() + timedelta(seconds=60)))
                        if not claimed.rowcount:
                            continue
                        task = await db.get(Task, task_id)
                    slot = await self.runtime.acquire_user_slot(str(task.user_id), str(task_id), ttl_seconds=60)
                    if slot is None:
                        async with self.db.session() as db:
                            await db.execute(update(Task).where(Task.id == task_id, Task.worker_id == self.worker_id,
                                Task.status == "running").values(status="queued", worker_id=None, lease_until=None))
                        continue
                    async with self.db.session() as db:
                        await db.execute(update(Task).where(Task.id == task_id, Task.worker_id == self.worker_id,
                            Task.status == "running").values(attempt_count=Task.attempt_count + 1))
                    signal = asyncio.Event()
                    job = asyncio.create_task(self._run(task, signal), name="agent-" + str(task_id))
                    self.running[str(task_id)] = (job, signal)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Worker polling failed: %s", type(exc).__name__)
            await asyncio.sleep(.3)

    async def _monitor(self, task, signal):
        while True:
            await asyncio.sleep(.25)
            async with self.db.session() as db:
                current = await db.get(Task, task.id)
                if not current or current.cancel_requested or current.status != "running" or current.worker_id != self.worker_id:
                    signal.set()
                    return
                current.lease_until = utcnow() + timedelta(seconds=60)
            # Renew the P3 user lease too, keeping commands isolated across workers.
            slot = await self.runtime.leases.renew(str(task.user_id), str(task.id), ttl_seconds=60)
            if slot is None:
                signal.set()
                return

    async def _run(self, task, signal):
        monitor = asyncio.create_task(self._monitor(task, signal))
        request = AgentRequest(str(task.user_id), str(task.conversation_id), str(task.id),
                               task.message or "Прикреплены файлы.", task.source, workspace_id=str(task.user_id), traceparent=task.traceparent)
        token = active_context.set(request)
        input_token = active_input.set({"attachments": task.attachments or [], "user_content": task.message})
        status, content, error = "failed", None, "Не удалось выполнить задачу"
        github_client = None
        try:
            # Спан task.run продолжает трассу web: родитель берётся из traceparent задачи.
            with span_from_traceparent(
                "task.run", task.traceparent,
                {"task_id": str(task.id), "user_id": str(task.user_id), "source": task.source},
            ) as task_span:
                agent, github_client = await self._agent_for(str(task.user_id))
                set_span_attributes(task_span, personal_github=github_client is not None)
                result = await asyncio.wait_for(
                    agent.run(request, cancel_event=signal), timeout=task_timeout_seconds())
                set_span_attributes(task_span, status=result.status)
                if result.status == "failed":
                    mark_span_error(task_span, result.error.code if result.error else "failed")
            status, content = result.status, result.content
            error = result.error.message if result.error else None
        except asyncio.CancelledError:
            signal.set()
            status, error = "cancelled", None
        except TimeoutError:
            signal.set()
            error = "Превышено время выполнения задачи"
        except Exception as exc:
            log.error("Agent task failed: %s", type(exc).__name__)
        finally:
            if github_client is not None:
                await self._close_mcp(github_client)
            monitor.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await monitor
            if signal.is_set():
                with suppress(Exception):
                    lease = await self.runtime.leases.get(str(task.user_id))
                    if lease and lease.task_id == str(task.id):
                        await self.runtime.cancel(str(task.user_id))
            active_context.reset(token)
            active_input.reset(input_token)
            self.instructions.forget(str(task.id))
            async with self.db.session() as db:
                await db.execute(update(Task).where(Task.id == task.id, Task.worker_id == self.worker_id,
                    Task.status == "running").values(status=status, content=content, error=error,
                        lease_until=None, finished_at=utcnow()))
            await self.runtime.release_user_slot(str(task.user_id), str(task.id))

    async def import_legacy(self):
        """Idempotently preserve existing web/CLI IDs, history and uploaded files."""
        with self.auth_sessions() as db:
            users = [u.id for u in db.scalars(select(User))]
            records = [{"id": r.id, "user": r.user_id, "kind": r.kind, "parent": r.parent,
                        "created": r.created, "data": json.loads(r.data)} for r in db.scalars(select(DevRecord))] if inspect(db.get_bind()).has_table(DevRecord.__tablename__) else []
        for user in users:
            await self._provision(user)
        for kind in ("conversation", "task"):
            async with self.db.session() as db:
                for record in records:
                    if record["kind"] != kind or record["user"] not in users:
                        continue
                    data, record_id = record["data"], UUID(record["id"])
                    if kind == "conversation" and not await db.get(Conversation, record_id):
                        db.add(Conversation(id=record_id, user_id=UUID(record["user"]), title=data["title"],
                            created_at=datetime.fromtimestamp(record["created"], UTC), pinned=data.get("pinned", False),
                            pinned_at=datetime.fromtimestamp(data["pinned_at"], UTC) if data.get("pinned_at") else None,
                            deleted_at=datetime.fromtimestamp(data["deleted_at"], UTC) if data.get("deleted_at") else None))
                    elif kind == "task" and not await db.get(Task, record_id):
                        message = next((m["data"].get("content", "") for m in records if m["kind"] == "message"
                            and m["data"].get("task_id") == str(record_id) and m["data"].get("role") == "user"), "")
                        old_status = data["status"]
                        db.add(Task(id=record_id, user_id=UUID(record["user"]), conversation_id=UUID(data["conversation_id"]),
                            message=message, source=data.get("source", "web"),
                            status="cancelled" if old_status in ("queued", "running") else old_status,
                            content=data.get("result"), error=data.get("error"),
                            created_at=datetime.fromtimestamp(record["created"], UTC)))
        for record in records:
            if record["kind"] == "message" and record["user"] in users:
                data = record["data"]
                if not await self.memory.short_term.get_message(record["id"]):
                    await self.memory.short_term.add_message(message_id=record["id"], user_id=record["user"],
                        conversation_id=record["parent"], task_id=data.get("task_id"), role=data["role"], content=data.get("content"),
                        created_at=datetime.fromtimestamp(data.get("created_at", record["created"]), UTC))
            if record["kind"] == "file" and record["user"] in users and not record["data"].get("imported"):
                data = record["data"]
                source = Path("var/files") / str(UUID(record["user"])) / str(UUID(data["storage_id"]))
                if source.is_file():
                    existing = await self.runtime.list_files(user_id=record["user"])
                    if not any(file.path == data["name"] for file in existing):
                        await self.runtime.upload_file(user_id=record["user"], path=data["name"], data=source.read_bytes())
                    with self.auth_sessions.begin() as db:
                        row = db.get(DevRecord, record["id"])
                        row.data = json.dumps({**data, "imported": True})
