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
    app_mode: str = "personal"
    allowed_emails: str = ""
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "INFO"

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    mongodb_uri: SecretStr = SecretStr("")
    mongodb_db_name: str = "css_rehbar"
    mongodb_server_selection_timeout_ms: int = Field(default=20000, ge=100, le=300000)
    mongodb_connect_timeout_ms: int = Field(default=20000, ge=100, le=300000)
    mongodb_socket_timeout_ms: int = Field(default=60000, ge=100, le=300000)
    mongodb_dns_servers: str = ""
    mongodb_dns_fallback_servers: str = "1.1.1.1,1.0.0.1"

    firebase_project_id: str | None = None
    google_application_credentials: str | None = None
    firebase_service_account_json: SecretStr = SecretStr("")

    storage_backend: str = "mongodb"
    storage_local_path: str = "./storage"
    max_pdf_bytes: int = Field(default=5 * 1024 * 1024, gt=0)

    rate_limit_enabled: bool = True
    rate_limit_default: str = "120/minute"
    rate_limit_write: str = "60/minute"
    rate_limit_admin_upload: str = "20/hour"
    rate_limit_ai: str = "20/minute"
    rate_limit_storage_uri: str = "memory://"

    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_daily_call_cap: int = Field(default=50, ge=0)
    gemini_request_pause_seconds: float = Field(default=4.0, ge=0)
    gemini_embedding_model: str = "gemini-embedding-001"
    # Free tier allows ~1,000 embed requests/day and each text in a batch
    # counts as one request, so the cap counts texts, not HTTP calls.
    gemini_embedding_daily_cap: int = Field(default=900, ge=0)
    gemini_embedding_batch_size: int = Field(default=50, ge=1, le=100)
    gemini_embedding_pause_seconds: float = Field(default=0.5, ge=0)
    rag_vector_dims: int = Field(default=768, ge=128, le=3072)

    mpt_pass_mark: int = Field(default=66, ge=0, le=200)
    mpt_duration_minutes: int = Field(default=200, ge=1, le=600)
    mpt_marks_per_correct: float = Field(default=1, ge=0, le=10)
    mpt_negative_marking: float = Field(default=0, ge=0, le=10)
    mpt_weak_area_threshold_percent: int = Field(default=45, ge=0, le=100)

    grand_total_questions: int = Field(default=100, ge=1, le=500)
    grand_duration_minutes: int = Field(default=180, ge=1, le=600)
    grand_total_marks: int = Field(default=100, ge=1, le=1000)
    grand_pass_mark: int = Field(default=40, ge=0, le=1000)
    grand_marks_per_correct: float = Field(default=1, ge=0, le=10)
    grand_negative_marking: float = Field(default=0, ge=0, le=10)
    grand_weak_area_threshold_percent: int = Field(default=45, ge=0, le=100)
    grand_weak_subject_weight: float = Field(default=2, ge=0, le=100)
    grand_normal_subject_weight: float = Field(default=1, ge=0, le=100)

    exam_mock_unlock_days: int = Field(default=7, ge=0, le=3650)
    exam_mock_interval_days: int = Field(default=7, ge=0, le=3650)
    exam_grand_unlock_days: int = Field(default=90, ge=0, le=3650)

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if not cleaned:
            raise ValueError("ENVIRONMENT must not be empty.")
        return cleaned

    @field_validator("app_mode")
    @classmethod
    def validate_app_mode(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if cleaned not in ("personal", "production"):
            raise ValueError("APP_MODE must be 'personal' or 'production'.")
        return cleaned

    @field_validator("mongodb_dns_servers", "mongodb_dns_fallback_servers")
    @classmethod
    def validate_dns_servers(cls, value: str) -> str:
        servers = [
            part.strip()
            for part in (value or "").replace(";", ",").split(",")
            if part.strip()
        ]
        return ",".join(servers)

    @field_validator("allowed_emails")
    @classmethod
    def validate_allowed_emails(cls, value: str) -> str:
        tokens = [
            part.strip().lower()
            for part in (value or "").replace("\n", ",").split(",")
            if part.strip()
        ]
        for email in tokens:
            if "@" not in email or " " in email or email.startswith("@") or email.endswith("@"):
                raise ValueError(f"Invalid email in ALLOWED_EMAILS: {email}")
        return ",".join(dict.fromkeys(tokens))

    @field_validator("firebase_project_id", mode="before")
    @classmethod
    def strip_firebase_project_id(cls, value):
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("storage_backend")
    @classmethod
    def validate_storage_backend(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if cleaned not in ("local", "mongodb"):
            raise ValueError("STORAGE_BACKEND must be 'local' or 'mongodb'.")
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

    @property
    def allowed_email_set(self) -> frozenset[str]:
        return frozenset(email for email in self.allowed_emails.split(",") if email)

    def is_email_allowed(self, email: str) -> bool:
        normalized = (email or "").strip().lower()
        return bool(normalized) and normalized in self.allowed_email_set


@lru_cache
def get_settings() -> Settings:
    return Settings()
