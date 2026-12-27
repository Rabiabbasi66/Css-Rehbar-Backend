from datetime import datetime, timedelta, timezone

import mongomock
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_database
from app.errors import AppError
from app.main import create_app
from app.services import test_service
from app.services.test_service import allocate_grand_counts, score_questions
from tests.support import make_claims

VALID_SELECTION = [
    "international-relations",
    "physics",
    "public-administration",
    "constitutional-law",
]

DEFAULT_POOL = {
    "General Science & Ability": 60,
    "English Precis & Composition": 50,
    "Pakistan Affairs": 50,
    "Islamic Studies / Ethics": 20,
    "Urdu Literature": 20,
    "English Essay": 30,
    "Current Affairs": 30,
    "International Relations": 30,
    "Physics": 30,
    "Public Administration": 30,
    "Constitutional Law": 30,
}


def auth_header(token: str = "token-a") -> dict:
    return {"Authorization": f"Bearer {token}"}


def make_app(db, **overrides):
    values = {
        "_env_file": None,
        "app_mode": "production",
        "cors_origins": "http://localhost:5173",
        "rate_limit_enabled": False,
        "storage_backend": "mongodb",
    }
    values.update(overrides)
    settings = Settings(**values)
    app = create_app(settings)
    app.dependency_overrides[get_database] = lambda: db
    return app


def allow_user(
    token_verifier,
    token="token-a",
    uid="uid-a",
    email="student@example.com",
    verified=True,
):
    token_verifier.allow(
        token,
        make_claims(uid=uid, email=email, name="Student A", email_verified=verified),
    )


def seed_user(
    db,
    uid="uid-a",
    email="student@example.com",
    created_at=None,
    settings=None,
):
    created = created_at or datetime.now(timezone.utc)
    db.users.insert_one(
        {
            "_id": uid,
            "uid": uid,
            "email": email,
            "name": "Student A",
            "role": "student",
            "emailVerified": True,
            "createdAt": created,
            "settings": settings or {},
        }
    )


def user_joined_days_ago(days: int, extra_hours: int = 1) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days, hours=extra_hours)


def seed_approved_mcqs(db, pool=None, correct_index=0):
    pool = dict(DEFAULT_POOL if pool is None else pool)
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    documents = []
    counter = 0
    for subject, count in pool.items():
        for index in range(count):
            counter += 1
            mcq_id = f"mcq-{counter:04d}"
            documents.append(
                {
                    "_id": mcq_id,
                    "id": mcq_id,
                    "subject": subject,
                    "year": 2025,
                    "prompt": f"{subject}: sample question {index + 1}?",
                    "options": ["Option A", "Option B", "Option C", "Option D"],
                    "correctIndex": correct_index,
                    "status": "approved",
                    "createdAt": base + timedelta(seconds=counter),
                }
            )
    if documents:
        db.admin_mcqs.insert_many(documents)
    return documents


def start_attempt(client, token="token-a", exam_type="mpt"):
    return client.post(
        "/api/tests/attempts",
        headers=auth_header(token),
        json={"examType": exam_type},
    )


