"""Phase 1 past-paper library: auth guard, FPSC import script, subject mapping."""

import hashlib
from argparse import Namespace
from pathlib import Path

import mongomock

import scripts.import_past_papers as import_script
from app.services.content_service import (
    create_past_paper,
    find_past_paper_by_sha256,
    import_past_paper,
)
from app.services.file_storage import LocalFileStorage
from tests.support import make_claims
from tests.test_stage4_content import (
    PDF_BYTES,
    allow_admin,
    allow_student,
    auth_header,
    local_storage,
    upload_pdf,
)


def _write_pdf(directory: Path, name: str, content: bytes = PDF_BYTES) -> Path:
    path = directory / name
    path.write_bytes(content)
    return path


def _write_manifest(path: Path, rows: list[dict]) -> None:
    lines = ["year,subject,category,source_url,file_name"]
    for row in rows:
        lines.append(
            ",".join(
                [
                    row["year"],
                    row["subject"],
                    row.get("category", "optional"),
                    row.get("source_url", "https://www.fpsc.gov.pk/example.pdf"),
                    row["file_name"],
                ]
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_past_papers_routes_require_verified_user(api_client, token_verifier, mongo_db) -> None:
    # No token -> 401 on both list and file endpoints.
    assert api_client.get("/api/past-papers").status_code == 401
    assert api_client.get("/api/past-papers/pp-x/file").status_code == 401

    # Unverified student -> 403.
    token_verifier.allow(
        "unverified-token",
        make_claims(
            uid="uid-unverified",
            email="unverified@example.com",
            email_verified=False,
        ),
    )
    denied = api_client.get(
        "/api/past-papers", headers=auth_header("unverified-token")
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

    # Verified student -> 200.
    student_headers = auth_header(allow_student(token_verifier))
    ok = api_client.get("/api/past-papers", headers=student_headers)
    assert ok.status_code == 200
    assert ok.json() == {"papers": []}


def test_past_paper_file_route_requires_verified_user(
    api_client, token_verifier, mongo_db, local_storage
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    created = upload_pdf(api_client, admin_token).json()

    assert api_client.get(created["pdfUrl"]).status_code == 401

    token_verifier.allow(
        "unverified-file-token",
        make_claims(
            uid="uid-unverified-2",
            email="unverified2@example.com",
            email_verified=False,
        ),
    )
    denied = api_client.get(
        created["pdfUrl"], headers=auth_header("unverified-file-token")
    )
    assert denied.status_code == 403

    student_headers = auth_header(allow_student(token_verifier))
    ok = api_client.get(created["pdfUrl"], headers=student_headers)
    assert ok.status_code == 200
    assert ok.content == PDF_BYTES


def test_import_past_paper_tags_provenance_and_is_idempotent(
    mongo_db, local_storage
) -> None:
    first = import_past_paper(
        mongo_db,
        local_storage,
        file_name="2024_Pakistan-Affairs.pdf",
        data=PDF_BYTES,
        title="Pakistan Affairs 2024",
        subject="Pakistan Affairs",
        year="2024",
        source_url="https://www.fpsc.gov.pk/uploads/content/pa.pdf",
        provenance="official",
        max_pdf_bytes=5 * 1024 * 1024,
    )
    assert first["source"] == "fpsc.gov.pk"
    assert first["subject"] == "Pakistan Affairs"
    assert first["year"] == 2024

    stored = mongo_db.past_papers.find_one({"_id": first["id"]})
    assert stored["provenance"] == "official"
    assert stored["sourceUrl"].startswith("https://www.fpsc.gov.pk")
    assert stored["sha256"] == hashlib.sha256(PDF_BYTES).hexdigest()
    assert stored["uploadedBy"] == "fpsc-import"
    assert local_storage.read(stored["storageKey"]) == PDF_BYTES

    # Same bytes again -> existing document returned, no duplicate.
    second = import_past_paper(
        mongo_db,
        local_storage,
        file_name="2024_Pakistan-Affairs.pdf",
        data=PDF_BYTES,
        title="Pakistan Affairs 2024",
        subject="Pakistan Affairs",
        year="2024",
        source_url="https://www.fpsc.gov.pk/uploads/content/pa.pdf",
        max_pdf_bytes=5 * 1024 * 1024,
    )
    assert second["id"] == first["id"]
    assert mongo_db.past_papers.count_documents({}) == 1

    # Admin upload of identical bytes is also detected by sha256 lookup.
    assert find_past_paper_by_sha256(mongo_db, stored["sha256"])["_id"] == first["id"]


def test_admin_upload_stores_sha256(mongo_db, local_storage) -> None:
    paper = create_past_paper(
        mongo_db,
        local_storage,
        file_name="paper.pdf",
        content_type="application/pdf",
        data=PDF_BYTES,
        title="Pakistan Affairs Paper 2024",
        subject="Pakistan Affairs",
        year="2024",
        uploaded_by="uid-admin",
        max_pdf_bytes=5 * 1024 * 1024,
    )
    stored = mongo_db.past_papers.find_one({"_id": paper["id"]})
    assert stored["sha256"] == hashlib.sha256(PDF_BYTES).hexdigest()


def test_past_paper_questions_endpoint(
    api_client, token_verifier, mongo_db, local_storage
) -> None:
    admin_token = allow_admin(token_verifier, mongo_db)
    created = upload_pdf(api_client, admin_token).json()
    paper_id = created["id"]

    # No extracted questions yet -> empty list, count 0 on the paper list.
    student_headers = auth_header(allow_student(token_verifier))
    empty = api_client.get(
        f"/api/past-papers/{paper_id}/questions", headers=student_headers
    )
    assert empty.status_code == 200
    assert empty.json()["paper"]["id"] == paper_id
    assert empty.json()["questions"] == []

    papers = api_client.get("/api/past-papers", headers=student_headers).json()
    assert papers["papers"][0]["questionCount"] == 0

    mongo_db.past_questions.insert_many(
        [
            {
                "_id": f"{paper_id}#0001",
                "paperId": paper_id,
                "seq": 1,
                "number": 1,
                "questionType": "descriptive",
                "section": "Section A",
                "marks": 10,
                "page": 1,
                "text": "Discuss the Ideology of Pakistan.",
                "options": [],
                "subparts": [],
                "answerStatus": "not_applicable",
                "topicTitle": "Ideology of Pakistan",
                "tagStatus": "ai",
                "subject": "Pakistan Affairs",
                "year": 2024,
            },
            {
                "_id": f"{paper_id}#0002",
                "paperId": paper_id,
                "seq": 2,
                "number": 2,
                "questionType": "mcq",
                "section": "Section B",
                "marks": 1,
                "page": 2,
                "text": "Which body frames the budget?",
                "options": ["NA", "Senate", "President", "Cabinet"],
                "subparts": [],
                "answerStatus": "no_answer",
                "topicTitle": None,
                "tagStatus": "untagged",
                "subject": "Pakistan Affairs",
                "year": 2024,
            },
        ]
    )

    res = api_client.get(
        f"/api/past-papers/{paper_id}/questions", headers=student_headers
    )
    assert res.status_code == 200
    body = res.json()
    assert len(body["questions"]) == 2
    first, second = body["questions"]
    assert first["number"] == 1
    assert first["answerStatus"] == "not_applicable"
    assert first["topicTitle"] == "Ideology of Pakistan"
    assert second["questionType"] == "mcq"
    assert second["answerStatus"] == "no_answer"
    assert second["options"] == ["NA", "Senate", "President", "Cabinet"]
    # Internal pipeline fields must not leak.
    assert "tagSource" not in first and "parserVersion" not in first

    papers = api_client.get("/api/past-papers", headers=student_headers).json()
    assert papers["papers"][0]["questionCount"] == 2

    # Auth guard mirrors the other past-paper routes.
    assert api_client.get(f"/api/past-papers/{paper_id}/questions").status_code == 401
    token_verifier.allow(
        "unverified-q-token",
        make_claims(
            uid="uid-unverified-q",
            email="unverified-q@example.com",
            email_verified=False,
        ),
    )
    denied = api_client.get(
        f"/api/past-papers/{paper_id}/questions",
        headers=auth_header("unverified-q-token"),
    )
    assert denied.status_code == 403
    missing = api_client.get(
        "/api/past-papers/pp-does-not-exist/questions", headers=student_headers
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "PAST_PAPER_NOT_FOUND"


def test_subject_mapping_rules() -> None:
    comparative = import_script.resolve_subject("Comparative Studies (NM)")
    assert comparative is not None
    assert comparative["title"] == "Islamic Studies / Ethics"
    assert comparative["code"] == "CE-06"

    split = import_script.resolve_subject("Physics Paper-II")
    assert split is not None and split["title"] == "Physics"

    plain = import_script.resolve_subject("Urdu Literature")
    assert plain is not None and plain["title"] == "Urdu Literature"

    assert import_script.resolve_subject("Not A Subject") is None

    assert import_script.build_title("Physics", "Physics Paper-I", "2026", "I") == (
        "Physics 2026 - Paper I"
    )
    comparative_title = import_script.build_title(
        "Islamic Studies / Ethics", "Comparative Studies (NM)", "2024", None
    )
    assert "Comparative Study of Major Religions" in comparative_title
    islamic_title = import_script.build_title(
        "Islamic Studies / Ethics", "Islamic Studies", "2024", None
    )
    assert islamic_title == "Islamic Studies / Ethics 2024"


def test_import_script_end_to_end_idempotent(tmp_path, monkeypatch) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    manifest = tmp_path / "manifest.csv"
    _write_pdf(raw_dir, "2024_Pakistan-Affairs.pdf")
    _write_pdf(raw_dir, "2024_Comparative-Studies-NM.pdf", content=b"%PDF-1.4\nother bytes\n%%EOF\n")
    _write_pdf(raw_dir, "2024_Physics-Paper-I.pdf", content=b"%PDF-1.4\nphysics one\n%%EOF\n")
    _write_pdf(raw_dir, "2024_Physics-Paper-II.pdf", content=b"%PDF-1.4\nphysics two\n%%EOF\n")
    _write_manifest(
        manifest,
        [
            {"year": "2024", "subject": "Pakistan Affairs", "file_name": "2024_Pakistan-Affairs.pdf"},
            {
                "year": "2024",
                "subject": "Comparative Studies (NM)",
                "file_name": "2024_Comparative-Studies-NM.pdf",
            },
            {
                "year": "2024",
                "subject": "Physics Paper-I",
                "file_name": "2024_Physics-Paper-I.pdf",
            },
            {
                "year": "2024",
                "subject": "Physics Paper-II",
                "file_name": "2024_Physics-Paper-II.pdf",
            },
            {"year": "2024", "subject": "Mystery Subject", "file_name": "2024_Pakistan-Affairs.pdf"},
        ],
    )

    mongo_db = mongomock.MongoClient().css_rehbar_test
    storage = LocalFileStorage(tmp_path / "storage")
    monkeypatch.setattr(import_script, "get_database", lambda: mongo_db)
    monkeypatch.setattr(
        import_script, "create_file_storage", lambda settings, db: storage
    )

    args = Namespace(
        manifest=str(manifest), raw_dir=str(raw_dir), dry_run=False, check_db=False, limit=0
    )
    summary = import_script.run_import(args)
    assert summary["total"] == 5
    assert summary["imported"] == 4
    assert summary["unmappedSubject"] == ["Mystery Subject"]
    assert summary["missingFile"] == []
    assert summary["failed"] == []

    docs = list(mongo_db.past_papers.find({}))
    assert len(docs) == 4
    comparative = next(d for d in docs if "Comparative" in d["title"])
    assert comparative["subject"] == "Islamic Studies / Ethics"
    assert comparative["paperCode"] == "CE-06"
    physics_titles = sorted(d["title"] for d in docs if d["subject"] == "Physics")
    assert physics_titles == ["Physics 2024 - Paper I", "Physics 2024 - Paper II"]
    for doc in docs:
        assert doc["source"] == "fpsc.gov.pk"
        assert doc["provenance"] == "official"
        assert doc["sha256"]

    # Second run: everything skipped, nothing duplicated.
    summary2 = import_script.run_import(args)
    assert summary2["imported"] == 0
    assert summary2["skippedExisting"] == 4
    assert mongo_db.past_papers.count_documents({}) == 4
