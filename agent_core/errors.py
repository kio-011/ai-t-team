"""Ошибки, которые ядро может вернуть через AgentResult."""

import asyncio

from .contracts import ErrorInfo

# До Python 3.11 asyncio мог выбрасывать отдельный класс ошибки тайм-аута.
AsyncTimeoutError = asyncio.TimeoutError


class AgentError(RuntimeError):
    """Ошибка со стабильным кодом и сообщением для пользователя."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.info = ErrorInfo(code, message)