def test_tests_require_authentication_and_verified_email(api_client: TestClient, token_verifier):
    response = api_client.get("/api/tests/overview")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    allow_user(token_verifier, token="unverified", verified=False)
    for method, path in (
        ("GET", "/api/tests/overview"),
        ("GET", "/api/tests/history"),
        ("POST", "/api/tests/attempts"),
        ("PUT", "/api/tests/dev-override"),
    ):
        response = api_client.request(
            method, path, headers=auth_header("unverified"), json={"examType": "mpt", "mode": "auto"}
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


def test_overview_exposes_official_mpt_defaults_and_server_config(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(0))
    allow_user(token_verifier)

    response = api_client.get("/api/tests/overview", headers=auth_header())
    assert response.status_code == 200
    body = response.json()

    mpt = body["config"]["mpt"]
    assert mpt["totalQuestions"] == 200
    assert mpt["durationMinutes"] == 200
    assert mpt["totalMarks"] == 200
    assert mpt["passMark"] == 66
    assert mpt["marksPerCorrect"] == 1
    assert mpt["negativeMarking"] == 0
    assert [(s["id"], s["count"]) for s in mpt["sections"]] == [
        ("general-abilities", 60),
        ("english", 50),
        ("general-knowledge", 50),
        ("islamic-studies", 20),
        ("urdu", 20),
    ]

    grand = body["config"]["grand"]
    assert grand["totalQuestions"] == 100
    assert grand["totalMarks"] == 100
    assert grand["passMark"] == 40
    assert grand["negativeMarking"] == 0

    assert body["unlock"] == {
        "mockTestUnlockDays": 7,
        "mockTestIntervalDays": 7,
        "grandTestUnlockDays": 90,
    }
    eligibility = body["eligibility"]
    assert eligibility["daysSinceJoined"] == 0
    assert eligibility["mockTestUnlocked"] is False
    assert eligibility["grandTestUnlocked"] is False
    assert eligibility["mockLockReason"] == "signup"
    assert eligibility["grandLockReason"] == "signup"
    assert eligibility["nextMockUnlockDate"]
    assert eligibility["grandTestUnlockDate"]
    assert eligibility["mockDaysRemaining"] == 7
    assert eligibility["grandDaysRemaining"] == 90
    assert eligibility["devOverrideEnabled"] is False
    assert eligibility["devOverride"] == "auto"

    assert body["activeAttempts"] == {"mpt": None, "grand": None}
    assert body["weakAreas"] == {
        "sectionIds": [],
        "subjectIds": [],
        "effectiveWeakSubjectIds": [],
    }
    assert body["grandSelection"]["valid"] is False
    assert body["grandSelection"]["selectedOptionalIds"] == []

    dev_override = api_client.put(
        "/api/tests/dev-override",
        headers=auth_header(),
        json={"mode": "force-unlocked"},
    )
    assert dev_override.status_code == 403
    assert dev_override.json()["error"]["code"] == "DEV_OVERRIDE_DISABLED"


def test_unlock_rules_use_server_created_at_for_mocks_weekly_and_grand(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, uid="uid-a", created_at=user_joined_days_ago(3))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier, token="token-a", uid="uid-a")

    early = api_client.get("/api/tests/overview", headers=auth_header("token-a"))
    early_body = early.json()
    assert early_body["eligibility"]["daysSinceJoined"] == 3
    assert early_body["eligibility"]["mockTestUnlocked"] is False
    assert early_body["eligibility"]["mockLockReason"] == "signup"
    assert early_body["eligibility"]["mockDaysRemaining"] == 4
    assert early_body["eligibility"]["grandDaysRemaining"] == 87

    locked_mpt = start_attempt(api_client, "token-a")
    assert locked_mpt.status_code == 403
    assert locked_mpt.json()["error"]["code"] == "EXAM_LOCKED"
    assert locked_mpt.json()["error"]["details"]["reason"] == "signup"
    assert locked_mpt.json()["error"]["details"]["examType"] == "mpt"

    locked_grand = start_attempt(api_client, "token-a", "grand")
    assert locked_grand.status_code == 403
    assert locked_grand.json()["error"]["code"] == "EXAM_LOCKED"
    assert locked_grand.json()["error"]["details"]["reason"] == "signup"

    seed_user(mongo_db, uid="uid-b", email="b@example.com", created_at=user_joined_days_ago(7))
    allow_user(token_verifier, token="token-b", uid="uid-b", email="b@example.com")
    day_seven = api_client.get("/api/tests/overview", headers=auth_header("token-b")).json()
    assert day_seven["eligibility"]["mockTestUnlocked"] is True
    assert day_seven["eligibility"]["mockLockReason"] is None
    assert day_seven["eligibility"]["grandTestUnlocked"] is False

    seed_user(mongo_db, uid="uid-c", email="c@example.com", created_at=user_joined_days_ago(91))
    allow_user(token_verifier, token="token-c", uid="uid-c", email="c@example.com")
    day_ninety = api_client.get("/api/tests/overview", headers=auth_header("token-c")).json()
    assert day_ninety["eligibility"]["grandTestUnlocked"] is True
    assert day_ninety["eligibility"]["grandLockReason"] is None

    no_subjects = start_attempt(api_client, "token-c", "grand")
    assert no_subjects.status_code == 409
    assert no_subjects.json()["error"]["code"] == "GRAND_TEST_SUBJECTS_REQUIRED"


