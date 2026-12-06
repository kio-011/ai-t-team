from dataclasses import dataclass
import os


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

    @classmethod
    def from_env(cls):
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
        )
