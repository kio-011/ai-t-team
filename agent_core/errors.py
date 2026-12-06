"""Ошибки, которые ядро может вернуть через AgentResult."""

from .contracts import ErrorInfo


class AgentError(RuntimeError):
    """Ошибка со стабильным кодом и сообщением для пользователя."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.info = ErrorInfo(code, message)