def test_weekly_mock_cooldown_unlocks_after_interval(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)

    started = start_attempt(api_client)
    assert started.status_code == 200
    submitted = api_client.post(
        f"/api/tests/attempts/{started.json()['attempt']['id']}/submit",
        headers=auth_header(),
        json={},
    )
    assert submitted.status_code == 200

    overview = api_client.get("/api/tests/overview", headers=auth_header()).json()
    assert overview["eligibility"]["mockTestUnlocked"] is False
    assert overview["eligibility"]["mockLockReason"] == "cooldown"
    assert overview["eligibility"]["nextMockUnlockDate"]
    assert overview["eligibility"]["mockCooldownUntil"]
    assert overview["eligibility"]["mockDaysRemaining"] >= 6

    blocked = start_attempt(api_client)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["details"]["reason"] == "cooldown"
    assert "7 days after your last MPT" in blocked.json()["error"]["message"]

    future = datetime.now(timezone.utc) + timedelta(days=7, minutes=1)
    monkeypatch.setattr(test_service, "utc_now", lambda: future)
    unlocked = api_client.get("/api/tests/overview", headers=auth_header()).json()
    assert unlocked["eligibility"]["mockTestUnlocked"] is True
    assert unlocked["eligibility"]["mockLockReason"] is None
    assert unlocked["eligibility"]["nextMockUnlockDate"] is None

    next_attempt = start_attempt(api_client)
    assert next_attempt.status_code == 200
    assert next_attempt.json()["resumed"] is False
    assert next_attempt.json()["attempt"]["id"] != started.json()["attempt"]["id"]


