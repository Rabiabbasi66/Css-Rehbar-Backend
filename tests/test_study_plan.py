from fastapi.testclient import TestClient

from tests.support import make_claims

VALID_SELECTION = [
    "international-relations",
    "physics",
    "public-administration",
    "constitutional-law",
]


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def allow_user(token_verifier, token="token-a", uid="uid-a", email="a@example.com", verified=True):
    token_verifier.allow(
        token,
        make_claims(uid=uid, email=email, name="Student A", email_verified=verified),
    )


def test_study_plan_requires_login_and_verified_email(api_client: TestClient, token_verifier) -> None:
    response = api_client.get("/api/study-plan")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"

    allow_user(token_verifier, token="unverified", verified=False)
    response = api_client.get("/api/study-plan", headers=auth_header("unverified"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"


def test_get_study_plan_creates_default_plan_for_user(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    allow_user(token_verifier)
    response = api_client.get("/api/study-plan", headers=auth_header("token-a"))
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "selectedOptionalIds": [],
        "onboardingStep": "subjects",
        "levelTestResult": None,
        "targetExamDate": "2027-02-15",
        "todayTaskDone": False,
        "streakDays": 0,
        "completedUnits": 0,
        "totalPlannedUnits": 12,
        "nextTestTitle": "Compulsory Baseline Diagnostic (20 MCQs)",
    }

    stored = mongo_db.study_plans.find_one({"_id": "uid-a"})
    assert stored["uid"] == "uid-a"
    assert stored["createdAt"] is not None

    again = api_client.get("/api/study-plan", headers=auth_header("token-a"))
    assert again.status_code == 200
    assert mongo_db.study_plans.count_documents({"uid": "uid-a"}) == 1


def test_save_subjects_validates_and_persists(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    _seed_level_test_mcqs(mongo_db)
    allow_user(token_verifier)
    headers = auth_header("token-a")

    response = api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={"selectedOptionalIds": VALID_SELECTION},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["selectedOptionalIds"] == VALID_SELECTION
    assert body["onboardingStep"] == "level-test"

    fetched = api_client.get("/api/study-plan", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["selectedOptionalIds"] == VALID_SELECTION


def test_save_subjects_rejects_invalid_rules_without_saving(
    api_client: TestClient, token_verifier
) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    invalid_payloads = [
        ["international-relations", "physics"],  # only 400 marks
        ["international-relations", "economics", "physics"],  # two from Group I
        ["international-relations", "physics", "applied-mathematics", "public-administration"],
        ["international-relations", "physics", "made-up-subject"],
        ["international-relations", "physics", "public-administration", "constitutional-law", "law"],
    ]
    for selection in invalid_payloads:
        response = api_client.put(
            "/api/study-plan/subjects",
            headers=headers,
            json={"selectedOptionalIds": selection},
        )
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "INVALID_SUBJECT_SELECTION"
        assert error["message"]
        assert "errors" in error["details"]
        assert "marks" in error["details"]

    # Validation failures must not modify the stored plan.
    fetched = api_client.get("/api/study-plan", headers=headers)
    assert fetched.json()["selectedOptionalIds"] == []


def test_subject_payload_validation_and_ownership_fields(
    api_client: TestClient, token_verifier
) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    too_many = ["international-relations"] * 11
    response = api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={"selectedOptionalIds": too_many},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    extra_field = api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={"selectedOptionalIds": VALID_SELECTION, "uid": "uid-b"},
    )
    assert extra_field.status_code == 422
    assert extra_field.json()["error"]["code"] == "VALIDATION_ERROR"

    wrong_type = api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={"selectedOptionalIds": "international-relations"},
    )
    assert wrong_type.status_code == 422


def test_users_have_independent_study_plans(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    allow_user(token_verifier, token="token-a", uid="uid-a", email="a@example.com")
    allow_user(token_verifier, token="token-b", uid="uid-b", email="b@example.com")

    api_client.put(
        "/api/study-plan/subjects",
        headers=auth_header("token-a"),
        json={"selectedOptionalIds": VALID_SELECTION},
    )

    other = api_client.get("/api/study-plan", headers=auth_header("token-b"))
    assert other.status_code == 200
    assert other.json()["selectedOptionalIds"] == []
    assert other.json()["onboardingStep"] == "subjects"

    other_selection = [
        "economics",
        "chemistry",
        "public-administration",
        "gender-studies",
    ]
    # 200 + 200 + 100 + 100 = 600
    saved = api_client.put(
        "/api/study-plan/subjects",
        headers=auth_header("token-b"),
        json={"selectedOptionalIds": other_selection},
    )
    assert saved.status_code == 200

    a_plan = api_client.get("/api/study-plan", headers=auth_header("token-a")).json()
    b_plan = api_client.get("/api/study-plan", headers=auth_header("token-b")).json()
    assert a_plan["selectedOptionalIds"] == VALID_SELECTION
    assert b_plan["selectedOptionalIds"] == other_selection
    assert mongo_db.study_plans.count_documents({}) == 2


def _seed_level_test_mcqs(mongo_db, count=4) -> list[str]:
    """Insert approved MCQs that form the real level-test pool."""
    correct = [1, 0, 1, 0]
    ids = []
    for index in range(count):
        mcq_id = f"lt-mcq-{index + 1}"
        ids.append(mcq_id)
        mongo_db.admin_mcqs.insert_one(
            {
                "_id": mcq_id,
                "id": mcq_id,
                "subject": "Pakistan Affairs",
                "year": "2024",
                "prompt": f"Diagnostic question {index + 1}?",
                "options": ["Option A", "Option B", "Option C", "Option D"],
                "correctIndex": correct[index % len(correct)],
                "status": "approved",
                "createdAt": f"2026-01-0{index + 1}T00:00:00Z",
            }
        )
    return ids


def test_level_test_questions_hide_answers_and_scoring_is_server_side(
    api_client: TestClient, token_verifier, mongo_db
) -> None:
    ids = _seed_level_test_mcqs(mongo_db)
    allow_user(token_verifier)
    headers = auth_header("token-a")

    questions_response = api_client.get("/api/study-plan/level-test", headers=headers)
    assert questions_response.status_code == 200
    questions = questions_response.json()["questions"]
    assert len(questions) == 4
    assert [q["id"] for q in questions] == ids
    assert all("correctIndex" not in question for question in questions)
    assert all("explanation" not in question for question in questions)

    api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={"selectedOptionalIds": VALID_SELECTION},
    )

    # The client cannot inject correct answers; only option indexes are accepted.
    extra = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": False, "answers": {ids[0]: 1}, "correctIndex": 1},
    )
    assert extra.status_code == 422

    invalid_option = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": False, "answers": {ids[0]: 9}},
    )
    assert invalid_option.status_code == 422

    unknown_question = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": False, "answers": {"made-up": 0}},
    )
    assert unknown_question.status_code == 422

    response = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={
            "skipped": False,
            "answers": {ids[0]: 1, ids[1]: 0, ids[2]: 1, ids[3]: 0},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["onboardingStep"] == "dashboard"
    assert body["levelTestResult"] == {
        "skipped": False,
        "score": 4,
        "total": 4,
        "level": "Strong Foundation",
    }

    developing = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": False, "answers": {ids[0]: 1, ids[1]: 0, ids[2]: 0}},
    )
    assert developing.json()["levelTestResult"]["score"] == 2
    assert developing.json()["levelTestResult"]["level"] == "Developing"

    weak = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": False, "answers": {ids[0]: 0}},
    )
    assert weak.json()["levelTestResult"]["score"] == 0
    assert weak.json()["levelTestResult"]["level"] == "Needs Core Review"

    skipped = api_client.post(
        "/api/study-plan/level-test",
        headers=headers,
        json={"skipped": True, "answers": {ids[0]: 1}},
    )
    assert skipped.status_code == 200
    assert skipped.json()["levelTestResult"] == {"skipped": True, "level": "Not assessed yet"}

    # Changing subjects after a completed level test keeps the user on the dashboard.
    after = api_client.put(
        "/api/study-plan/subjects",
        headers=headers,
        json={
            "selectedOptionalIds": [
                "international-relations",
                "applied-mathematics",
                "statistics",
                "public-administration",
                "gender-studies",
            ]
        },
    )
    assert after.status_code == 200
    assert after.json()["onboardingStep"] == "dashboard"


