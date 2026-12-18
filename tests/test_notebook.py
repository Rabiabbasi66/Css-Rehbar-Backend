from datetime import datetime

from fastapi.testclient import TestClient

import app.services.notebook_service as notebook_service
from tests.support import make_claims

MISTAKE = {
    "questionId": "pa-q1",
    "sourceLabel": "Pakistan Affairs • Lesson 1",
    "prompt": "Which constitutional document introduced a bicameral legislature in Pakistan?",
    "chosenOption": "1956 Constitution",
    "correctOption": "1973 Constitution",
    "explanation": "The 1973 Constitution created the Senate alongside the National Assembly.",
}

BOOKMARK = {
    "itemId": "pa-lesson-1",
    "type": "Lesson",
    "title": "From Objectives Resolution (1949) to the 1973 Constitution",
    "subtitle": "Pakistan Affairs • Constitutional Evolution & 1973 Constitution",
}


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def allow_user(token_verifier, token="token-a", uid="uid-a", email="a@example.com", verified=True):
    token_verifier.allow(
        token,
        make_claims(uid=uid, email=email, name="Student A", email_verified=verified),
    )


def allow_two_users(token_verifier) -> None:
    allow_user(token_verifier, token="token-a", uid="uid-a", email="a@example.com")
    allow_user(token_verifier, token="token-b", uid="uid-b", email="b@example.com")


def test_notebook_endpoints_require_verified_user(api_client: TestClient, token_verifier) -> None:
    for method, path in [
        ("GET", "/api/mistakes"),
        ("POST", "/api/mistakes"),
        ("GET", "/api/bookmarks"),
        ("POST", "/api/bookmarks"),
    ]:
        response = api_client.request(method, path, json={} if method == "POST" else None)
        assert response.status_code == 401

    allow_user(token_verifier, token="unverified", verified=False)
    for path in ["/api/mistakes", "/api/bookmarks"]:
        response = api_client.get(path, headers=auth_header("unverified"))
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