def test_start_mpt_never_sends_answers_and_server_autosave_resume_submit_and_history(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)
    allow_user(token_verifier, token="token-b", uid="uid-b", email="b@example.com")

    started = start_attempt(api_client)
    assert started.status_code == 200
    body = started.json()
    assert body["resumed"] is False
    attempt = body["attempt"]
    attempt_id = attempt["id"]
    assert attempt["status"] == "in_progress"
    assert attempt["examType"] == "mpt"
    assert len(attempt["questions"]) == 200
    assert attempt["rules"]["passMark"] == 66
    assert attempt["rules"]["negativeMarking"] == 0
    assert attempt["answers"] == {}
    assert attempt["flaggedIds"] == []
    assert attempt["currentIndex"] == 0
    assert "correctIndex" not in started.text
    assert "mcqId" not in started.text

    questions = attempt["questions"]
    assert [q["number"] for q in questions] == list(range(1, 201))
    assert len({q["id"] for q in questions}) == 200
    assert len({q["prompt"] for q in questions}) == 200
    section_counts = {}
    for question in questions:
        section_counts[question["sectionId"]] = section_counts.get(question["sectionId"], 0) + 1
        assert "correctIndex" not in question
        assert "mcqId" not in question
    assert section_counts == {
        "general-abilities": 60,
        "english": 50,
        "general-knowledge": 50,
        "islamic-studies": 20,
        "urdu": 20,
    }
    started_at = datetime.fromisoformat(attempt["startedAt"].replace("Z", "+00:00"))
    expires_at = datetime.fromisoformat(attempt["expiresAt"].replace("Z", "+00:00"))
    assert int((expires_at - started_at).total_seconds()) == 12000
    stored = mongo_db.exam_attempts.find_one({"_id": attempt_id})
    assert stored["status"] == "in_progress"
    assert all("correctIndex" in question for question in stored["questions"])

    resumed = start_attempt(api_client)
    assert resumed.status_code == 200
    assert resumed.json()["resumed"] is True
    assert resumed.json()["attempt"]["id"] == attempt_id
    assert "correctIndex" not in resumed.text

    saved = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-1": 0, "q-2": 1}, "flaggedIds": ["q-1"], "currentIndex": 5},
    )
    assert saved.status_code == 200
    saved_attempt = saved.json()["attempt"]
    assert saved_attempt["status"] == "in_progress"
    assert saved_attempt["answers"] == {"q-1": 0, "q-2": 1}
    assert saved_attempt["flaggedIds"] == ["q-1"]
    assert saved_attempt["currentIndex"] == 5
    assert "questions" not in saved_attempt
    assert saved_attempt["lastSavedAt"]

    reloaded = api_client.get(f"/api/tests/attempts/{attempt_id}", headers=auth_header())
    assert reloaded.status_code == 200
    reloaded_attempt = reloaded.json()["attempt"]
    assert reloaded_attempt["answers"] == {"q-1": 0, "q-2": 1}
    assert reloaded_attempt["flaggedIds"] == ["q-1"]
    assert reloaded_attempt["currentIndex"] == 5
    assert len(reloaded_attempt["questions"]) == 200
    assert "correctIndex" not in reloaded.text

    bad_question = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-999": 0}, "flaggedIds": [], "currentIndex": 0},
    )
    assert bad_question.status_code == 422
    assert bad_question.json()["error"]["code"] == "INVALID_ATTEMPT_PROGRESS"

    bad_option = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-1": 9}, "flaggedIds": [], "currentIndex": 0},
    )
    assert bad_option.status_code == 422
    assert bad_option.json()["error"]["code"] == "INVALID_ATTEMPT_PROGRESS"

    bad_index = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {}, "flaggedIds": [], "currentIndex": 200},
    )
    assert bad_index.status_code == 422
    assert bad_index.json()["error"]["code"] == "INVALID_ATTEMPT_PROGRESS"

    extra_field = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {}, "flaggedIds": [], "currentIndex": 0, "extra": True},
    )
    assert extra_field.status_code == 422
    assert extra_field.json()["error"]["code"] == "VALIDATION_ERROR"

    for method, path, payload in (
        ("GET", f"/api/tests/attempts/{attempt_id}", None),
        (
            "PATCH",
            f"/api/tests/attempts/{attempt_id}",
            {"answers": {"q-1": 0}, "flaggedIds": [], "currentIndex": 0},
        ),
        ("POST", f"/api/tests/attempts/{attempt_id}/submit", {}),
    ):
        foreign = api_client.request(
            method, path, headers=auth_header("token-b"), json=payload
        )
        assert foreign.status_code == 404
        assert foreign.json()["error"]["code"] == "ATTEMPT_NOT_FOUND"

    submitted = api_client.post(
        f"/api/tests/attempts/{attempt_id}/submit",
        headers=auth_header(),
        json={},
    )
    assert submitted.status_code == 200
    assert "correctIndex" not in submitted.text
    result_attempt = submitted.json()["attempt"]
    assert result_attempt["status"] == "submitted"
    assert result_attempt["autoSubmitted"] is False
    assert result_attempt["submittedAt"]
    assert "questions" not in result_attempt
    result = result_attempt["result"]
    assert result["totalScore"] == 1
    assert result["totalPossible"] == 200
    assert result["passMark"] == 66
    assert result["passed"] is False
    assert result["totalAttempted"] == 2
    assert result["totalCorrect"] == 1
    assert result["totalWrong"] == 1
    assert len(result["sections"]) == 5
    assert len(result["weakAreas"]) == 5

    again = api_client.post(
        f"/api/tests/attempts/{attempt_id}/submit",
        headers=auth_header(),
        json={"answers": {f"q-{number}": 0 for number in range(1, 201)}},
    )
    assert again.status_code == 200
    assert again.json()["attempt"]["result"]["totalAttempted"] == 2

    patch_after_submit = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {}, "flaggedIds": [], "currentIndex": 0},
    )
    assert patch_after_submit.status_code == 200
    assert patch_after_submit.json()["attempt"]["status"] == "submitted"

    fetched = api_client.get(f"/api/tests/attempts/{attempt_id}", headers=auth_header())
    assert fetched.status_code == 200
    assert fetched.json()["attempt"]["status"] == "submitted"

    history = api_client.get("/api/tests/history", headers=auth_header())
    assert history.status_code == 200
    items = history.json()["attempts"]
    assert len(items) == 1
    assert items[0]["id"] == attempt_id
    assert items[0]["result"]["sections"] == result["sections"]
    assert items[0]["result"]["weakAreas"] == result["weakAreas"]

    other_history = api_client.get("/api/tests/history", headers=auth_header("token-b"))
    assert other_history.json()["attempts"] == []

    weak_doc = mongo_db.weak_areas.find_one({"_id": "uid-a"})
    assert weak_doc["weakSectionIds"] == [
        "general-abilities",
        "english",
        "general-knowledge",
        "islamic-studies",
        "urdu",
    ]
    overview = api_client.get("/api/tests/overview", headers=auth_header()).json()
    assert overview["weakAreas"]["sectionIds"] == weak_doc["weakSectionIds"]
    assert "general-science-ability" in overview["weakAreas"]["effectiveWeakSubjectIds"]


