import mongomock
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_database
from app.main import create_app
from tests.support import make_claims


def make_app(db, *, app_mode="personal", allowed_emails="Owner@Example.com, second@example.com"):
    settings = Settings(
        _env_file=None,
        app_mode=app_mode,
        allowed_emails=allowed_emails,
        cors_origins="http://localhost:5173",
        rate_limit_enabled=False,
        storage_backend="mongodb",
    )
    app = create_app(settings)
    app.dependency_overrides[get_database] = lambda: db
    return app


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_personal_mode_blocks_unlisted_email_and_creates_no_profile(token_verifier) -> None:
    db = mongomock.MongoClient().css_rehbar_test
    app = make_app(db)
    token_verifier.allow(
        "stranger",
        make_claims(uid="uid-stranger", email="stranger@example.com", email_verified=True),
    )

    with TestClient(app) as client:
        for method, path, payload in (
            ("GET", "/api/me", None),
            ("PATCH", "/api/me/settings", {"attemptYear": "2027", "dailyHours": "4"}),
            ("GET", "/api/admin/ping", None),
            ("DELETE", "/api/me", None),
            ("GET", "/api/curriculum", None),
        ):
            response = client.request(method, path, headers=auth_header("stranger"), json=payload)
            assert response.status_code == 403, (method, path)
            body = response.json()
            assert body["error"]["code"] == "EMAIL_NOT_ALLOWED"
            assert "personal mode" in body["error"]["message"].lower()

    assert db.users.count_documents({}) == 0


def test_personal_mode_allows_listed_email_case_insensitively(token_verifier) -> None:
    db = mongomock.MongoClient().css_rehbar_test
    app = make_app(db)
    token_verifier.allow(
        "owner",
        make_claims(uid="uid-owner", email="OWNER@example.com", email_verified=True),
    )

    with TestClient(app) as client:
        me = client.get("/api/me", headers=auth_header("owner"))
        assert me.status_code == 200
        assert me.json()["email"] == "owner@example.com"
        assert me.json()["uid"] == "uid-owner"

        saved = client.patch(
            "/api/me/settings",
            headers=auth_header("owner"),
            json={"attemptYear": "2028", "dailyHours": "5"},
        )
        assert saved.status_code == 200
        assert saved.json()["settings"] == {"attemptYear": "2028", "dailyHours": "5"}

    assert db.users.count_documents({}) == 1


def test_personal_mode_with_empty_allowlist_denies_everyone(token_verifier) -> None:
    db = mongomock.MongoClient().css_rehbar_test
    app = make_app(db, allowed_emails="")
    token_verifier.allow(
        "anyone",
        make_claims(uid="uid-anyone", email="owner@example.com", email_verified=True),
    )

    with TestClient(app) as client:
        response = client.get("/api/me", headers=auth_header("anyone"))
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "EMAIL_NOT_ALLOWED"


def test_production_mode_ignores_allowlist(token_verifier) -> None:
    db = mongomock.MongoClient().css_rehbar_test
    app = make_app(db, app_mode="production", allowed_emails="")
    token_verifier.allow(
        "student",
        make_claims(uid="uid-student", email="student@example.com", email_verified=True),
    )

    with TestClient(app) as client:
        response = client.get("/api/me", headers=auth_header("student"))
        assert response.status_code == 200
        assert response.json()["uid"] == "uid-student"

    assert db.users.count_documents({}) == 1
