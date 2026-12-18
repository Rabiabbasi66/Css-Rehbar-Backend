from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "CSS Rehbar API"
    app_version: str = "0.2.0"
    environment: str = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "INFO"

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    mongodb_uri: SecretStr = SecretStr("")
    mongodb_db_name: str = "css_rehbar"

    firebase_project_id: str | None = None
    google_application_credentials: str | None = None
    firebase_service_account_json: SecretStr = SecretStr("")

    storage_backend: str = "local"
    storage_local_path: str = "./storage"
    max_pdf_bytes: int = Field(default=5 * 1024 * 1024, gt=0)

    rate_limit_enabled: bool = True
    rate_limit_default: str = "120/minute"
    rate_limit_write: str = "60/minute"
    rate_limit_admin_upload: str = "20/hour"
    rate_limit_ai: str = "20/minute"
    rate_limit_storage_uri: str = "memory://"

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if not cleaned:
            raise ValueError("ENVIRONMENT must not be empty.")
        return cleaned

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, value: str) -> str:
        origins = [origin.strip() for origin in value.split(",") if origin.strip()]
        if not origins:
            raise ValueError("CORS_ORIGINS must include at least one allowed origin.")
        for origin in origins:
            if origin == "*":
                raise ValueError("Wildcard CORS origin is not allowed.")
            if not origin.startswith(("http://", "https://")):
                raise ValueError(f"Invalid CORS origin: {origin}")
        return ",".join(origin.rstrip("/") for origin in origins)

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin for origin in self.cors_origins.split(",") if origin]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