def test_negative_marking_setting_changes_server_scoring(token_verifier, mongo_db):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)
    app = make_app(
        mongo_db,
        mpt_negative_marking=0.25,
        mpt_pass_mark=66,
    )

    with TestClient(app) as client:
        overview = client.get("/api/tests/overview", headers=auth_header()).json()
        assert overview["config"]["mpt"]["negativeMarking"] == 0.25
        started = start_attempt(client)
        assert started.status_code == 200
        attempt_id = started.json()["attempt"]["id"]
        answers = {}
        for number in range(1, 67):
            answers[f"q-{number}"] = 0
        for number in range(67, 93):
            answers[f"q-{number}"] = 1
        submitted = client.post(
            f"/api/tests/attempts/{attempt_id}/submit",
            headers=auth_header(),
            json={"answers": answers},
        )
        assert submitted.status_code == 200
        result = submitted.json()["attempt"]["result"]
        assert result["totalCorrect"] == 66
        assert result["totalWrong"] == 26
        assert result["totalAttempted"] == 92
        assert result["totalScore"] == 59.5
        assert result["passed"] is False
        general = next(section for section in result["sections"] if section["id"] == "general-abilities")
        english = next(section for section in result["sections"] if section["id"] == "english")
        assert general["score"] == 60
        assert general["percent"] == 100
        assert english["score"] == 0
        assert english["percent"] == 0
        assert [section["id"] for section in result["weakAreas"]] == [
            "english",
            "general-knowledge",
            "islamic-studies",
            "urdu",
        ]

    default_rules = {
        "passMark": 66,
        "marksPerCorrect": 1,
        "negativeMarking": 0,
        "weakAreaThresholdPercent": 45,
        "totalMarks": 200,
        "sections": [
            {"id": "s1", "name": "Section 1", "count": 2},
            {"id": "s2", "name": "Section 2", "count": 2},
        ],
    }
    questions = [
        {"id": "q-1", "sectionId": "s1", "options": ["a", "b"], "correctIndex": 0},
        {"id": "q-2", "sectionId": "s1", "options": ["a", "b"], "correctIndex": 0},
        {"id": "q-3", "sectionId": "s2", "options": ["a", "b"], "correctIndex": 0},
        {"id": "q-4", "sectionId": "s2", "options": ["a", "b"], "correctIndex": 0},
    ]
    scored = score_questions(questions, {"q-1": 0, "q-2": 1}, default_rules)
    assert scored["totalScore"] == 1
    assert scored["totalCorrect"] == 1
    assert scored["totalWrong"] == 1
    assert scored["totalAttempted"] == 2
    assert scored["sections"][0]["score"] == 1
    assert scored["sections"][0]["percent"] == 50
    assert scored["sections"][1]["score"] == 0


