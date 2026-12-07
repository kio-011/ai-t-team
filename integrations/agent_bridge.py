"""Adapters for the actual participant 1 and participant 3 protocols."""
import json
import time
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from agent_core.contracts import Message, ToolCall
from agent_core.interfaces import TokenUsage
from memory.llm import LLMResponse, ModelConfig
from memory.schemas import CallContext
from observability.usage import LLMUsage, safe_record
from storage.models import MessageRow

active_context = ContextVar("nemo_active_agent_context", default=None)
active_input = ContextVar("nemo_active_input", default=None)


def core_message(message):
    payload = message.to_openai() if hasattr(message, "to_openai") else message
    calls = tuple(ToolCall(c["id"], c["function"]["name"], c["function"]["arguments"])
                  for c in payload.get("tool_calls", []))
    return Message(payload["role"], payload.get("content"), calls, payload.get("tool_call_id"))


def call_context(context):
    return CallContext(user_id=context.user_id, conversation_id=context.conversation_id,
                       task_id=context.task_id, source=context.source,
                       trace_id=context.traceparent.split("-")[1] if context.traceparent else None)


class RecordedLLM:
    """All requests use P1's gateway client; P3 records usage."""
    def __init__(self, client, recorder):
        self.client, self.recorder = client, recorder

    @property
    def chat_model(self):
        return self.client.chat_model

    async def _request(self, method, *args, **kwargs):
        started = time.monotonic()
        result = None
        error = None
        try:
            result = await getattr(self.client, method)(*args, **kwargs)
            return result
        except BaseException as exc:
            error = getattr(getattr(exc, "info", None), "code", type(exc).__name__)
            raise
        finally:
            ctx = active_context.get()
            usage = getattr(result, "usage", None) or TokenUsage()
            await safe_record(self.recorder, LLMUsage(
                model=getattr(result, "model", self.chat_model),
                prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens, latency_ms=int((time.monotonic() - started) * 1000),
                status="error" if error else "ok", error_code=error,
                user_id=ctx.user_id if ctx else None, conversation_id=ctx.conversation_id if ctx else None,
                task_id=ctx.task_id if ctx else None,
                trace_id=ctx.traceparent.split("-")[1] if ctx and ctx.traceparent else None,
            ))

    async def complete(self, messages, **kwargs):
        return await self._request("complete", messages, **kwargs)

    async def embed(self, inputs, **kwargs):
        return await self._request("embed", inputs, **kwargs)


class MemoryLLM:
    """P3 compaction/embeddings call the same P1 client as the agent."""
    def __init__(self, client, settings, *, embeddings_enabled=True):
        self.client, self.embeddings_enabled = client, embeddings_enabled
        self.model_config = ModelConfig(client.chat_model, settings.embedding_model,
            settings.embedding_dim, settings.context_window, settings.max_output_tokens)

    async def complete(self, messages, *, model=None, max_tokens=None, temperature=0, context=None):
        result = await self.client.complete(tuple(core_message(m) for m in messages),
            traceparent=getattr(active_context.get(), "traceparent", None))
        return LLMResponse(result.message.content or "", result.model)

    async def embed(self, texts, *, model=None, context=None):
        if not self.embeddings_enabled:
            raise RuntimeError("Embedding model is not configured")
        result = await self.client.embed(texts, traceparent=getattr(active_context.get(), "traceparent", None))
        return [list(v) for v in result.vectors]


class AgentMemory:
    def __init__(self, service):
        self.service = service

    async def history(self, context):
        messages = await self.service.short_term.get_messages(context.conversation_id, limit=500)
        return tuple(core_message(m) for m in messages)

    async def recall(self, query, context):
        hits = await self.service.long_term.search(user_id=context.user_id, query=query,
                                                  context=call_context(context))
        return tuple(hit.memory.content for hit in hits)

    async def append(self, context, messages):
        async with self.service.db.session() as session:
            previous = await session.scalar(select(MessageRow.created_at)
                .where(MessageRow.conversation_id == UUID(context.conversation_id))
                .order_by(MessageRow.created_at.desc()).limit(1))
            if previous and previous.tzinfo is None:
                previous = previous.replace(tzinfo=UTC)
            for message in messages:
                context.check_cancelled()
                # Some Windows clocks return the same timestamp for several inserts.
                # P3 sorts on (created_at, UUID), so enforce protocol order explicitly.
                created = max(datetime.now(UTC), previous + timedelta(microseconds=1)) if previous else datetime.now(UTC)
                calls = [{"id": c.id, "type": "function", "function": {
                    "name": c.name, "arguments": c.arguments_json}} for c in message.tool_calls]
                await self.service.short_term.add_message(user_id=context.user_id,
                    conversation_id=context.conversation_id, task_id=context.task_id,
                    role=message.role, content=message.content, tool_calls=calls or None,
                    tool_call_id=message.tool_call_id, session=session, created_at=created,
                    metadata=active_input.get() if message.role == "user" else None)
                previous = created


class AgentContext:
    def __init__(self, service, system_prompt="Ты — Nemo, персональный ассистент. Отвечай на языке пользователя.",
                 on_compacted=None):
        self.service, self.system_prompt, self.on_compacted = service, system_prompt, on_compacted

    async def prepare(self, request, context):
        context.check_cancelled()
        instructions = "\n\n".join((self.system_prompt, *request.instructions,
            *("Сведения из долговременной памяти: " + text for text in request.memories)))
        attached = (active_input.get() or {}).get("attachments", [])
        if attached:
            instructions += "\n\nК текущему сообщению прикреплены файлы. Пути в workspace: " + json.dumps(
                [file["name"] for file in attached], ensure_ascii=False)
        bundle = await self.service.context.build_context(context.conversation_id, system_prompt=instructions)
        if bundle.needs_compaction:
            await self.service.compactor.maybe_compact(context.conversation_id, context=call_context(context))
            context.check_cancelled()
            if self.on_compacted:
                await self.on_compacted(context)
            bundle = await self.service.context.build_context(context.conversation_id, system_prompt=instructions)
        return tuple(core_message(message) for message in bundle.messages)
