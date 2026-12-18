from datetime import datetime, timezone

from fastapi.testclient import TestClient
from firebase_admin import auth as firebase_auth

from app.services import firebase_auth as firebase_auth_module
from tests.support import make_claims


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_missing_token_is_rejected(api_client: TestClient, token_verifier) -> None:
    response = api_client.get("/api/me")
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "UNAUTHENTICATED"
    assert token_verifier.calls == []


def test_non_bearer_or_blank_token_is_rejected(api_client: TestClient, token_verifier) -> None:
    response = api_client.get("/api/me", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    response = api_client.get("/api/me", headers={"Authorization": "Bearer    "})
    assert response.status_code == 401
    assert token_verifier.calls == []


def test_bad_token_is_rejected(api_client: TestClient, token_verifier) -> None:
    token_verifier.fail("bad-token", firebase_auth.InvalidIdTokenError("bad token"))
    response = api_client.get("/api/me", headers=auth_header("bad-token"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert "invalid authentication token" in response.json()["error"]["message"].lower()


def test_expired_token_is_rejected(api_client: TestClient, token_verifier) -> None:
    token_verifier.fail("expired-token", firebase_auth.ExpiredIdTokenError("expired", None))
    response = api_client.get("/api/me", headers=auth_header("expired-token"))
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "UNAUTHENTICATED"
    assert "expired" in body["error"]["message"].lower()


def test_revoked_token_is_rejected(api_client: TestClient, token_verifier) -> None:
    token_verifier.fail("revoked-token", firebase_auth.RevokedIdTokenError("revoked"))
    response = api_client.get("/api/me", headers=auth_header("revoked-token"))
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "UNAUTHENTICATED"
    assert "revoked" in body["error"]["message"].lower()


def test_token_verification_enables_revocation_check(monkeypatch) -> None:
    sentinel_app = object()
    captured = {}

    monkeypatch.setattr(firebase_auth_module, "ensure_firebase_app", lambda: sentinel_app)

    def fake_verify(id_token, app=None, check_revoked=False):
        captured.update({"id_token": id_token, "app": app, "check_revoked": check_revoked})
        return {"uid": "user-1"}

    monkeypatch.setattr(firebase_auth_module.firebase_auth, "verify_id_token", fake_verify)

    result = firebase_auth_module.verify_firebase_id_token("id-token-123")
    assert result == {"uid": "user-1"}
    assert captured == {"id_token": "id-token-123", "app": sentinel_app, "check_revoked": True}


def test_first_login_creates_student_with_server_created_at(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    token_verifier.allow(
        "first-login",
        make_claims(
            uid="uid-first",
            email="New.Student@Example.com",
            name="New Student",
            email_verified=True,
            role="admin",
            createdAt="1999-01-01T00:00:00Z",
        ),
    )

    before = datetime.now(timezone.utc).replace(microsecond=0)
    response = api_client.get("/api/me", headers=auth_header("first-login"))
    after = datetime.now(timezone.utc)

    assert response.status_code == 200
    body = response.json()
    assert body["uid"] == "uid-first"
    assert body["email"] == "new.student@example.com"
    assert body["name"] == "New Student"
    assert body["role"] == "student"
    assert body["emailVerified"] is True
    assert body["settings"] == {}
    created_at = datetime.fromisoformat(body["createdAt"].replace("Z", "+00:00"))
    assert before <= created_at <= after

    stored = mongo_db.users.find_one({"_id": "uid-first"})
    assert stored["role"] == "student"
    assert stored["createdAt"].replace(tzinfo=timezone.utc) >= before.replace(tzinfo=timezone.utc)
    assert "role" in token_verifier._results["first-login"]  # ignored custom claim


def test_existing_user_role_and_created_at_are_preserved(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    original_created = datetime(2025, 5, 1, 10, 0, tzinfo=timezone.utc)
    mongo_db.users.insert_one(
        {
            "_id": "uid-existing",
            "uid": "uid-existing",
            "email": "admin@example.com",
            "name": "Old Name",
            "role": "admin",
            "emailVerified": True,
            "createdAt": original_created,
            "settings": {"attemptYear": "2027", "dailyHours": "4"},
        }
    )
    token_verifier.allow(
        "existing-login",
        make_claims(
            uid="uid-existing",
            email="admin@example.com",
            name="Updated Name",
            email_verified=True,
            role="student",
            createdAt="2001-01-01T00:00:00Z",
        ),
    )

    response = api_client.get("/api/me", headers=auth_header("existing-login"))
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "admin"
    assert body["name"] == "Updated Name"
    assert body["createdAt"] == "2025-05-01T10:00:00Z"
    assert body["settings"] == {"attemptYear": "2027", "dailyHours": "4"}

    stored = mongo_db.users.find_one({"_id": "uid-existing"})
    assert stored["role"] == "admin"
    assert stored["createdAt"].replace(tzinfo=timezone.utc) == original_created


def test_google_account_is_allowed_as_verified(
    api_client: TestClient, token_verifier
) -> None:
    token_verifier.allow(
        "google-token",
        make_claims(
            uid="uid-google",
            email="google.user@example.com",
            name="Google User",
            email_verified=False,
            provider="google.com",
        ),
    )

    me = api_client.get("/api/me", headers=auth_header("google-token"))
    assert me.status_code == 200
    assert me.json()["emailVerified"] is True

    saved = api_client.patch(
        "/api/me/settings",
        headers=auth_header("google-token"),
        json={"attemptYear": "2028", "dailyHours": "3"},
    )
    assert saved.status_code == 200
    assert saved.json()["settings"] == {"attemptYear": "2028", "dailyHours": "3"}


def test_unverified_email_is_blocked_from_study_features(
    api_client: TestClient, token_verifier
) -> None:
    token_verifier.allow(
        "unverified",
        make_claims(
            uid="uid-unverified",
            email="unverified@example.com",
            email_verified=False,
            provider="password",
        ),
    )

    me = api_client.get("/api/me", headers=auth_header("unverified"))
    assert me.status_code == 200
    assert me.json()["emailVerified"] is False

    settings = api_client.patch(
        "/api/me/settings",
        headers=auth_header("unverified"),
        json={"attemptYear": "2027", "dailyHours": "4"},
    )
    assert settings.status_code == 403
    body = settings.json()
    assert body["error"]["code"] == "EMAIL_NOT_VERIFIED"
    assert "verify your email" in body["error"]["message"].lower()

    admin = api_client.get("/api/admin/ping", headers=auth_header("unverified"))
    assert admin.status_code == 403
    assert admin.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


def test_student_cannot_call_admin_route_even_with_role_claim(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    token_verifier.allow(
        "student-token",
        make_claims(
            uid="uid-student",
            email="student@example.com",
            email_verified=True,
            role="admin",
            admin=True,
        ),
    )

    me = api_client.get("/api/me", headers=auth_header("student-token"))
    assert me.status_code == 200
    assert me.json()["role"] == "student"

    denied = api_client.get("/api/admin/ping", headers=auth_header("student-token"))
    assert denied.status_code == 403
    body = denied.json()
    assert body["error"]["code"] == "FORBIDDEN"
    assert "admin role required" in body["error"]["message"].lower()

    # Role changes come from MongoDB (server-side script), not token claims.
    from scripts.admin_role import change_user_role

    change_user_role(mongo_db, "student@example.com", "admin", actor="pytest")
    allowed = api_client.get("/api/admin/ping", headers=auth_header("student-token"))
    assert allowed.status_code == 200
    assert allowed.json() == {"status": "ok", "role": "admin"}


def test_client_cannot_set_role_or_created_at_via_settings(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    token_verifier.allow(
        "student-settings",
        make_claims(uid="uid-settings", email="settings@example.com", email_verified=True),
    )
    before = api_client.get("/api/me", headers=auth_header("student-settings"))
    assert before.status_code == 200
    original_created_at = before.json()["createdAt"]

    response = api_client.patch(
        "/api/me/settings",
        headers=auth_header("student-settings"),
        json={
            "attemptYear": "2029",
            "dailyHours": "6",
            "role": "admin",
            "createdAt": "1999-01-01T00:00:00Z",
            "emailVerified": True,
            "uid": "hijacked",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "student"
    assert body["uid"] == "uid-settings"
    assert body["createdAt"] == original_created_at
    assert body["settings"] == {"attemptYear": "2029", "dailyHours": "6"}

    stored = mongo_db.users.find_one({"_id": "uid-settings"})
    assert stored["role"] == "student"
    assert stored["createdAt"].replace(tzinfo=timezone.utc).isoformat().startswith(
        original_created_at[:19]
    )
    assert mongo_db.users.find_one({"_id": "hijacked"}) is None


def test_settings_validation_returns_clear_errors(
    api_client: TestClient, token_verifier
) -> None:
    token_verifier.allow(
        "settings-token",
        make_claims(uid="uid-validation", email="validation@example.com", email_verified=True),
    )

    for payload in (
        {"attemptYear": "abcd"},
        {"attemptYear": "24"},
        {"attemptYear": "1999"},
        {"dailyHours": "0"},
        {"dailyHours": "20"},
        {"dailyHours": "four"},
    ):
        response = api_client.patch(
            "/api/me/settings", headers=auth_header("settings-token"), json=payload
        )
        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        field_names = [field["field"] for field in body["error"]["details"]["fields"]]
        assert next(iter(payload)) in field_names


def test_every_protected_request_verifies_token(
    api_client: TestClient, token_verifier
) -> None:
    token_verifier.allow(
        "repeat-token",
        make_claims(uid="uid-repeat", email="repeat@example.com", email_verified=True),
    )
    for _ in range(3):
        response = api_client.get("/api/me", headers=auth_header("repeat-token"))
        assert response.status_code == 200
    assert token_verifier.calls == ["repeat-token", "repeat-token", "repeat-token"]