def test_expired_attempt_autofinalizes_and_ignores_late_answers(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)

    started = start_attempt(api_client)
    assert started.status_code == 200
    attempt_id = started.json()["attempt"]["id"]
    saved = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-1": 0, "q-2": 1}, "flaggedIds": [], "currentIndex": 1},
    )
    assert saved.status_code == 200

    future = datetime.now(timezone.utc) + timedelta(hours=5)
    monkeypatch.setattr(test_service, "utc_now", lambda: future)

    late_patch = api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-3": 0}, "flaggedIds": [], "currentIndex": 2},
    )
    assert late_patch.status_code == 200
    attempt = late_patch.json()["attempt"]
    assert attempt["status"] == "submitted"
    assert attempt["autoSubmitted"] is True
    result = attempt["result"]
    assert result["autoSubmitted"] is True
    assert result["totalAttempted"] == 2
    assert result["totalCorrect"] == 1
    assert result["totalScore"] == 1
    assert attempt["submittedAt"]

    late_submit = api_client.post(
        f"/api/tests/attempts/{attempt_id}/submit",
        headers=auth_header(),
        json={"answers": {f"q-{number}": 0 for number in range(1, 201)}},
    )
    assert late_submit.status_code == 200
    assert late_submit.json()["attempt"]["result"]["totalAttempted"] == 2
    assert late_submit.json()["attempt"]["autoSubmitted"] is True


def test_start_after_expiry_returns_auto_submitted_result(
    api_client: TestClient, token_verifier, mongo_db, monkeypatch
):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)

    started = start_attempt(api_client)
    assert started.status_code == 200
    attempt_id = started.json()["attempt"]["id"]
    api_client.patch(
        f"/api/tests/attempts/{attempt_id}",
        headers=auth_header(),
        json={"answers": {"q-1": 0}, "flaggedIds": [], "currentIndex": 0},
    )
    future = datetime.now(timezone.utc) + timedelta(hours=5)
    monkeypatch.setattr(test_service, "utc_now", lambda: future)

    response = start_attempt(api_client)
    assert response.status_code == 200
    body = response.json()
    assert body["resumed"] is False
    assert body["attempt"]["id"] == attempt_id
    assert body["attempt"]["status"] == "submitted"
    assert body["attempt"]["autoSubmitted"] is True
    assert body["attempt"]["result"]["totalAttempted"] == 1
    assert body["attempt"]["result"]["totalCorrect"] == 1
    assert mongo_db.exam_attempts.count_documents({"uid": "uid-a"}) == 1


def test_shortage_returns_clear_error_without_repeating_or_creating_attempt(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(10))
    pool = {
        "General Science & Ability": 60,
        "English Precis & Composition": 50,
        "Pakistan Affairs": 50,
        "Islamic Studies / Ethics": 20,
        "Urdu Literature": 5,
    }
    seed_approved_mcqs(mongo_db, pool)
    allow_user(token_verifier)

    response = start_attempt(api_client)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "INSUFFICIENT_APPROVED_QUESTIONS"
    assert "Not enough approved questions" in error["message"]
    assert "Urdu needs 20 approved MCQs but only 5 available" in error["message"]
    assert "never repeated" in error["message"]
    assert error["details"] == {
        "examType": "mpt",
        "shortages": [
            {
                "sectionId": "urdu",
                "sectionName": "Urdu",
                "required": 20,
                "available": 5,
            }
        ],
    }
    assert mongo_db.exam_attempts.count_documents({}) == 0


