"""Конфигурация модуля памяти (участник 3).

Все переменные читаются с префиксом NEMO_, кроме DATABASE_URL, который
дополнительно принимается как общий для проекта.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from storage.types import EMBEDDING_DIM


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NEMO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    database_url: str = Field(
        default="postgresql+asyncpg://nemo:nemo@localhost:5432/nemo",
        validation_alias=AliasChoices("NEMO_DATABASE_URL", "DATABASE_URL"),
    )

    # LLM-шлюз. Прямые вызовы модели запрещены, только через LiteLLM.
    litellm_base_url: str = "http://localhost:4000"
    litellm_api_key: str = ""
    llm_model: str = "qwen2.5:7b-instruct"
    embedding_model: str = "nomic-embed-text"
    embedding_dim: int = EMBEDDING_DIM
    llm_timeout_seconds: float = 120.0

    # Контекстное окно. Значения должны совпадать с настройками модели у П1.
    context_window: int = 32768
    max_output_tokens: int = 4096
    context_safety_tokens: int = 512
    compaction_threshold: float = 0.70
    compaction_keep_turns: int = 3
    compaction_max_output_tokens: int = 1024

    # Per-user workspace (файлы на диске, не в БД)
    workspace_root: str = "./data/workspaces"
    workspace_container_path: str = "/workspace"
    workspace_max_file_bytes: int = 10 * 1024 * 1024
    workspace_quota_bytes: int = 100 * 1024 * 1024
    workspace_max_read_bytes: int = 2 * 1024 * 1024
    lease_ttl_seconds: int = 900

    # Sandbox-контейнеры (Docker)
    sandbox_image: str = "nemo-sandbox:latest"
    sandbox_container_prefix: str = "nemo-sandbox"
    sandbox_cpu_count: float = 1.0
    sandbox_memory_mb: int = 512
    sandbox_pids_limit: int = 128
    sandbox_timeout_seconds: int = 60
    sandbox_max_output_bytes: int = 200_000
    sandbox_idle_ttl_seconds: int = 900
    sandbox_network_enabled: bool = False
    sandbox_runner_command: str = "python -P -m nemo_tools.runner"
    sandbox_user: str = ""

    # Per-user workspace и sandbox (runtime П3).
    workspace_root: str = "./data/workspaces"
    workspace_quota_bytes: int = 100 * 1024 * 1024
    workspace_max_file_bytes: int = 10 * 1024 * 1024
    workspace_lock_ttl_seconds: int = 60

    sandbox_image: str = "nemo-sandbox:latest"
    sandbox_container_prefix: str = "nemo-user-"
    sandbox_network: str = "none"
    sandbox_cpu_limit: float = 1.0
    sandbox_memory_limit: str = "512m"
    sandbox_pids_limit: int = 128
    sandbox_tmpfs_size: str = "64m"
    sandbox_user: str | None = None
    sandbox_tool_timeout_seconds: int = 30
    sandbox_shell_timeout_seconds: int = 60
    sandbox_idle_ttl_seconds: int = 900
    sandbox_max_output_bytes: int = 64 * 1024
    sandbox_max_active_users: int = 10

    # Один активный task на пользователя.
    lease_ttl_seconds: int = 900

    log_level: str = "INFO"
    service_name: str = "nemo-memory"

    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:4318/v1/traces"
    otel_sample_ratio: float = 1.0

    @property
    def async_database_url(self) -> str:
        """Приводит postgresql:// к asyncpg-драйверу."""
        url = self.database_url
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
