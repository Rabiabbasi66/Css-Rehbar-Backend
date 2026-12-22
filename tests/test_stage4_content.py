from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.db import get_database
from app.main import create_app
from app.services.curriculum_service import seed_curriculum
from app.services.file_storage import (
    FileStorageError,
    LocalFileStorage,
    MongoFileStorage,
    get_file_storage,
)
from app.services.rate_limit import enforce_rate_limit, parse_rate_limit, reset_rate_limits
from app.errors import AppError
from tests.support import make_claims

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def allow_admin(token_verifier, mongo_db, token="admin-token", uid="uid-admin"):
    token_verifier.allow(
        token,
        make_claims(
            uid=uid,
            email=f"{uid}@example.com",
            name="Admin User",
            email_verified=True,
        ),
    )
    mongo_db.users.replace_one(
        {"_id": uid},
        {
            "_id": uid,
            "uid": uid,
            "email": f"{uid}@example.com",
            "name": "Admin User",
            "role": "admin",
            "emailVerified": True,
        },
        upsert=True,
    )
    return token


def allow_student(token_verifier, token="student-token", uid="uid-student"):
    token_verifier.allow(
        token,
        make_claims(
            uid=uid,
            email=f"{uid}@example.com",
            name="Student User",
            email_verified=True,
        ),
    )
    return token


@pytest.fixture
def local_storage(tmp_path: Path):
    storage = LocalFileStorage(tmp_path)
    main_module.app.dependency_overrides[get_file_storage] = lambda: storage
    yield storage
    main_module.app.dependency_overrides.pop(get_file_storage, None)


def upload_pdf(
    api_client: TestClient,
    token: str,
    *,
    content: bytes = PDF_BYTES,
    file_name: str = "paper.pdf",
    mime: str = "application/pdf",
    title: str = "Pakistan Affairs Paper 2024",
    subject: str = "Pakistan Affairs",
    year: str = "2024",
):
    return api_client.post(
        "/api/admin/past-papers",
        headers=auth_header(token),
        files={"file": (file_name, content, mime)},
        data={"title": title, "subject": subject, "year": year},
    )


