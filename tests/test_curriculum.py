from fastapi.testclient import TestClient

from app.services.curriculum_service import seed_curriculum
from tests.support import make_claims


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def allow_user(token_verifier, token="token-a", uid="uid-a", email="a@example.com", verified=True):
    token_verifier.allow(
        token,
        make_claims(uid=uid, email=email, name="Student A", email_verified=verified),
    )


def test_seed_curriculum_loads_sample_content_idempotently(mongo_db) -> None:
    first = seed_curriculum(mongo_db)
    assert first == {"subjects": 3, "removed": 0}
    assert mongo_db.curriculum_subjects.count_documents({}) == 3

    second = seed_curriculum(mongo_db)
    assert second == {"subjects": 3, "removed": 0}
    assert mongo_db.curriculum_subjects.count_documents({}) == 3

    pakistan_affairs = mongo_db.curriculum_subjects.find_one({"_id": "pakistan-affairs"})
    assert pakistan_affairs["code"] == "CE-05"
    assert len(pakistan_affairs["topics"]) == 2
    lesson = pakistan_affairs["topics"][0]["lessons"][0]
    assert lesson["id"] == "pa-lesson-1"
    assert lesson["quiz"][0]["id"] == "pa-q1"
    assert lesson["quiz"][0]["correctIndex"] == 2
    assert lesson["quiz"][0]["explanation"]

    # A stale seeded subject is removed, while non-seeded content is untouched.
    mongo_db.curriculum_subjects.insert_one(
        {"_id": "old-seed", "seedKey": "default-curriculum", "order": 99, "title": "Old"}
    )
    mongo_db.curriculum_subjects.insert_one(
        {"_id": "custom-subject", "title": "Custom", "topics": []}
    )
    third = seed_curriculum(mongo_db)
    assert third == {"subjects": 3, "removed": 1}
    assert mongo_db.curriculum_subjects.find_one({"_id": "old-seed"}) is None
    assert mongo_db.curriculum_subjects.find_one({"_id": "custom-subject"}) is not None


def test_curriculum_requires_verified_user(api_client: TestClient, token_verifier) -> None:
    response = api_client.get("/api/curriculum")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    allow_user(token_verifier, token="unverified", verified=False)
    response = api_client.get("/api/curriculum", headers=auth_header("unverified"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


def test_get_curriculum_returns_ordered_seeded_subjects(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    seed_curriculum(mongo_db)
    # Custom non-seeded subject sorts last with a higher order value.
    mongo_db.curriculum_subjects.insert_one(
        {"_id": "custom-subject", "order": 99, "title": "Custom", "topics": []}
    )
    allow_user(token_verifier)

    response = api_client.get("/api/curriculum", headers=auth_header("token-a"))
    assert response.status_code == 200
    subjects = response.json()["subjects"]
    assert [subject["id"] for subject in subjects[:3]] == [
        "pakistan-affairs",
        "english-precis",
        "general-science-ability",
    ]
    assert subjects[-1]["id"] == "custom-subject"

    pakistan_affairs = subjects[0]
    assert set(pakistan_affairs.keys()) == {"id", "code", "title", "topics"}
    assert "seedKey" not in pakistan_affairs
    assert "order" not in pakistan_affairs
    topic = pakistan_affairs["topics"][0]
    assert topic["id"] == "pa-constitutional"
    assert len(topic["lessons"]) == 2
    quiz = topic["lessons"][0]["quiz"]
    assert quiz[0]["id"] == "pa-q1"
    assert quiz[0]["correctIndex"] == 2
    assert quiz[0]["explanation"]
    assert subjects[1]["topics"][0]["lessons"][0]["quiz"][0]["id"] == "ep-q1"
    assert subjects[2]["topics"][0]["lessons"][0]["quiz"][0]["id"] == "gsa-q1"


def test_get_curriculum_returns_empty_list_before_seed(
    api_client: TestClient, token_verifier
) -> None:
    allow_user(token_verifier)
    response = api_client.get("/api/curriculum", headers=auth_header("token-a"))
    assert response.status_code == 200
    assert response.json() == {"subjects": []}


def _ca_note(note_id, **overrides):
    note = {
        "_id": note_id,
        "subject": "Current Affairs",
        "status": "ai_draft",
        "title": f"Note {note_id}",
        "body": "Draft body.",
        "keyPoints": ["Point one"],
        "citations": [
            {"title": "Economic Survey of Pakistan", "year": 2025, "url": "https://example.pk"}
        ],
        "sourceScope": "production_ok",
        "updatedAt": "2026-01-01T00:00:00Z",
    }
    note.update(overrides)
    return note


def test_current_affairs_requires_verified_user(api_client: TestClient, token_verifier) -> None:
    response = api_client.get("/api/current-affairs")
    assert response.status_code == 401

    allow_user(token_verifier, token="unverified", verified=False)
    response = api_client.get("/api/current-affairs", headers=auth_header("unverified"))
    assert response.status_code == 403


def test_current_affairs_lists_only_dated_official_notes(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    mongo_db.study_notes.insert_many(
        [
            _ca_note("ca-ok"),
            # Production mode (APP_MODE=production in tests) hides personal_only.
            _ca_note("ca-personal", sourceScope="personal_only"),
            # Notes without a dated citation are never shown as current affairs.
            _ca_note("ca-undated", citations=[{"title": "Undated source"}]),
            _ca_note("ca-other-subject", subject="Pakistan Affairs"),
            _ca_note("ca-not-draft", status="not_found"),
        ]
    )
    allow_user(token_verifier)

    response = api_client.get("/api/current-affairs", headers=auth_header("token-a"))
    assert response.status_code == 200
    articles = response.json()["articles"]
    assert [article["id"] for article in articles] == ["ca-ok"]
    article = articles[0]
    assert article["title"] == "Note ca-ok"
    assert article["source"] == "Economic Survey of Pakistan"
    assert article["date"] == "2025"
    assert article["mcqs"] == []


def test_current_affairs_empty_when_no_real_sources(
    api_client: TestClient, token_verifier
) -> None:
    allow_user(token_verifier)
    response = api_client.get("/api/current-affairs", headers=auth_header("token-a"))
    assert response.status_code == 200
    assert response.json() == {"articles": []}