def test_daily_task_and_target_date_updates(api_client: TestClient, token_verifier) -> None:
    allow_user(token_verifier)
    headers = auth_header("token-a")

    done = api_client.patch(
        "/api/study-plan/daily-task", headers=headers, json={"done": True}
    )
    assert done.status_code == 200
    assert done.json()["todayTaskDone"] is True
    assert done.json()["streakDays"] == 1
    assert done.json()["completedUnits"] == 1

    # Repeated completion is idempotent.
    repeat = api_client.patch(
        "/api/study-plan/daily-task", headers=headers, json={"done": True}
    )
    assert repeat.json()["streakDays"] == 1
    assert repeat.json()["completedUnits"] == 1

    undone = api_client.patch(
        "/api/study-plan/daily-task", headers=headers, json={"done": False}
    )
    assert undone.json()["todayTaskDone"] is False
    assert undone.json()["streakDays"] == 0
    assert undone.json()["completedUnits"] == 0

    bad_task = api_client.patch(
        "/api/study-plan/daily-task", headers=headers, json={"done": "yes"}
    )
    assert bad_task.status_code == 422

    updated_date = api_client.patch(
        "/api/study-plan/target-exam-date",
        headers=headers,
        json={"targetExamDate": "2028-03-01"},
    )
    assert updated_date.status_code == 200
    assert updated_date.json()["targetExamDate"] == "2028-03-01"

    for invalid_date in ["2028-02-30", "tomorrow", "2028-3-1", "1999-01-01"]:
        bad_date = api_client.patch(
            "/api/study-plan/target-exam-date",
            headers=headers,
            json={"targetExamDate": invalid_date},
        )
        assert bad_date.status_code == 422

    fetched = api_client.get("/api/study-plan", headers=headers)
    assert fetched.json()["targetExamDate"] == "2028-03-01"
