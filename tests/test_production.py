from fastapi.testclient import TestClient

import app.api.health as health_module
from app.config import Settings
from app.main import create_app


def make_settings(**overrides) -> Settings:
    values = {
        "_env_file": None,
        "cors_origins": "http://localhost:5173",
        "mongodb_uri": "mongodb://user:pass@localhost:27017",
    }
    values.update(overrides)
    return Settings(**values)


def test_environment_production_is_detected(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    settings = Settings(_env_file=None, cors_origins="http://localhost:5173")
    assert settings.environment == "production"
    assert settings.is_production is True


def test_docs_are_enabled_in_development() -> None:
    dev_app = create_app(make_settings(environment="development"))
    with TestClient(dev_app) as client:
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200


def test_docs_and_openapi_are_disabled_in_production() -> None:
    prod_app = create_app(make_settings(environment="production"))
    with TestClient(prod_app) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = client.get(path)
            assert response.status_code == 404, path
            body = response.json()
            assert body["error"]["code"] == "NOT_FOUND"


def test_readiness_hides_details_in_production(monkeypatch) -> None:
    monkeypatch.setattr(
        health_module,
        "run_readiness_checks",
        lambda settings: {
            "mongodb": "error: ServerSelectionTimeoutError",
            "firebase": "ok",
        },
    )
    prod_app = create_app(make_settings(environment="production"))
    with TestClient(prod_app) as client:
        response = client.get("/api/health/ready")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "degraded"
        assert body["environment"] == "production"
        assert "checks" not in body
        assert "ServerSelectionTimeoutError" not in response.text


def test_readiness_hides_checks_when_ready_in_production(monkeypatch) -> None:
    monkeypatch.setattr(
        health_module,
        "run_readiness_checks",
        lambda settings: {"mongodb": "ok", "firebase": "ok"},
    )
    prod_app = create_app(make_settings(environment="production"))
    with TestClient(prod_app) as client:
        response = client.get("/api/health/ready")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert "checks" not in body


def test_development_readiness_still_shows_checks(monkeypatch) -> None:
    monkeypatch.setattr(
        health_module,
        "run_readiness_checks",
        lambda settings: {"mongodb": "ok", "firebase": "ok"},
    )
    dev_app = create_app(make_settings(environment="development"))
    with TestClient(dev_app) as client:
        response = client.get("/api/health/ready")
        assert response.status_code == 200
        assert response.json()["checks"] == {"mongodb": "ok", "firebase": "ok"}