def test_local_file_storage_round_trip_and_path_safety(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    storage.save("paper-1.pdf", PDF_BYTES)
    assert storage.read("paper-1.pdf") == PDF_BYTES
    assert storage.read("missing.pdf") is None
    storage.delete("paper-1.pdf")
    assert storage.read("paper-1.pdf") is None
    storage.delete("paper-1.pdf")

    with pytest.raises(FileStorageError):
        storage.save("../escape.pdf", b"x")
    with pytest.raises(FileStorageError):
        storage.read("nested/escape.pdf")


def test_mongo_file_storage_round_trip(mongo_db) -> None:
    storage = MongoFileStorage(mongo_db)
    storage.save("paper-1.pdf", PDF_BYTES)
    assert storage.read("paper-1.pdf") == PDF_BYTES
    assert storage.read("missing.pdf") is None
    storage.delete("paper-1.pdf")
    assert storage.read("paper-1.pdf") is None


def test_admin_content_route_requires_admin(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    assert api_client.get("/api/admin/content").status_code == 401

    student_token = allow_student(token_verifier)
    denied = api_client.get("/api/admin/content", headers=auth_header(student_token))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"

    admin_token = allow_admin(token_verifier, mongo_db)
    allowed = api_client.get("/api/admin/content", headers=auth_header(admin_token))
    assert allowed.status_code == 200
    assert allowed.json() == {"pdfs": [], "mcqs": []}


def test_admin_upload_persists_metadata_and_blob_separately(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    response = upload_pdf(api_client, admin_token)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"].startswith("pp-")
    assert body["subject"] == "Pakistan Affairs"
    assert body["year"] == 2024
    assert body["paperCode"] == "CE-05"
    assert body["title"] == "Pakistan Affairs Paper 2024"
    assert body["fileName"] == "paper.pdf"
    assert body["fileSize"] == len(PDF_BYTES)
    assert body["source"] == "upload"
    assert body["pdfUrl"] == f"/api/past-papers/{body['id']}/file"
    assert "storageKey" not in body
    assert "uploadedBy" not in body

    stored = mongo_db.past_papers.find_one({"_id": body["id"]})
    assert stored["storageKey"] == f"{body['id']}.pdf"
    assert "data" not in stored
    assert local_storage.read(stored["storageKey"]) == PDF_BYTES

    student_token = allow_student(token_verifier)
    student_headers = auth_header(student_token)

    public_list = api_client.get("/api/past-papers", headers=student_headers)
    assert public_list.status_code == 200
    papers = public_list.json()["papers"]
    assert len(papers) == 1
    assert papers[0]["id"] == body["id"]
    assert "storageKey" not in papers[0]

    filtered = api_client.get(
        "/api/past-papers",
        params={"subject": "Pakistan Affairs", "year": "2024"},
        headers=student_headers,
    )
    assert len(filtered.json()["papers"]) == 1
    assert (
        api_client.get(
            "/api/past-papers",
            params={"subject": "Current Affairs", "year": "2024"},
            headers=student_headers,
        ).json()["papers"]
        == []
    )
    assert (
        api_client.get(
            "/api/past-papers",
            params={"subject": "Pakistan Affairs", "year": "2023"},
            headers=student_headers,
        ).json()["papers"]
        == []
    )

    file_response = api_client.get(body["pdfUrl"], headers=student_headers)
    assert file_response.status_code == 200
    assert file_response.content == PDF_BYTES
    assert file_response.headers["content-type"].startswith("application/pdf")
    assert file_response.headers["content-disposition"].startswith("inline;")
    assert file_response.headers["x-content-type-options"] == "nosniff"

    download_response = api_client.get(
        body["pdfUrl"], params={"download": "1"}, headers=student_headers
    )
    assert download_response.status_code == 200
    assert download_response.headers["content-disposition"].startswith("attachment;")
    assert "paper.pdf" in download_response.headers["content-disposition"]

    content_response = api_client.get(
        "/api/admin/content", headers=auth_header(admin_token)
    )
    assert content_response.status_code == 200
    assert [paper["id"] for paper in content_response.json()["pdfs"]] == [body["id"]]


@pytest.mark.parametrize(
    ("kwargs", "status_code", "code"),
    [
        ({"file_name": "notes.txt"}, 415, "UNSUPPORTED_FILE_TYPE"),
        ({"file_name": "paper.pdf", "mime": "text/plain"}, 415, "UNSUPPORTED_FILE_TYPE"),
        ({"content": b""}, 400, "EMPTY_FILE"),
        ({"content": b"not really a pdf"}, 400, "INVALID_PDF"),
        ({"title": "   "}, 422, "VALIDATION_ERROR"),
        ({"subject": "Not A Subject"}, 422, "VALIDATION_ERROR"),
        ({"year": "24"}, 422, "VALIDATION_ERROR"),
        ({"year": "1999"}, 422, "VALIDATION_ERROR"),
    ],
)
def test_admin_upload_rejects_invalid_files_and_fields(
    api_client: TestClient,
    token_verifier,
    mongo_db,
    local_storage,
    kwargs,
    status_code,
    code,
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    response = upload_pdf(api_client, admin_token, **kwargs)
    assert response.status_code == status_code, response.text
    assert response.json()["error"]["code"] == code
    assert mongo_db.past_papers.count_documents({}) == 0
    assert list(local_storage.root.glob("*")) == []


def test_admin_upload_rejects_oversized_pdf(
    api_client: TestClient, token_verifier, mongo_db, local_storage, monkeypatch
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    monkeypatch.setattr(main_module.app.state.settings, "max_pdf_bytes", 10)
    response = upload_pdf(api_client, admin_token, content=b"%PDF-1.4 too big")
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert "Maximum allowed size" in response.json()["error"]["message"]
    assert mongo_db.past_papers.count_documents({}) == 0


def test_admin_upload_rejects_body_over_route_limit(
    api_client: TestClient, token_verifier, mongo_db, local_storage, monkeypatch
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    monkeypatch.setattr(main_module.app.state.settings, "max_pdf_bytes", 10)
    response = upload_pdf(api_client, admin_token, content=b"%PDF-1.4" + b"x" * 70000)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_admin_upload_cleans_blob_when_metadata_insert_fails(
    api_client: TestClient, token_verifier, mongo_db, local_storage, monkeypatch
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)

    def fail_insert(_document):
        raise RuntimeError("database write failed")

    monkeypatch.setattr(mongo_db.past_papers, "insert_one", fail_insert)
    response = upload_pdf(api_client, admin_token)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
    assert list(local_storage.root.glob("*")) == []


def test_missing_past_paper_metadata_and_blob_return_not_found(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    student_headers = auth_header(allow_student(token_verifier))
    response = api_client.get("/api/past-papers/missing/file", headers=student_headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "PAST_PAPER_NOT_FOUND"

    mongo_db.past_papers.insert_one(
        {
            "_id": "pp-missing-blob",
            "id": "pp-missing-blob",
            "subject": "Pakistan Affairs",
            "year": 2024,
            "title": "Missing blob",
            "fileName": "missing.pdf",
            "fileSize": 10,
            "source": "upload",
            "storageKey": "pp-missing-blob.pdf",
        }
    )
    response = api_client.get(
        "/api/past-papers/pp-missing-blob/file", headers=student_headers
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "PAST_PAPER_FILE_NOT_FOUND"


def create_mcq_payload(**overrides) -> dict:
    payload = {
        "subject": "Pakistan Affairs",
        "year": "2024",
        "prompt": "Which document was passed in March 1949?",
        "options": [
            "Objectives Resolution",
            "1956 Constitution",
            "Lahore Resolution",
            "Indian Independence Act",
        ],
        "correctIndex": 0,
    }
    payload.update(overrides)
    return payload


def test_mcq_workflow_is_pending_until_approved_and_rejected_stays_hidden(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    seed_curriculum(mongo_db)
    admin_token = allow_admin(token_verifier, mongo_db)
    student_token = allow_student(token_verifier)

    created = api_client.post(
        "/api/admin/mcqs",
        headers=auth_header(admin_token),
        json=create_mcq_payload(),
    )
    assert created.status_code == 201, created.text
    mcq = created.json()
    assert mcq["id"].startswith("mcq-")
    assert mcq["status"] == "pending"
    assert mcq["subject"] == "Pakistan Affairs"
    assert mcq["year"] == "2024"
    assert mcq["options"] == create_mcq_payload()["options"]
    assert mcq["correctIndex"] == 0

    pending = api_client.get(
        "/api/admin/mcqs/pending", headers=auth_header(admin_token)
    )
    assert pending.status_code == 200
    assert [item["id"] for item in pending.json()["mcqs"]] == [mcq["id"]]

    # Pending MCQs never appear in the student curriculum.
    curriculum = api_client.get("/api/curriculum", headers=auth_header(student_token))
    assert curriculum.status_code == 200
    assert mcq["prompt"] not in curriculum.text

    approved = api_client.patch(
        f"/api/admin/mcqs/{mcq['id']}",
        headers=auth_header(admin_token),
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    pending_after = api_client.get(
        "/api/admin/mcqs/pending", headers=auth_header(admin_token)
    )
    assert pending_after.json()["mcqs"] == []

    curriculum = api_client.get("/api/curriculum", headers=auth_header(student_token))
    subjects = {subject["id"]: subject for subject in curriculum.json()["subjects"]}
    pakistan_affairs = subjects["pakistan-affairs"]
    approved_topic = next(
        topic
        for topic in pakistan_affairs["topics"]
        if topic["id"] == "approved-topic-pakistan-affairs"
    )
    quiz = approved_topic["lessons"][0]["quiz"]
    assert len(quiz) == 1
    assert quiz[0]["id"] == f"admin-{mcq['id']}"
    assert quiz[0]["prompt"] == mcq["prompt"]
    assert quiz[0]["options"] == mcq["options"]
    assert quiz[0]["correctIndex"] == 0
    assert quiz[0]["explanation"]

    rejected_payload = create_mcq_payload(
        subject="Current Affairs",
        year="2025",
        prompt="Rejected question should stay hidden.",
        options=["A", "B", "C", "D"],
        correctIndex=3,
    )
    rejected_created = api_client.post(
        "/api/admin/mcqs",
        headers=auth_header(admin_token),
        json=rejected_payload,
    )
    assert rejected_created.status_code == 201
    rejected_id = rejected_created.json()["id"]
    rejected = api_client.patch(
        f"/api/admin/mcqs/{rejected_id}",
        headers=auth_header(admin_token),
        json={"decision": "rejected"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"

    curriculum = api_client.get("/api/curriculum", headers=auth_header(student_token))
    assert rejected_payload["prompt"] not in curriculum.text
    subjects = {subject["id"]: subject for subject in curriculum.json()["subjects"]}
    assert "current-affairs" not in subjects
    assert "admin-subject-current-affairs" not in subjects

    all_content = api_client.get("/api/admin/content", headers=auth_header(admin_token))
    statuses = {item["id"]: item["status"] for item in all_content.json()["mcqs"]}
    assert statuses[mcq["id"]] == "approved"
    assert statuses[rejected_id] == "rejected"


def test_approved_current_affairs_mcq_creates_fallback_curriculum_subject(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    seed_curriculum(mongo_db)
    admin_token = allow_admin(token_verifier, mongo_db)
    student_token = allow_student(token_verifier)

    created = api_client.post(
        "/api/admin/mcqs",
        headers=auth_header(admin_token),
        json=create_mcq_payload(
            subject="Current Affairs",
            prompt="Which city hosts the SAARC Secretariat?",
            options=["Kathmandu", "Islamabad", "Colombo", "Dhaka"],
            correctIndex=0,
        ),
    )
    assert created.status_code == 201
    mcq_id = created.json()["id"]
    approved = api_client.patch(
        f"/api/admin/mcqs/{mcq_id}",
        headers=auth_header(admin_token),
        json={"decision": "approved"},
    )
    assert approved.status_code == 200

    curriculum = api_client.get("/api/curriculum", headers=auth_header(student_token))
    subjects = {subject["id"]: subject for subject in curriculum.json()["subjects"]}
    current_affairs = subjects["admin-subject-current-affairs"]
    assert current_affairs["title"] == "Current Affairs"
    assert current_affairs["code"] == "CE-04"
    topic = current_affairs["topics"][0]
    assert topic["title"] == "Approved Practice MCQs"
    assert topic["lessons"][0]["quiz"][0]["prompt"] == (
        "Which city hosts the SAARC Secretariat?"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"subject": "Unknown Subject"},
        {"year": "24"},
        {"prompt": "   "},
        {"options": ["Only", "Three", "Options"]},
        {"options": ["A", "B", "C", ""]},
        {"options": ["A", "A", "C", "D"]},
        {"correctIndex": 4},
        {"correctIndex": -1},
        {"correctIndex": "0"},
        {"extraField": "nope"},
    ],
)
def test_create_mcq_rejects_invalid_payloads(
    api_client: TestClient, token_verifier, mongo_db, local_storage, overrides
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    response = api_client.post(
        "/api/admin/mcqs",
        headers=auth_header(admin_token),
        json=create_mcq_payload(**overrides),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert mongo_db.admin_mcqs.count_documents({}) == 0


def test_mcq_admin_routes_require_admin(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    student_token = allow_student(token_verifier)
    payload = create_mcq_payload()

    assert api_client.get(
        "/api/admin/mcqs/pending", headers=auth_header(student_token)
    ).status_code == 403
    assert api_client.post(
        "/api/admin/mcqs", headers=auth_header(student_token), json=payload
    ).status_code == 403
    assert api_client.patch(
        "/api/admin/mcqs/mcq-1",
        headers=auth_header(student_token),
        json={"decision": "approved"},
    ).status_code == 403
    assert api_client.post("/api/admin/mcqs", json=payload).status_code == 401


def test_review_mcq_validation_and_missing_record(
    api_client: TestClient, token_verifier, mongo_db, local_storage
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    missing = api_client.patch(
        "/api/admin/mcqs/missing-id",
        headers=auth_header(admin_token),
        json={"decision": "approved"},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "MCQ_NOT_FOUND"

    invalid = api_client.patch(
        "/api/admin/mcqs/missing-id",
        headers=auth_header(admin_token),
        json={"decision": "maybe"},
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"


def test_rate_limit_parser_and_enforcement() -> None:
    assert parse_rate_limit("20/hour") == (20, 3600)
    with pytest.raises(ValueError):
        parse_rate_limit("twenty/hour")
    with pytest.raises(ValueError):
        parse_rate_limit("20/fortnight")

    reset_rate_limits()
    try:
        enforce_rate_limit("test-key", "2/minute", now=100.0)
        enforce_rate_limit("test-key", "2/minute", now=101.0)
        with pytest.raises(AppError) as exc_info:
            enforce_rate_limit("test-key", "2/minute", now=102.0)
        assert exc_info.value.status_code == 429
        assert exc_info.value.code == "RATE_LIMITED"
        # Window expiry allows requests again.
        enforce_rate_limit("test-key", "2/minute", now=161.0)
    finally:
        reset_rate_limits()


def test_admin_upload_route_is_rate_limited(mongo_db) -> None:
    settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173",
        rate_limit_enabled=True,
        rate_limit_admin_upload="1/hour",
    )
    limited_app = create_app(settings)
    limited_app.dependency_overrides[get_database] = lambda: mongo_db
    reset_rate_limits()
    try:
        with TestClient(limited_app) as client:
            first = client.post("/api/admin/past-papers")
            assert first.status_code != 429
            second = client.post("/api/admin/past-papers")
            assert second.status_code == 429
            body = second.json()
            assert body["error"]["code"] == "RATE_LIMITED"
            assert "access-control-allow-origin" not in second.headers
    finally:
        reset_rate_limits()


def test_cors_headers_present_on_rate_limit_error(mongo_db) -> None:
    settings = Settings(
        _env_file=None,
        cors_origins="http://localhost:5173",
        rate_limit_enabled=True,
        rate_limit_default="1/minute",
    )
    limited_app = create_app(settings)
    limited_app.dependency_overrides[get_database] = lambda: mongo_db
    reset_rate_limits()
    try:
        with TestClient(limited_app) as client:
            headers = {"Origin": "http://localhost:5173"}
            first = client.get("/api/past-papers", headers=headers)
            assert first.status_code == 401
            second = client.get("/api/past-papers", headers=headers)
            assert second.status_code == 429
            assert second.headers["access-control-allow-origin"] == "http://localhost:5173"
    finally:
        reset_rate_limits()