def test_grand_test_validates_selection_uses_approved_only_and_weights_weak_subjects(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(100))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)
    mongo_db.weak_areas.insert_one(
        {
            "_id": "uid-a",
            "uid": "uid-a",
            "weakSectionIds": ["general-abilities"],
            "weakSubjectIds": [],
        }
    )

    plan = api_client.put(
        "/api/study-plan/subjects",
        headers=auth_header(),
        json={"selectedOptionalIds": VALID_SELECTION},
    )
    assert plan.status_code == 200

    response = start_attempt(api_client, exam_type="grand")
    assert response.status_code == 200
    attempt = response.json()["attempt"]
    assert "correctIndex" not in response.text
    assert "mcqId" not in response.text
    assert attempt["examType"] == "grand"
    assert len(attempt["questions"]) == 100
    assert len({q["prompt"] for q in attempt["questions"]}) == 100
    assert len({q["id"] for q in attempt["questions"]}) == 100
    section_ids = [section["id"] for section in attempt["rules"]["sections"]]
    assert section_ids == [
        "english-essay",
        "english-precis",
        "general-science-ability",
        "current-affairs",
        "pakistan-affairs",
        "islamic-studies",
        "international-relations",
        "physics",
        "public-administration",
        "constitutional-law",
    ]
    counts = {section["id"]: section["count"] for section in attempt["rules"]["sections"]}
    assert sum(counts.values()) == 100
    assert counts["general-science-ability"] > counts["english-precis"]
    assert attempt["meta"]["weakSubjectIds"] == ["general-science-ability"]
    assert attempt["meta"]["compulsorySubjects"] == 6
    assert attempt["meta"]["optionalSubjects"] == 4
    actual_counts = {}
    for question in attempt["questions"]:
        actual_counts[question["sectionId"]] = actual_counts.get(question["sectionId"], 0) + 1
        assert question["sectionId"] in section_ids
    assert actual_counts == counts

    submitted = api_client.post(
        f"/api/tests/attempts/{attempt['id']}/submit",
        headers=auth_header(),
        json={},
    )
    assert submitted.status_code == 200
    result = submitted.json()["attempt"]["result"]
    assert result["totalPossible"] == 100
    assert result["passMark"] == 40
    assert result["passed"] is False
    assert len(result["sections"]) == 10
    assert len(result["weakAreas"]) == 10
    weak_doc = mongo_db.weak_areas.find_one({"_id": "uid-a"})
    assert len(weak_doc["weakSubjectIds"]) == 10


def test_grand_shortage_is_reported_without_repeating_questions(
    api_client: TestClient, token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(100))
    seed_approved_mcqs(mongo_db)
    mongo_db.admin_mcqs.delete_many({"subject": "Constitutional Law"})
    allow_user(token_verifier)
    plan = api_client.put(
        "/api/study-plan/subjects",
        headers=auth_header(),
        json={"selectedOptionalIds": VALID_SELECTION},
    )
    assert plan.status_code == 200

    response = start_attempt(api_client)
    assert response.status_code == 200
    # Submit an MPT so weekly cooldown does not interfere; Grand stays unlocked.
    api_client.post(
        f"/api/tests/attempts/{response.json()['attempt']['id']}/submit",
        headers=auth_header(),
        json={},
    )
    grand = start_attempt(api_client, exam_type="grand")
    assert grand.status_code == 409
    error = grand.json()["error"]
    assert error["code"] == "INSUFFICIENT_APPROVED_QUESTIONS"
    shortages = error["details"]["shortages"]
    assert len(shortages) == 1
    assert shortages[0]["sectionId"] == "constitutional-law"
    assert shortages[0]["sectionName"] == "Constitutional Law"
    assert shortages[0]["available"] == 0
    assert shortages[0]["required"] > 0
    assert mongo_db.exam_attempts.count_documents({"examType": "grand"}) == 0


def test_allocate_grand_counts_matches_weighted_allocation_rules():
    subjects = [
        {"id": "a"},
        {"id": "b"},
        {"id": "c"},
    ]
    rules = {
        "totalQuestions": 10,
        "weakSubjectWeight": 2,
        "normalSubjectWeight": 1,
    }
    counts = allocate_grand_counts(subjects, rules, ["a"])
    assert sum(counts.values()) == 10
    assert counts["a"] > counts["b"]
    assert counts["b"] == counts["c"]

    proportional = allocate_grand_counts(
        [{"id": "a"}, {"id": "b"}],
        {"totalQuestions": 30, "weakSubjectWeight": 2, "normalSubjectWeight": 1},
        ["a"],
    )
    assert proportional == {"a": 20, "b": 10}

    equal = allocate_grand_counts(
        [{"id": "a"}, {"id": "b"}, {"id": "c"}],
        {"totalQuestions": 9, "weakSubjectWeight": 0, "normalSubjectWeight": 0},
        [],
    )
    assert equal == {"a": 3, "b": 3, "c": 3}

    with pytest.raises(AppError) as exc:
        allocate_grand_counts(
            [{"id": "a"}, {"id": "b"}, {"id": "c"}],
            {"totalQuestions": 2, "weakSubjectWeight": 2, "normalSubjectWeight": 1},
            [],
        )
    assert exc.value.code == "GRAND_TEST_CONFIG_INVALID"


