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


def test_gemini_api_key_is_secret_in_repr() -> None:
    settings = Settings(_env_file=None, gemini_api_key="gemini-secret-key")
    assert "gemini-secret-key" not in repr(settings)


def test_app_mode_defaults_to_personal_and_validates_values(monkeypatch) -> None:
    monkeypatch.delenv("APP_MODE", raising=False)
    assert Settings(_env_file=None).app_mode == "personal"
    assert Settings(_env_file=None, app_mode=" Production ").app_mode == "production"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_mode="staging")


def test_allowed_emails_are_normalized_and_validated() -> None:
    settings = Settings(_env_file=None, allowed_emails=" Owner@Example.com, owner@example.com \n second@example.com ")
    assert settings.allowed_emails == "owner@example.com,second@example.com"
    assert settings.allowed_email_set == frozenset({"owner@example.com", "second@example.com"})
    assert settings.is_email_allowed(" OWNER@example.com ")
    assert not settings.is_email_allowed("stranger@example.com")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, allowed_emails="not-an-email")


def test_exam_rule_defaults_follow_official_mpt_rules() -> None:
    settings = Settings(_env_file=None)
    assert settings.mpt_pass_mark == 66
    assert settings.mpt_duration_minutes == 200
    assert settings.mpt_marks_per_correct == 1
    assert settings.mpt_negative_marking == 0
    assert settings.exam_mock_unlock_days == 7
    assert settings.exam_mock_interval_days == 7
    assert settings.exam_grand_unlock_days == 90

    custom = Settings(
        _env_file=None,
        mpt_pass_mark=70,
        mpt_negative_marking=0.25,
        mpt_duration_minutes=180,
    )
    assert custom.mpt_pass_mark == 70
    assert custom.mpt_negative_marking == 0.25
    assert custom.mpt_duration_minutes == 180

    with pytest.raises(ValidationError):
        Settings(_env_file=None, mpt_negative_marking=-0.25)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mpt_pass_mark=201)
