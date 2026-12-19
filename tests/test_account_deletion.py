from datetime import datetime, timezone

from fastapi.testclient import TestClient
from firebase_admin import auth as firebase_auth

import app.services.account_service as account_service
from tests.support import make_claims


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def seed_user(mongo_db, uid="uid-delete", email="delete@example.com"):
    mongo_db.users.insert_one(
        {
            "_id": uid,
            "uid": uid,
            "email": email,
            "name": "Delete Me",
            "role": "student",
            "emailVerified": True,
            "createdAt": datetime.now(timezone.utc),
            "settings": {},
        }
    )
    mongo_db.study_plans.insert_one({"uid": uid, "selectedOptionalIds": ["physics"]})
    mongo_db.mistakes.insert_one({"uid": uid, "mcqId": "m1"})
    mongo_db.bookmarks.insert_one({"uid": uid, "itemId": "b1"})
    mongo_db.exam_attempts.insert_one({"_id": "att-delete", "uid": uid, "status": "submitted"})
    mongo_db.weak_areas.insert_one({"_id": uid, "uid": uid, "weakSectionIds": ["english"]})
    mongo_db.users.insert_one(
        {
            "_id": "someone-else",
            "uid": "someone-else",
            "email": "other@example.com",
            "name": "Other",
            "role": "student",
            "emailVerified": True,
            "createdAt": None,
            "settings": {},
        }
    )
    mongo_db.bookmarks.insert_one({"uid": "someone-else", "itemId": "b2"})


def test_delete_requires_authentication(api_client: TestClient, monkeypatch) -> None:
    called = []
    monkeypatch.setattr(account_service, "delete_firebase_user", lambda uid: called.append(uid))
    response = api_client.delete("/api/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert called == []


def test_delete_removes_mongodb_data_and_firebase_user(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    seed_user(mongo_db)
    token_verifier.allow(
        "delete-token",
        make_claims(uid="uid-delete", email="delete@example.com", email_verified=True),
    )
    firebase_calls = []
    monkeypatch.setattr(
        account_service, "delete_firebase_user", lambda uid: firebase_calls.append(uid) or "deleted"
    )

    response = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert response.status_code == 200
    assert response.json() == {"deleted": True}
    assert firebase_calls == ["uid-delete"]

    assert mongo_db.users.find_one({"_id": "uid-delete"}) is None
    assert mongo_db.study_plans.count_documents({"uid": "uid-delete"}) == 0
    assert mongo_db.mistakes.count_documents({"uid": "uid-delete"}) == 0
    assert mongo_db.bookmarks.count_documents({"uid": "uid-delete"}) == 0
    assert mongo_db.exam_attempts.count_documents({"uid": "uid-delete"}) == 0
    assert mongo_db.weak_areas.count_documents({"uid": "uid-delete"}) == 0

    # Another user's data is untouched.
    assert mongo_db.users.find_one({"_id": "someone-else"}) is not None
    assert mongo_db.bookmarks.count_documents({"uid": "someone-else"}) == 1


def test_delete_treats_missing_firebase_user_as_success(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    seed_user(mongo_db)
    token_verifier.allow(
        "delete-token",
        make_claims(uid="uid-delete", email="delete@example.com", email_verified=True),
    )
    monkeypatch.setattr(account_service, "ensure_firebase_app", lambda: object())

    def raise_not_found(uid):
        raise firebase_auth.UserNotFoundError("User not found")

    monkeypatch.setattr(account_service.firebase_auth, "delete_user", raise_not_found)

    response = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert response.status_code == 200
    assert response.json() == {"deleted": True}
    assert mongo_db.users.find_one({"_id": "uid-delete"}) is None


def test_delete_firebase_failure_is_reported_and_safe_to_retry(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    seed_user(mongo_db)
    token_verifier.allow(
        "delete-token",
        make_claims(uid="uid-delete", email="delete@example.com", email_verified=True),
    )
    attempts = {"count": 0}

    def flaky_delete(uid):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("Firebase temporarily unavailable")
        return "deleted"

    monkeypatch.setattr(account_service, "delete_firebase_user", flaky_delete)

    first = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert first.status_code == 503
    error = first.json()["error"]
    assert error["code"] == "ACCOUNT_DELETION_INCOMPLETE"
    assert error["details"]["retryable"] is True
    assert error["details"]["steps"] == {"mongodb": "deleted", "firebase": "failed"}
    assert "saved data was removed" in error["message"].lower()
    assert mongo_db.users.find_one({"_id": "uid-delete"}) is None

    # Retry with the same still-valid token finishes the deletion without recreating data.
    second = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert second.status_code == 200
    assert second.json() == {"deleted": True}
    assert attempts["count"] == 2
    assert mongo_db.users.find_one({"_id": "uid-delete"}) is None


def test_delete_mongodb_failure_keeps_firebase_user_and_can_retry(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    seed_user(mongo_db)
    token_verifier.allow(
        "delete-token",
        make_claims(uid="uid-delete", email="delete@example.com", email_verified=True),
    )
    firebase_calls = []
    monkeypatch.setattr(
        account_service, "delete_firebase_user", lambda uid: firebase_calls.append(uid) or "deleted"
    )
    original_delete_mongo = account_service.delete_mongo_user_data
    attempts = {"count": 0}

    def flaky_mongo(db, uid):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("Mongo temporarily unavailable")
        return original_delete_mongo(db, uid)

    monkeypatch.setattr(account_service, "delete_mongo_user_data", flaky_mongo)

    first = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert first.status_code == 503
    error = first.json()["error"]
    assert error["code"] == "ACCOUNT_DELETION_INCOMPLETE"
    assert error["details"]["retryable"] is True
    assert error["details"]["steps"] == {"mongodb": "failed", "firebase": "not_attempted"}
    assert "sign-in account is still active" in error["message"].lower()
    assert firebase_calls == []
    assert mongo_db.users.find_one({"_id": "uid-delete"}) is not None

    second = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert second.status_code == 200
    assert second.json() == {"deleted": True}
    assert firebase_calls == ["uid-delete"]
    assert mongo_db.users.find_one({"_id": "uid-delete"}) is None


def test_unverified_user_can_still_delete_account(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    seed_user(mongo_db)
    token_verifier.allow(
        "delete-token",
        make_claims(
            uid="uid-delete",
            email="delete@example.com",
            email_verified=False,
            provider="password",
        ),
    )
    monkeypatch.setattr(account_service, "delete_firebase_user", lambda uid: "deleted")

    response = api_client.delete("/api/me", headers=auth_header("delete-token"))
    assert response.status_code == 200
    assert response.json() == {"deleted": True}
