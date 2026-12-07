"""Транспорт MCP поверх Streamable HTTP."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

from ..contracts import JsonObject
from ..errors import AsyncTimeoutError
from .protocol import MCPError, MCPSessionExpired, invalid_response


@dataclass
class _StreamCursor:
    event_id: str | None = None
    retry_seconds: float = 0.1


def _invalid_constant(value: str) -> None:
    raise ValueError("Недопустимая числовая константа JSON.")


def _decode(data: str | bytes) -> JsonObject:
    try:
        message = json.loads(data, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise invalid_response("Сервер MCP вернул некорректный JSON.") from None
    if not isinstance(message, dict):
        raise invalid_response("Сообщение JSON-RPC должно быть JSON-объектом.")
    return message


def _content_type(response: httpx.Response) -> str:
    return response.headers.get("Content-Type", "").partition(";")[0].strip().lower()


class StreamableHTTPTransport:
    """Работает с одним MCP endpoint через переданный AsyncClient."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        endpoint: str,
        *,
        bearer_token: str | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 20.0,
        max_message_bytes: int = 1024 * 1024,
    ) -> None:
        url = httpx.URL(endpoint)
        if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.fragment:
            raise ValueError("Укажите URL MCP без учётных данных и фрагмента.")
        if not 0 < timeout < float("inf") or max_message_bytes < 1:
            raise ValueError("Тайм-аут и лимит размера сообщения MCP должны быть положительными.")
        self._http = http
        self._url = url
        self._base_headers = httpx.Headers(headers)
        for header in ("MCP-Session-Id", "MCP-Protocol-Version", "Last-Event-ID"):
            if header in self._base_headers:
                raise ValueError(f"Заголовок {header} задаёт транспорт MCP.")
        if bearer_token is not None:
            token = bearer_token.strip()
            if not token or "Authorization" in self._base_headers:
                raise ValueError("Укажите один непустой токен MCP.")
            self._base_headers["Authorization"] = f"Bearer {token}"
        self._timeout = timeout
        self._max_message_bytes = max_message_bytes
        self._session_id: str | None = None
        self._version: str | None = None

    def set_protocol_version(self, version: str) -> None:
        self._version = version

    def _headers(self, accept: str) -> httpx.Headers:
        headers = self._base_headers.copy()
        headers["Accept"] = accept
        if self._session_id is not None:
            headers["MCP-Session-Id"] = self._session_id
        if self._version is not None:
            headers["MCP-Protocol-Version"] = self._version
        return headers

    def _check_status(self, response: httpx.Response, *, replay_safe: bool) -> None:
        status = response.status_code
        if status == 404 and self._session_id is not None:
            self._session_id = None
            self._version = None
            raise MCPSessionExpired(replay_safe=replay_safe)
        if status in (401, 403):
            raise MCPError("mcp_auth", f"Сервер MCP отклонил доступ (HTTP {status}).")
        if not response.is_success:
            raise MCPError("mcp_http_error", f"Сервер MCP вернул HTTP {status}.")

    async def send(self, message: JsonObject) -> JsonObject | None:
        if message.get("method") == "initialize":
            self._session_id = None
            self._version = None
        try:
            return await asyncio.wait_for(self._post(message), self._timeout)
        except (httpx.TimeoutException, AsyncTimeoutError):
            raise MCPError("mcp_timeout", "Истёк тайм-аут запроса MCP.") from None
        except httpx.RequestError:
            raise MCPError("mcp_unavailable", "Не удалось связаться с сервером MCP.") from None

    async def _post(self, message: JsonObject) -> JsonObject | None:
        expects_reply = "method" in message and "id" in message
        cursor = _StreamCursor()
        headers = self._headers("application/json, text/event-stream")
        headers["Content-Type"] = "application/json"

        async with self._http.stream(
            "POST", self._url, json=message, headers=headers,
            auth=None, timeout=self._timeout, follow_redirects=False,
        ) as response:
            self._check_status(response, replay_safe=expects_reply)
            if not expects_reply:
                if response.status_code != 202:
                    raise invalid_response("Ожидался HTTP 202 в ответ на сообщение без запроса.")
                return None

            if message.get("method") == "initialize":
                session = response.headers.get("MCP-Session-Id")
                if session is not None:
                    if not session or any(not 0x21 <= ord(char) <= 0x7E for char in session):
                        raise invalid_response("Сервер MCP вернул некорректный идентификатор сессии.")
                    self._session_id = session

            content_type = _content_type(response)
            if content_type == "application/json":
                return await self._read_json(response)
            if content_type != "text/event-stream":
                raise invalid_response("Сервер MCP вернул ответ с неподдерживаемым Content-Type.")
            reply = await self._read_stream(response, message["id"], cursor)

        for _ in range(3):
            if reply is not None or not cursor.event_id:
                break
            await asyncio.sleep(cursor.retry_seconds)
            headers = self._headers("text/event-stream")
            headers.encoding = "utf-8"
            headers["Last-Event-ID"] = cursor.event_id
            async with self._http.stream(
                "GET", self._url, headers=headers,
                auth=None, timeout=self._timeout, follow_redirects=False,
            ) as response:
                self._check_status(response, replay_safe=False)
                if _content_type(response) != "text/event-stream":
                    raise invalid_response("Ожидался SSE при возобновлении потока MCP.")
                reply = await self._read_stream(response, message["id"], cursor)
        if reply is None:
            raise MCPError("mcp_stream_closed", "Поток MCP завершился до получения результата.")
        return reply

    async def _read_json(self, response: httpx.Response) -> JsonObject:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > self._max_message_bytes:
                raise invalid_response("Ответ MCP превышает лимит размера.")
            body.extend(chunk)
        return _decode(bytes(body))

    async def _read_stream(
        self, response: httpx.Response, request_id: object, cursor: _StreamCursor,
    ) -> JsonObject | None:
        response.encoding = "utf-8"
        data: list[str] = []
        size = 0
        event_id = cursor.event_id
        event_type = ""
        first_line = True
        try:
            async for line in response.aiter_lines():
                if first_line:
                    line = line.removeprefix("\ufeff")
                    first_line = False
                if not line:
                    if data and event_type in ("", "message"):
                        raw = "\n".join(data)
                        if raw:
                            message = _decode(raw)
                            if await self._matches_request(message, request_id):
                                return message
                    cursor.event_id = event_id
                    data.clear()
                    size = 0
                    event_type = ""
                    continue

                field, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if field == "data":
                    size += len(value.encode("utf-8")) + 1
                    if size > self._max_message_bytes:
                        raise invalid_response("Событие MCP превышает лимит размера.")
                    data.append(value)
                elif field == "event":
                    event_type = value
                elif field == "id" and "\0" not in value:
                    event_id = value
                elif field == "retry" and value.isascii() and value.isdecimal():
                    milliseconds = (value.lstrip("0") or "0")[:15]
                    cursor.retry_seconds = min(self._timeout, int(milliseconds) / 1000)
        except httpx.TransportError:
            if not cursor.event_id:
                raise
        return None

    async def _matches_request(self, message: JsonObject, request_id: object) -> bool:
        if message.get("jsonrpc") != "2.0":
            raise invalid_response("Сервер MCP использует некорректную версию JSON-RPC.")
        if isinstance(message.get("method"), str):
            if "id" in message:
                server_id = message["id"]
                if type(server_id) not in (str, int):
                    raise invalid_response("Запрос сервера MCP содержит некорректный ID.")
                response: JsonObject = {"jsonrpc": "2.0", "id": server_id}
                if message["method"] == "ping":
                    response["result"] = {}
                else:
                    response["error"] = {"code": -32601, "message": "Method not found"}
                await self._post(response)
            return False
        return type(message.get("id")) is type(request_id) and message.get("id") == request_id

    async def aclose(self) -> None:
        """Завершить текущую сессию. AsyncClient принадлежит вызывающей стороне."""
        try:
            if self._session_id is not None:
                response = await asyncio.wait_for(
                    self._http.delete(
                        self._url,
                        headers=self._headers("application/json, text/event-stream"),
                        auth=None, timeout=self._timeout, follow_redirects=False,
                    ),
                    timeout=self._timeout,
                )
                if response.status_code not in (404, 405):
                    self._check_status(response, replay_safe=False)
        except (httpx.TimeoutException, AsyncTimeoutError):
            raise MCPError("mcp_timeout", "Истёк тайм-аут закрытия сессии MCP.") from None
        except httpx.RequestError:
            raise MCPError("mcp_unavailable", "Не удалось закрыть сессию MCP.") from None
        finally:
            self._session_id = None
            self._version = None
