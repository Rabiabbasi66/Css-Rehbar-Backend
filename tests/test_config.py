import pytest
from pydantic import ValidationError

from app.config import Settings


def test_cors_origins_are_split_and_normalized() -> None:
    settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173/, https://example.com",
    )
    assert settings.cors_origin_list == ["http://localhost:5173", "https://example.com"]


def test_wildcard_cors_origin_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, cors_origins="*")


def test_invalid_cors_origin_scheme_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, cors_origins="localhost:5173")


def test_mongodb_uri_is_secret_in_repr() -> None:
    settings = Settings(
        _env_file=None,
        mongodb_uri="mongodb://user:supersecret@localhost:27017",
    )
    assert "supersecret" not in repr(settings)


def test_firebase_service_account_json_is_secret_in_repr() -> None:
    settings = Settings(
        _env_file=None,
        firebase_service_account_json='{"private_key": "super-secret-key"}',
    )
    assert "super-secret-key" not in repr(settings)