def test_personal_mode_dev_override_is_persisted_and_production_disables_it(
    token_verifier, mongo_db
):
    seed_user(mongo_db, created_at=user_joined_days_ago(0, extra_hours=0))
    seed_approved_mcqs(mongo_db)
    allow_user(token_verifier)
    personal_app = make_app(
        mongo_db,
        app_mode="personal",
        allowed_emails="student@example.com",
    )

    with TestClient(personal_app) as client:
        overview = client.get("/api/tests/overview", headers=auth_header()).json()
        assert overview["eligibility"]["devOverrideEnabled"] is True
        assert overview["eligibility"]["devOverride"] == "auto"
        assert overview["eligibility"]["mockTestUnlocked"] is False

        unlocked = client.put(
            "/api/tests/dev-override",
            headers=auth_header(),
            json={"mode": "force-unlocked"},
        )
        assert unlocked.status_code == 200
        unlocked_body = unlocked.json()
        assert unlocked_body["eligibility"]["devOverride"] == "force-unlocked"
        assert unlocked_body["eligibility"]["mockTestUnlocked"] is True
        assert unlocked_body["eligibility"]["grandTestUnlocked"] is True
        assert unlocked_body["eligibility"]["mockLockReason"] is None
        stored = mongo_db.users.find_one({"_id": "uid-a"})
        assert stored["settings"]["devLockOverride"] == "force-unlocked"

        started = start_attempt(client)
        assert started.status_code == 200
        attempt_id = started.json()["attempt"]["id"]

        locked = client.put(
            "/api/tests/dev-override",
            headers=auth_header(),
            json={"mode": "force-locked"},
        )
        assert locked.status_code == 200
        assert locked.json()["eligibility"]["mockTestUnlocked"] is False
        assert locked.json()["eligibility"]["mockLockReason"] == "dev-locked"
        assert locked.json()["eligibility"]["grandTestUnlocked"] is False

        resumed_locked = start_attempt(client)
        assert resumed_locked.status_code == 200
        assert resumed_locked.json()["resumed"] is True
        assert resumed_locked.json()["attempt"]["id"] == attempt_id

        api_client = client
        api_client.post(
            f"/api/tests/attempts/{attempt_id}/submit",
            headers=auth_header(),
            json={},
        )
        blocked = start_attempt(client)
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "EXAM_LOCKED"
        assert blocked.json()["error"]["details"]["reason"] == "dev-locked"

        auto = client.put(
            "/api/tests/dev-override",
            headers=auth_header(),
            json={"mode": "auto"},
        )
        assert auto.status_code == 200
        assert auto.json()["eligibility"]["mockLockReason"] == "signup"

        invalid = client.put(
            "/api/tests/dev-override",
            headers=auth_header(),
            json={"mode": "invalid-mode"},
        )
        assert invalid.status_code == 422

    production_app = make_app(mongo_db, app_mode="production")
    mongo_db.users.update_one(
        {"_id": "uid-a"},
        {"$set": {"settings.devLockOverride": "force-unlocked"}},
    )
    with TestClient(production_app) as client:
        overview = client.get("/api/tests/overview", headers=auth_header()).json()
        assert overview["eligibility"]["devOverrideEnabled"] is False
        assert overview["eligibility"]["devOverride"] == "auto"
        assert overview["eligibility"]["mockTestUnlocked"] is False
        response = client.put(
            "/api/tests/dev-override",
            headers=auth_header(),
            json={"mode": "force-unlocked"},
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "DEV_OVERRIDE_DISABLED"


def test_start_rejects_invalid_exam_type_and_extra_fields(api_client: TestClient, token_verifier):
    allow_user(token_verifier)
    invalid_type = api_client.post(
        "/api/tests/attempts",
        headers=auth_header(),
        json={"examType": "quiz"},
    )
    assert invalid_type.status_code == 422
    assert invalid_type.json()["error"]["code"] == "VALIDATION_ERROR"

    extra_field = api_client.post(
        "/api/tests/attempts",
        headers=auth_header(),
        json={"examType": "mpt", "selectedOptionalIds": ["physics"]},
    )
    assert extra_field.status_code == 422
    assert extra_field.json()["error"]["code"] == "VALIDATION_ERROR"
