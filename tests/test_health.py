from fastapi.testclient import TestClient

import app.api.health as health_module


def test_liveness_returns_ok(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "CSS Rehbar API"
    assert "version" in body
    assert body["environment"]


def test_readiness_ok(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(
        health_module,
        "run_readiness_checks",
        lambda settings: {"mongodb": "ok", "firebase": "ok"},
    )
    response = client.get("/api/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"mongodb": "ok", "firebase": "ok"}


def test_readiness_degraded(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(
        health_module,
        "run_readiness_checks",
        lambda settings: {
            "mongodb": "error: ServerSelectionTimeoutError",
            "firebase": "ok",
        },
    )
    response = client.get("/api/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["mongodb"].startswith("error:")


def test_cors_allows_configured_origin(client: TestClient) -> None:
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_cors_rejects_unconfigured_origin(client: TestClient) -> None:
    response = client.options(
        "/api/health",
        headers={
            "Origin": "http://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
