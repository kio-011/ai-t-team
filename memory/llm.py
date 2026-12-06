"""Контракт LLM-клиента и reference-адаптер LiteLLM.

В общем проекте владелец LLM-клиента - участник 1. Модулю памяти нужны только
две операции: embed(texts) и complete(messages) через единый LiteLLM-шлюз.
Поэтому здесь зафиксирован протокол, а LiteLLMHttpClient - рабочий адаптер для
автономной разработки и тестов интеграции. Прямых вызовов Ollama/OpenAI нет.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from memory.schemas import CallContext
from memory.tokens import DEFAULT_TOKEN_COUNTER, TokenCounter
from observability.tracing import current_trace_id
from observability.usage import LLMUsage, UsageRecorder, safe_record


class LLMFailure(Exception):
    code = "llm_error"

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMTimeout(LLMFailure):
    code = "timeout"


class LLMRateLimit(LLMFailure):
    code = "rate_limit"


class LLMConnectionError(LLMFailure):
    code = "connection_error"


class LLMInvalidResponse(LLMFailure):
    code = "invalid_response"


class LLMTokenLimitExceeded(LLMFailure):
    code = "token_limit_exceeded"


class LLMCancelled(LLMFailure):
    code = "cancelled"


@dataclass(frozen=True, slots=True)
class ModelConfig:
    chat_model: str
    embedding_model: str
    embedding_dim: int
    context_window: int
    max_output_tokens: int


@dataclass(slots=True)
class LLMResponse:
    content: str
    model: str
    usage: LLMUsage | None = None
    finish_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class EmbeddingClient(Protocol):
    async def embed(
        self,
        texts: list[str],
        *,
        model: str | None = None,
        context: CallContext | None = None,
    ) -> list[list[float]]: ...


class LLMClient(EmbeddingClient, Protocol):
    model_config: ModelConfig

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        context: CallContext | None = None,
    ) -> LLMResponse: ...

    def count_tokens(self, messages: list[dict[str, Any]]) -> int: ...


class LiteLLMHttpClient:
    """HTTP-клиент LiteLLM Proxy (OpenAI-совместимый API)."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        model_config: ModelConfig,
        recorder: UsageRecorder | None = None,
        token_counter: TokenCounter | None = None,
        timeout: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_config = model_config
        self.recorder = recorder
        self.token_counter = token_counter or DEFAULT_TOKEN_COUNTER
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _url(self, path: str) -> str:
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}{path}"
        return f"{self.base_url}/v1{path}"

    @property
    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def embed(
        self,
        texts: list[str],
        *,
        model: str | None = None,
        context: CallContext | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        model_name = model or self.model_config.embedding_model
        payload = {"model": model_name, "input": texts}
        started = time.perf_counter()
        try:
            response = await self._client.post(
                self._url("/embeddings"), json=payload, headers=self._headers
            )
            self._raise_for_status(response)
            body = self._json(response)
        except LLMFailure as exc:
            await self._record_error(model_name, started, exc, context, len(texts))
            raise
        except httpx.HTTPError as exc:
            failure = _translate_httpx(exc)
            await self._record_error(model_name, started, failure, context, len(texts))
            raise failure from exc

        data = body.get("data") or []
        vectors: list[list[float] | None] = [None] * len(texts)
        for item in data:
            index = int(item.get("index", 0))
            if 0 <= index < len(texts):
                vectors[index] = [float(x) for x in item.get("embedding", [])]
        if any(vector is None for vector in vectors):
            exc = LLMInvalidResponse("LiteLLM вернул неполный список embeddings")
            await self._record_error(model_name, started, exc, context, len(texts))
            raise exc
        for vector in vectors:
            if len(vector or []) != self.model_config.embedding_dim:
                exc = LLMInvalidResponse(
                    "Размерность embedding не совпадает с настройкой: "
                    f"{len(vector or [])} != {self.model_config.embedding_dim}"
                )
                await self._record_error(model_name, started, exc, context, len(texts))
                raise exc

        usage_body = body.get("usage") or {}
        tokens = int(usage_body.get("total_tokens") or usage_body.get("prompt_tokens") or 0)
        usage = LLMUsage(
            model=model_name,
            prompt_tokens=tokens,
            completion_tokens=0,
            total_tokens=tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
            **self._context_fields(context),
        )
        await safe_record(self.recorder, usage)
        return [vector or [] for vector in vectors]

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        context: CallContext | None = None,
    ) -> LLMResponse:
        model_name = model or self.model_config.chat_model
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        started = time.perf_counter()
        try:
            response = await self._client.post(
                self._url("/chat/completions"), json=payload, headers=self._headers
            )
            self._raise_for_status(response)
            body = self._json(response)
        except LLMFailure as exc:
            await self._record_error(model_name, started, exc, context, 0)
            raise
        except httpx.HTTPError as exc:
            failure = _translate_httpx(exc)
            await self._record_error(model_name, started, failure, context, 0)
            raise failure from exc

        choices = body.get("choices") or []
        if not choices:
            exc = LLMInvalidResponse("LiteLLM не вернул choices")
            await self._record_error(model_name, started, exc, context, 0)
            raise exc
        message = choices[0].get("message") or {}
        content = message.get("content")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            content = str(content)

        usage_body = body.get("usage") or {}
        prompt_tokens = int(usage_body.get("prompt_tokens") or 0)
        completion_tokens = int(usage_body.get("completion_tokens") or 0)
        total_tokens = int(
            usage_body.get("total_tokens") or prompt_tokens + completion_tokens
        )
        cost = self._extract_cost(response, body)
        usage = LLMUsage(
            model=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost_usd=cost,
            latency_ms=int((time.perf_counter() - started) * 1000),
            metadata={"finish_reason": choices[0].get("finish_reason")},
            **self._context_fields(context),
        )
        await safe_record(self.recorder, usage)
        return LLMResponse(
            content=content,
            model=body.get("model") or model_name,
            usage=usage,
            finish_reason=choices[0].get("finish_reason"),
            raw=body,
        )

    def count_tokens(self, messages: list[dict[str, Any]]) -> int:
        return self.token_counter.count_messages(messages)

    # ------------------------------------------------------------------ utils

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMInvalidResponse("LiteLLM вернул не-JSON ответ") from exc
        if not isinstance(data, dict):
            raise LLMInvalidResponse("LiteLLM вернул неожиданную структуру JSON")
        return data

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        text = response.text[:500]
        lower = text.lower()
        if response.status_code == 429:
            raise LLMRateLimit(f"LiteLLM rate limit: {text}", status_code=429)
        if response.status_code == 408:
            raise LLMTimeout(f"LiteLLM timeout: {text}", status_code=408)
        if "context" in lower or ("token" in lower and "limit" in lower):
            raise LLMTokenLimitExceeded(
                f"Превышен лимит контекста/токенов: {text}",
                status_code=response.status_code,
            )
        if response.status_code >= 500:
            raise LLMConnectionError(
                f"Ошибка LiteLLM {response.status_code}: {text}",
                status_code=response.status_code,
            )
        raise LLMFailure(
            f"Ошибка LiteLLM {response.status_code}: {text}",
            status_code=response.status_code,
        )

    @staticmethod
    def _extract_cost(response: httpx.Response, body: dict[str, Any]) -> float:
        candidates: list[Any] = [
            response.headers.get("x-litellm-response-cost"),
            (body.get("usage") or {}).get("cost"),
            body.get("response_cost"),
        ]
        for value in candidates:
            if value is None:
                continue
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
        return 0.0

    @staticmethod
    def _context_fields(context: CallContext | None) -> dict[str, Any]:
        if context is None:
            return {"trace_id": current_trace_id()}
        return {
            "user_id": context.user_id,
            "conversation_id": context.conversation_id,
            "task_id": context.task_id,
            "trace_id": context.trace_id or current_trace_id(),
        }

    async def _record_error(
        self,
        model: str,
        started: float,
        exc: LLMFailure,
        context: CallContext | None,
        prompt_tokens: int,
    ) -> None:
        usage = LLMUsage(
            model=model,
            prompt_tokens=prompt_tokens,
            total_tokens=prompt_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
            status="error",
            error_code=exc.code,
            metadata={"error": str(exc)[:500]},
            **self._context_fields(context),
        )
        await safe_record(self.recorder, usage)


def build_client_from_settings(settings: Any, recorder: UsageRecorder | None = None) -> LiteLLMHttpClient:
    """Удобная сборка reference-клиента из memory.config.Settings."""
    return LiteLLMHttpClient(
        settings.litellm_base_url,
        api_key=settings.litellm_api_key,
        model_config=ModelConfig(
            chat_model=settings.llm_model,
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            context_window=settings.context_window,
            max_output_tokens=settings.max_output_tokens,
        ),
        recorder=recorder,
        timeout=settings.llm_timeout_seconds,
    )


# httpx-исключения не должны утекать наружу в виде разных типов.
def _translate_httpx(exc: Exception) -> LLMFailure:
    if isinstance(exc, httpx.TimeoutException):
        return LLMTimeout("Таймаут запроса к LiteLLM")
    if isinstance(exc, httpx.ConnectError):
        return LLMConnectionError("Не удалось подключиться к LiteLLM")
    return LLMConnectionError(f"Сетевая ошибка LiteLLM: {exc}")
