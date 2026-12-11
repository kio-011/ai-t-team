"""Асинхронный клиент OpenAI-совместимых эндпоинтов LiteLLM Proxy."""

from __future__ import annotations

import asyncio
import math
import os
from asyncio import sleep
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from observability.tracing import current_traceparent, set_span_attributes, span

from .contracts import JsonObject, Message, ToolCall, ToolDefinition
from .errors import AgentError, AsyncTimeoutError
from .interfaces import Completion, EmbeddingResult, TokenUsage

# datetime.UTC доступен с Python 3.11.
_UTC = timezone.utc  # noqa: UP017
_RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_MAX_RETRY_DELAY = 5.0


class LiteLLMError(AgentError):
    """Ошибка клиента с безопасным сообщением для AgentResult."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(code, message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class LiteLLMConfig:
    base_url: str
    chat_model: str
    embedding_model: str | None = None
    api_key: str | None = field(default=None, repr=False)
    timeout: float = 30.0
    max_retries: int = 1

    def __post_init__(self) -> None:
        try:
            url = httpx.URL(self.base_url)
        except httpx.InvalidURL:
            raise ValueError("Укажите допустимый URL LiteLLM Proxy.") from None
        if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("Укажите URL LiteLLM Proxy без параметров и учётных данных.")
        if not self.chat_model.strip():
            raise ValueError("Укажите алиас в LITELLM_CHAT_MODEL.")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("Тайм-аут LiteLLM должен быть положительным и конечным.")
        if type(self.max_retries) is not int or self.max_retries < 0:
            raise ValueError("Число повторов LiteLLM должно быть неотрицательным целым числом.")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LiteLLMConfig:
        settings = os.environ if env is None else env
        return cls(
            base_url=settings.get("LITELLM_BASE_URL", "http://127.0.0.1:4000/v1"),
            chat_model=settings.get("LITELLM_CHAT_MODEL", "").strip(),
            embedding_model=settings.get("LITELLM_EMBEDDING_MODEL", "").strip() or None,
            api_key=settings.get("LITELLM_API_KEY", "").strip() or None,
            timeout=float(settings.get("LITELLM_TIMEOUT_SECONDS", "30")),
            max_retries=int(settings.get("LITELLM_MAX_RETRIES", "1")),
        )


def _invalid_response(message: str) -> LiteLLMError:
    return LiteLLMError("llm_invalid_response", message)


def _message_payload(message: Message) -> JsonObject:
    payload: JsonObject = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        payload["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        payload["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments_json},
            }
            for call in message.tool_calls
        ]
    return payload


def _assistant_message(raw: object) -> Message:
    if not isinstance(raw, dict) or raw.get("role") != "assistant":
        raise _invalid_response("LiteLLM не вернул сообщение ассистента.")
    content = raw.get("content")
    if content is None and isinstance(raw.get("refusal"), str):
        content = raw["refusal"]
    if content is not None and not isinstance(content, str):
        raise _invalid_response("LiteLLM вернул неподдерживаемый тип текста.")

    entries = raw.get("tool_calls")
    if entries is not None and not isinstance(entries, list):
        raise _invalid_response("LiteLLM вернул некорректный список вызовов инструментов.")

    calls: list[ToolCall] = []
    call_ids: set[str] = set()
    for entry in entries or ():
        if not isinstance(entry, dict) or entry.get("type") != "function":
            raise _invalid_response("LiteLLM вернул вызов инструмента неизвестного типа.")
        call_id = entry.get("id")
        function = entry.get("function")
        if not isinstance(call_id, str) or not call_id or call_id in call_ids:
            raise _invalid_response("LiteLLM вернул пустой или повторяющийся ID вызова.")
        if not isinstance(function, dict):
            raise _invalid_response("LiteLLM вернул некорректное описание вызова функции.")
        name, arguments = function.get("name"), function.get("arguments")
        if not isinstance(name, str) or not name or not isinstance(arguments, str):
            raise _invalid_response("LiteLLM вернул некорректное имя или аргументы функции.")
        calls.append(ToolCall(call_id, name, arguments))
        call_ids.add(call_id)

    if content is None and not calls:
        raise _invalid_response("В ответе LiteLLM отсутствуют текст и вызовы инструментов.")
    return Message("assistant", content, tuple(calls))


def _model_and_usage(
    payload: JsonObject, alias: str,
) -> tuple[str, TokenUsage | None]:
    model = payload.get("model", alias)
    if not isinstance(model, str) or not model:
        raise _invalid_response("LiteLLM вернул некорректное имя модели.")

    usage = payload.get("usage")
    if usage is None:
        return model, None
    if not isinstance(usage, dict):
        raise _invalid_response("LiteLLM вернул некорректные данные об использовании токенов.")

    def token_count(key: str, default: int = 0) -> int:
        value = usage.get(key, default)
        if type(value) is not int or value < 0:
            raise _invalid_response("LiteLLM вернул некорректное число токенов.")
        return value

    prompt = token_count("prompt_tokens")
    completion = token_count("completion_tokens")
    total = token_count("total_tokens", prompt + completion)
    return model, TokenUsage(prompt, completion, total)


def _embeddings(payload: JsonObject, size: int) -> tuple[tuple[float, ...], ...]:
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != size:
        raise _invalid_response("LiteLLM вернул неверное число векторов.")

    vectors: dict[int, tuple[float, ...]] = {}
    for item in data:
        if not isinstance(item, dict):
            raise _invalid_response("LiteLLM вернул некорректную запись embedding.")
        index, values = item.get("index"), item.get("embedding")
        if type(index) is not int or not 0 <= index < size or index in vectors:
            raise _invalid_response("LiteLLM вернул некорректный или повторяющийся индекс вектора.")
        if not isinstance(values, list) or not values:
            raise _invalid_response("LiteLLM вернул пустой или некорректный вектор.")
        if any(type(value) not in (int, float) for value in values):
            raise _invalid_response("В векторах LiteLLM ожидаются только числа.")
        try:
            vector = tuple(float(value) for value in values)
        except OverflowError:
            raise _invalid_response("LiteLLM вернул значение вектора вне диапазона.") from None
        if not all(math.isfinite(value) for value in vector):
            raise _invalid_response("В векторах LiteLLM ожидаются конечные числа.")
        vectors[index] = vector

    if len({len(vector) for vector in vectors.values()}) != 1:
        raise _invalid_response("LiteLLM вернул векторы разной размерности.")
    return tuple(vectors[index] for index in range(size))


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(int(value)))
    except OverflowError:
        return math.inf
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=_UTC)
            return max(0.0, (date - datetime.now(_UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _http_error(response: httpx.Response) -> LiteLLMError:
    status = response.status_code
    try:
        body = response.json()
    except (ValueError, RecursionError):
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    hints = (
        {value for value in (error.get("code"), error.get("type")) if isinstance(value, str)}
        if isinstance(error, dict) else set()
    )

    if status == 402 or hints.intersection({"budget_exceeded", "insufficient_quota"}):
        code, message = "llm_budget", "Исчерпан бюджет LiteLLM или квота провайдера."
    elif hints.intersection({"context_length_exceeded", "context_window_exceeded"}):
        code, message = "context_limit", "Превышен размер контекста модели."
    elif status in (401, 403):
        code, message = "llm_auth", "LiteLLM отклонил ключ или доступ к модели."
    elif status == 429:
        code, message = "llm_rate_limit", "Достигнут лимит запросов LiteLLM."
    elif status in (408, 504):
        code, message = "llm_timeout", "Истёк тайм-аут запроса к LiteLLM."
    elif status in (500, 502, 503):
        code, message = "llm_unavailable", f"LiteLLM временно недоступен (HTTP {status})."
    else:
        code, message = "llm_http_error", f"LiteLLM вернул HTTP {status}."
    return LiteLLMError(code, message, status_code=status, retry_after=_retry_after(response))


class LiteLLMClient:
    """Работает через переданный AsyncClient, которым управляет вызывающая сторона."""

    def __init__(self, http: httpx.AsyncClient, config: LiteLLMConfig) -> None:
        self._http = http
        self._config = config
        base = str(httpx.URL(config.base_url)).rstrip("/")
        self._base_url = base if base.endswith("/v1") else f"{base}/v1"

    @property
    def chat_model(self) -> str:
        return self._config.chat_model

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolDefinition] = (),
        traceparent: str | None = None,
    ) -> Completion:
        payload: JsonObject = {
            "model": self.chat_model,
            "messages": [_message_payload(message) for message in messages],
            "stream": False,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"

        with span("llm.call", {"llm.operation": "chat", "llm.model": self.chat_model}) as llm_span:
            body = await self._post("/chat/completions", payload, traceparent)
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise _invalid_response("LiteLLM не вернул вариант ответа.")
            choice = choices[0]
            finish_reason = choice.get("finish_reason")
            if finish_reason is not None and not isinstance(finish_reason, str):
                raise _invalid_response("LiteLLM вернул некорректную причину завершения.")
            if finish_reason in ("length", "content_filter"):
                raise LiteLLMError("llm_incomplete", f"LiteLLM прервал генерацию ({finish_reason}).")
            message = _assistant_message(choice.get("message"))
            if finish_reason == "tool_calls" and not message.tool_calls:
                raise _invalid_response("LiteLLM завершил ответ с признаком вызовов без списка инструментов.")
            model, usage = _model_and_usage(body, self.chat_model)
            set_span_attributes(
                llm_span, **{"llm.finish_reason": finish_reason,
                "llm.prompt_tokens": usage.prompt_tokens if usage else None,
                "llm.completion_tokens": usage.completion_tokens if usage else None},
            )
            return Completion(message, model, usage, finish_reason)

    async def embed(
        self, inputs: Sequence[str], *, traceparent: str | None = None,
    ) -> EmbeddingResult:
        alias = self._config.embedding_model
        if not alias:
            raise LiteLLMError("llm_configuration", "Укажите алиас в LITELLM_EMBEDDING_MODEL.")
        texts = [inputs] if isinstance(inputs, str) else list(inputs)
        if not texts or any(not isinstance(text, str) or not text for text in texts):
            raise LiteLLMError("invalid_embedding_input", "Передайте непустые строки для embeddings.")
        with span("llm.call", {"llm.operation": "embedding", "llm.model": alias, "llm.inputs": len(texts)}):
            body = await self._post("/embeddings", {"model": alias, "input": texts}, traceparent)
            vectors = _embeddings(body, len(texts))
            model, usage = _model_and_usage(body, alias)
            return EmbeddingResult(vectors, model, usage)

    async def _post(
        self, path: str, payload: JsonObject, traceparent: str | None,
    ) -> JsonObject:
        headers = {"Accept": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        # Внутри спана llm.call отдаём шлюзу traceparent текущего спана: тогда спаны LiteLLM
        # вкладываются в llm.call. Без трассировки остаётся исходная строка задачи.
        propagated = current_traceparent() or traceparent
        if propagated:
            headers["traceparent"] = propagated

        timeout = self._config.timeout
        attempt = 0
        while True:
            try:
                response = await asyncio.wait_for(
                    self._http.post(
                        self._base_url + path,
                        json=payload,
                        headers=headers,
                        auth=None,
                        timeout=timeout,
                        follow_redirects=False,
                    ),
                    timeout=timeout,
                )
            except (AsyncTimeoutError, httpx.TimeoutException):
                error = LiteLLMError("llm_timeout", "Истёк тайм-аут запроса к LiteLLM.")
                retryable = True
            except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError):
                error = LiteLLMError("llm_unavailable", "Не удалось связаться с LiteLLM.")
                retryable = True
            except httpx.RequestError:
                raise LiteLLMError("llm_http_error", "Ошибка HTTP-запроса к LiteLLM.") from None
            else:
                if response.is_success:
                    try:
                        body = response.json()
                    except (ValueError, RecursionError):
                        raise _invalid_response("LiteLLM вернул некорректный JSON.") from None
                    if not isinstance(body, dict) or body.get("error") is not None:
                        raise _invalid_response("LiteLLM вернул неожиданный объект ответа.")
                    return body
                error = _http_error(response)
                retryable = (
                    response.status_code in _RETRY_STATUSES
                    and error.info.code not in ("llm_budget", "context_limit")
                )

            delay = max(min(0.25 * (2 ** min(attempt, 5)), _MAX_RETRY_DELAY), error.retry_after or 0)
            if not retryable or attempt >= self._config.max_retries or delay > _MAX_RETRY_DELAY:
                raise error from None
            await sleep(delay)
            attempt += 1