def test_mistakes_create_update_list_and_delete(api_client: TestClient, token_verifier, mongo_db) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    empty = api_client.get("/api/mistakes", headers=headers)
    assert empty.status_code == 200
    assert empty.json() == {"mistakes": []}

    created = api_client.post("/api/mistakes", headers=headers, json=MISTAKE)
    assert created.status_code == 200
    mistakes = created.json()["mistakes"]
    assert len(mistakes) == 1
    entry = mistakes[0]
    assert entry["id"]
    assert entry["questionId"] == "pa-q1"
    assert entry["sourceLabel"] == MISTAKE["sourceLabel"]
    assert entry["prompt"] == MISTAKE["prompt"]
    assert entry["chosenOption"] == MISTAKE["chosenOption"]
    assert entry["correctOption"] == MISTAKE["correctOption"]
    assert entry["explanation"] == MISTAKE["explanation"]
    datetime.fromisoformat(entry["recordedAt"].replace("Z", "+00:00"))
    stored = mongo_db.mistakes.find_one({"uid": "uid-a"})
    assert stored["questionId"] == "pa-q1"

    # Same question again replaces the old entry instead of duplicating it.
    updated_payload = {
        **MISTAKE,
        "chosenOption": "1962 Constitution",
        "explanation": "Updated explanation.",
    }
    updated = api_client.post("/api/mistakes", headers=headers, json=updated_payload)
    updated_list = updated.json()["mistakes"]
    assert len(updated_list) == 1
    assert updated_list[0]["id"] == entry["id"]
    assert updated_list[0]["chosenOption"] == "1962 Constitution"
    assert updated_list[0]["explanation"] == "Updated explanation."

    second_payload = {
        **MISTAKE,
        "questionId": "pa-q2",
        "prompt": "What did the 18th Amendment abolish?",
    }
    second = api_client.post("/api/mistakes", headers=headers, json=second_payload)
    assert len(second.json()["mistakes"]) == 2
    assert second.json()["mistakes"][0]["questionId"] == "pa-q2"

    removed = api_client.delete(f"/api/mistakes/{entry['id']}", headers=headers)
    assert removed.status_code == 200
    assert [item["questionId"] for item in removed.json()["mistakes"]] == ["pa-q2"]

    missing = api_client.delete("/api/mistakes/does-not-exist", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "MISTAKE_NOT_FOUND"


def test_mistakes_validation_and_size_limits(api_client: TestClient, token_verifier) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    missing_field = {key: value for key, value in MISTAKE.items() if key != "prompt"}
    response = api_client.post("/api/mistakes", headers=headers, json=missing_field)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    empty_prompt = api_client.post(
        "/api/mistakes", headers=headers, json={**MISTAKE, "prompt": "   "}
    )
    assert empty_prompt.status_code == 422

    overlong_prompt = api_client.post(
        "/api/mistakes", headers=headers, json={**MISTAKE, "prompt": "x" * 1001}
    )
    assert overlong_prompt.status_code == 422

    bad_question_id = api_client.post(
        "/api/mistakes", headers=headers, json={**MISTAKE, "questionId": "bad id"}
    )
    assert bad_question_id.status_code == 422

    extra_owner_field = api_client.post(
        "/api/mistakes", headers=headers, json={**MISTAKE, "uid": "uid-b"}
    )
    assert extra_owner_field.status_code == 422

    huge_body = api_client.post(
        "/api/mistakes",
        headers=headers,
        content='{"prompt":"' + ("a" * (70 * 1024)) + '"}',
    )
    assert huge_body.status_code == 413
    assert huge_body.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_user_a_cannot_read_or_change_user_b_mistakes(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    allow_two_users(token_verifier)
    a_headers = auth_header("token-a")
    b_headers = auth_header("token-b")

    b_created = api_client.post("/api/mistakes", headers=b_headers, json=MISTAKE)
    b_mistake = b_created.json()["mistakes"][0]
    assert b_mistake["questionId"] == "pa-q1"

    # User A cannot see B's mistake.
    a_list = api_client.get("/api/mistakes", headers=a_headers)
    assert a_list.status_code == 200
    assert a_list.json() == {"mistakes": []}

    # User A cannot delete B's mistake by using its id.
    a_delete = api_client.delete(f"/api/mistakes/{b_mistake['id']}", headers=a_headers)
    assert a_delete.status_code == 404
    assert a_delete.json()["error"]["code"] == "MISTAKE_NOT_FOUND"
    assert mongo_db.mistakes.count_documents({"uid": "uid-b"}) == 1

    # User A logging the same question creates an independent record for A.
    a_created = api_client.post(
        "/api/mistakes",
        headers=a_headers,
        json={**MISTAKE, "chosenOption": "A's answer"},
    )
    a_mistake = a_created.json()["mistakes"][0]
    assert a_mistake["id"] != b_mistake["id"]
    assert a_mistake["chosenOption"] == "A's answer"

    # B's entry is unchanged and A cannot delete it using A's id either.
    b_list = api_client.get("/api/mistakes", headers=b_headers)
    assert len(b_list.json()["mistakes"]) == 1
    assert b_list.json()["mistakes"][0]["chosenOption"] == MISTAKE["chosenOption"]
    api_client.delete(f"/api/mistakes/{a_mistake['id']}", headers=b_headers)
    assert mongo_db.mistakes.count_documents({"uid": "uid-a"}) == 1
    assert mongo_db.mistakes.count_documents({"uid": "uid-b"}) == 1


def test_mistakes_are_pruned_to_per_user_limit(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
) -> None:
    monkeypatch.setattr(notebook_service, "MAX_MISTAKES_PER_USER", 2)
    allow_user(token_verifier)
    headers = auth_header("token-a")
    for index in range(3):
        response = api_client.post(
            "/api/mistakes",
            headers=headers,
            json={**MISTAKE, "questionId": f"q-{index}", "prompt": f"Question {index}"},
        )
        assert response.status_code == 200
    # Ensure timestamps differ enough for ordering/pruning; with equal timestamps
    # deterministic tie-breaking still prunes to the configured maximum.
    assert mongo_db.mistakes.count_documents({"uid": "uid-a"}) == 2
    assert len(api_client.get("/api/mistakes", headers=headers).json()["mistakes"]) == 2


def test_bookmarks_toggle_list_delete_and_validate(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    assert api_client.get("/api/bookmarks", headers=headers).json() == {"bookmarks": []}

    added = api_client.post("/api/bookmarks", headers=headers, json=BOOKMARK)
    assert added.status_code == 200
    added_body = added.json()
    assert added_body["bookmarked"] is True
    bookmarks = added_body["bookmarks"]
    assert len(bookmarks) == 1
    bookmark = bookmarks[0]
    assert bookmark["id"] == "pa-lesson-1"
    assert bookmark["itemId"] == "pa-lesson-1"
    assert bookmark["type"] == "Lesson"
    assert bookmark["title"] == BOOKMARK["title"]
    assert bookmark["subtitle"] == BOOKMARK["subtitle"]
    datetime.fromisoformat(bookmark["savedAt"].replace("Z", "+00:00"))
    assert mongo_db.bookmarks.count_documents({"uid": "uid-a"}) == 1

    # Posting the same item again toggles it off.
    removed = api_client.post("/api/bookmarks", headers=headers, json=BOOKMARK)
    assert removed.status_code == 200
    assert removed.json() == {"bookmarked": False, "bookmarks": []}
    assert mongo_db.bookmarks.count_documents({"uid": "uid-a"}) == 0

    # Direct DELETE also works for a saved item.
    api_client.post("/api/bookmarks", headers=headers, json=BOOKMARK)
    deleted = api_client.delete("/api/bookmarks/pa-lesson-1", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json() == {"bookmarks": []}
    missing = api_client.delete("/api/bookmarks/pa-lesson-1", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "BOOKMARK_NOT_FOUND"

    invalid_type = api_client.post(
        "/api/bookmarks", headers=headers, json={**BOOKMARK, "type": "Unknown"}
    )
    assert invalid_type.status_code == 422
    missing_title = api_client.post(
        "/api/bookmarks", headers=headers, json={**BOOKMARK, "title": " "}
    )
    assert missing_title.status_code == 422
    overlong_title = api_client.post(
        "/api/bookmarks", headers=headers, json={**BOOKMARK, "title": "x" * 201}
    )
    assert overlong_title.status_code == 422
    extra_owner = api_client.post(
        "/api/bookmarks", headers=headers, json={**BOOKMARK, "uid": "uid-b"}
    )
    assert extra_owner.status_code == 422


def test_user_a_cannot_read_or_change_user_b_bookmarks(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    allow_two_users(token_verifier)
    a_headers = auth_header("token-a")
    b_headers = auth_header("token-b")

    api_client.post("/api/bookmarks", headers=b_headers, json=BOOKMARK)
    assert mongo_db.bookmarks.count_documents({"uid": "uid-b"}) == 1

    # A cannot read B's bookmark.
    assert api_client.get("/api/bookmarks", headers=a_headers).json() == {"bookmarks": []}

    # A cannot delete B's bookmark with DELETE.
    a_delete = api_client.delete("/api/bookmarks/pa-lesson-1", headers=a_headers)
    assert a_delete.status_code == 404
    assert mongo_db.bookmarks.count_documents({"uid": "uid-b"}) == 1

    # A bookmarking the same item only creates/toggles A's own record.
    a_added = api_client.post("/api/bookmarks", headers=a_headers, json=BOOKMARK)
    assert a_added.json()["bookmarked"] is True
    assert len(a_added.json()["bookmarks"]) == 1
    assert mongo_db.bookmarks.count_documents({"uid": "uid-a"}) == 1
    assert mongo_db.bookmarks.count_documents({"uid": "uid-b"}) == 1

    # Toggling it off as A leaves B's bookmark intact.
    a_removed = api_client.post("/api/bookmarks", headers=a_headers, json=BOOKMARK)
    assert a_removed.json()["bookmarked"] is False
    assert api_client.get("/api/bookmarks", headers=b_headers).json()["bookmarks"][0]["id"] == "pa-lesson-1"
    assert mongo_db.bookmarks.count_documents({"uid": "uid-b"}) == 1
