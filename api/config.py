import os
from dataclasses import dataclass

ROLES = ("all", "web", "worker")


@dataclass
class Settings:
    database_url: str = "sqlite:///var/interface.db"
    gateway_url: str = ""
    gateway_key: str = ""
    dev_mode: bool = True
    secure_cookie: bool = False
    public_url: str = "http://127.0.0.1:8000"
    max_upload: int = 10 * 1024 * 1024
    google_client_id: str = ""
    google_client_secret: str = ""
    encryption_key: str = ""
    internal_key: str = ""
    external_calendar_url: str = ""
    backend: str = "local"
    llm_url: str = "http://127.0.0.1:4000/v1"
    llm_model: str = "qwen2.5:7b-instruct"
    llm_key: str = ""
    embedding_model: str = ""
    # all: сайт и worker в одном процессе (локальная разработка и тесты);
    # web: только HTTP, без Docker; worker: только очередь и агент, с Docker.
    role: str = "all"

    def __post_init__(self):
        if self.role not in ROLES:
            raise ValueError("NEMO_ROLE должен быть одним из: " + ", ".join(ROLES))

    @classmethod
    def from_env(cls):
        from dotenv import load_dotenv
        load_dotenv()
        return cls(
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            gateway_url=os.getenv("NEMO_GATEWAY_URL", "").rstrip("/"),
            gateway_key=os.getenv("NEMO_GATEWAY_KEY", ""),
            dev_mode=os.getenv("NEMO_DEV_MODE", "false").lower() == "true",
            secure_cookie=os.getenv("NEMO_SECURE_COOKIE", "true").lower() == "true",
            public_url=os.getenv("NEMO_PUBLIC_URL", cls.public_url).rstrip("/"),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID", ""),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", ""),
            encryption_key=os.getenv("NEMO_ENCRYPTION_KEY", ""),
            internal_key=os.getenv("NEMO_INTERNAL_KEY", ""),
            external_calendar_url=os.getenv("EXTERNAL_CALENDAR_URL", ""),
            backend=os.getenv("NEMO_BACKEND", "integrated"),
            llm_url=os.getenv("LITELLM_BASE_URL", os.getenv("NEMO_LITELLM_BASE_URL", cls.llm_url)).rstrip("/"),
            llm_model=os.getenv("LITELLM_CHAT_MODEL", os.getenv("NEMO_LLM_MODEL", cls.llm_model)),
            llm_key=os.getenv("LITELLM_API_KEY", os.getenv("NEMO_LITELLM_API_KEY", "")),
            embedding_model=os.getenv("LITELLM_EMBEDDING_MODEL", os.getenv("NEMO_EMBEDDING_MODEL", "")),
            role=os.getenv("NEMO_ROLE", "all").strip().lower() or "all",
        )
