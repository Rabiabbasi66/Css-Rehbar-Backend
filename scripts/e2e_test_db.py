import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from firebase_admin import auth as firebase_auth  # noqa: E402

from app import db as db_module  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import E2E_TEST_DATABASE, get_database  # noqa: E402
from app.data.subjects import find_subject_by_title  # noqa: E402
from app.services.content_service import PAST_PAPERS_COLLECTION  # noqa: E402
from app.services.curriculum_service import seed_curriculum  # noqa: E402
from app.services.file_storage import create_file_storage  # noqa: E402
from app.services.past_questions import PAST_QUESTIONS_COLLECTION  # noqa: E402
from app.services.firebase_auth import ensure_firebase_app  # noqa: E402
from scripts.admin_role import change_user_role  # noqa: E402

E2E_PROJECT_ID = "demo-css-rehbar-e2e"
E2E_PASSWORD = "E2ePass123!"

TEST_MCQ_SUBJECTS = [
    "English Essay",
    "English Precis & Composition",
    "General Science & Ability",
    "Current Affairs",
    "Pakistan Affairs",
    "Islamic Studies / Ethics",
    "International Relations",
    "Public Administration",
    "History of USA",
    "Gender Studies",
    "Constitutional Law",
    "Urdu Literature",
]
TEST_MCQS_PER_SUBJECT = 30

TEST_USERS = [
    {
        "key": "studentA",
        "email": "student.a@e2e.css-rehbar.test",
        "name": "E2E Student A",
        "role": "student",
        "emailVerified": True,
    },
    {
        "key": "studentB",
        "email": "student.b@e2e.css-rehbar.test",
        "name": "E2E Student B",
        "role": "student",
        "emailVerified": True,
    },
    {
        "key": "unverified",
        "email": "unverified@e2e.css-rehbar.test",
        "name": "E2E Unverified Student",
        "role": "student",
        "emailVerified": False,
    },
    {
        "key": "admin",
        "email": "admin@e2e.css-rehbar.test",
        "name": "E2E Admin",
        "role": "admin",
        "emailVerified": True,
    },
]


def _safe_test_settings():
    settings = get_settings()
    emulator_host = os.environ.get("FIREBASE_AUTH_EMULATOR_HOST", "").strip()
    if os.environ.get("CSS_REHBAR_E2E") != "1":
        raise SystemExit("Refusing to run: CSS_REHBAR_E2E=1 is required.")
    if settings.environment != "test":
        raise SystemExit("Refusing to run: ENVIRONMENT must be 'test'.")
    if settings.mongodb_db_name != E2E_TEST_DATABASE:
        raise SystemExit(
            f"Refusing to run: database must be {E2E_TEST_DATABASE}, got {settings.mongodb_db_name}."
        )
    if settings.firebase_project_id != E2E_PROJECT_ID:
        raise SystemExit(
            f"Refusing to run: Firebase project must be {E2E_PROJECT_ID}, got {settings.firebase_project_id}."
        )
    if not emulator_host:
        raise SystemExit("Refusing to run: FIREBASE_AUTH_EMULATOR_HOST is required.")
    if (settings.google_application_credentials or "").strip():
        raise SystemExit("Refusing to run: GOOGLE_APPLICATION_CREDENTIALS must be empty for E2E.")
    if settings.firebase_service_account_json.get_secret_value().strip():
        raise SystemExit("Refusing to run: FIREBASE_SERVICE_ACCOUNT_JSON must be empty for E2E.")
    return settings, emulator_host


def reset_database():
    settings, emulator_host = _safe_test_settings()
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to reset unexpected database: {db.name}")
    db.client.drop_database(E2E_TEST_DATABASE)
    db_module.close_client()
    db = get_database()
    seeded = seed_curriculum(db)
    return {
        "database": db.name,
        "firebaseProject": settings.firebase_project_id,
        "authEmulator": emulator_host,
        "seeded": seeded,
    }


def _upsert_profile(db, firebase_user, spec):
    now = datetime.now(timezone.utc)
    db.users.update_one(
        {"_id": firebase_user.uid},
        {
            "$setOnInsert": {
                "_id": firebase_user.uid,
                "uid": firebase_user.uid,
                "role": "student",
                "createdAt": now,
                "settings": {},
            },
            "$set": {
                "email": spec["email"],
                "name": spec["name"],
                "emailVerified": bool(firebase_user.email_verified),
                "updatedAt": now,
            },
        },
        upsert=True,
    )


def create_test_users():
    settings, emulator_host = _safe_test_settings()
    ensure_firebase_app(settings)
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to modify unexpected database: {db.name}")

    created = []
    for spec in TEST_USERS:
        try:
            user = firebase_auth.get_user_by_email(spec["email"])
            user = firebase_auth.update_user(
                user.uid,
                password=E2E_PASSWORD,
                email_verified=spec["emailVerified"],
                display_name=spec["name"],
            )
        except firebase_auth.UserNotFoundError:
            user = firebase_auth.create_user(
                email=spec["email"],
                password=E2E_PASSWORD,
                email_verified=spec["emailVerified"],
                display_name=spec["name"],
            )

        _upsert_profile(db, user, spec)
        if spec["role"] == "admin":
            change_user_role(
                db,
                spec["email"],
                "admin",
                actor="e2e-test-script",
                reason="Automated E2E test admin account",
            )
        created.append(
            {
                "key": spec["key"],
                "uid": user.uid,
                "email": spec["email"],
                "emailVerified": bool(user.email_verified),
            }
        )

    return {
        "database": db.name,
        "firebaseProject": settings.firebase_project_id,
        "authEmulator": emulator_host,
        "users": created,
    }


def seed_test_mcqs():
    settings, _ = _safe_test_settings()
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to modify unexpected database: {db.name}")
    now = datetime.now(timezone.utc)
    db.admin_mcqs.delete_many({"_id": {"$regex": "^e2e-mcq-"}})
    documents = []
    for subject_index, subject in enumerate(TEST_MCQ_SUBJECTS, start=1):
        slug = subject.lower().replace("&", "and").replace("/", " ")
        slug = "-".join(part for part in "".join(
            char if char.isalnum() else " " for char in slug
        ).split())
        for number in range(1, TEST_MCQS_PER_SUBJECT + 1):
            mcq_id = f"e2e-mcq-{subject_index:02d}-{number:03d}-{slug[:30]}"
            documents.append(
                {
                    "_id": mcq_id,
                    "id": mcq_id,
                    "subject": subject,
                    "year": 2024,
                    "prompt": f"E2E {subject} question {number}: choose the correct option.",
                    "options": [
                        "Approved answer",
                        "Distractor one",
                        "Distractor two",
                        "Distractor three",
                    ],
                    "correctIndex": 0,
                    "status": "approved",
                    "createdAt": now,
                    "updatedAt": now,
                    "createdBy": "e2e-test-script",
                    "reviewedAt": now,
                    "reviewedBy": "e2e-test-script",
                }
            )
    db.admin_mcqs.insert_many(documents)
    return {
        "database": db.name,
        "firebaseProject": settings.firebase_project_id,
        "subjects": len(TEST_MCQ_SUBJECTS),
        "perSubject": TEST_MCQS_PER_SUBJECT,
        "inserted": len(documents),
    }


def seed_level_test_mcqs():
    """Seed the four approved MCQs that power the baseline level check.

    Runs before the onboarding E2E tests; the larger seed-tests step runs
    later and must not be required for the level test to appear.
    """
    settings, _ = _safe_test_settings()
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to modify unexpected database: {db.name}")
    now = datetime.now(timezone.utc)
    db.admin_mcqs.delete_many({"_id": {"$regex": "^e2e-lt-"}})
    documents = []
    for index in range(1, 5):
        mcq_id = f"e2e-lt-{index:02d}"
        documents.append(
            {
                "_id": mcq_id,
                "id": mcq_id,
                "subject": "Pakistan Affairs",
                "year": 2024,
                "prompt": f"E2E level test question {index}: choose the correct option.",
                "options": [
                    "Approved answer",
                    "Distractor one",
                    "Distractor two",
                    "Distractor three",
                ],
                "correctIndex": 0,
                "status": "approved",
                "createdAt": now,
                "updatedAt": now,
                "createdBy": "e2e-test-script",
                "reviewedAt": now,
                "reviewedBy": "e2e-test-script",
            }
        )
    db.admin_mcqs.insert_many(documents)
    return {
        "database": db.name,
        "firebaseProject": settings.firebase_project_id,
        "inserted": len(documents),
    }


E2E_PAST_PAPER_SPECS = [
    {
        "key": "pa-2024",
        "fileName": "e2e-pakistan-affairs-2024.pdf",
        "title": "Pakistan Affairs 2024",
        "subject": "Pakistan Affairs",
        "year": 2024,
    },
    {
        "key": "econ-2024",
        "fileName": "e2e-economics-2024.pdf",
        "title": "Economics 2024",
        "subject": "Economics",
        "year": 2024,
    },
]
E2E_PAST_PAPER_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def seed_past_papers():
    settings, _ = _safe_test_settings()
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to modify unexpected database: {db.name}")
    storage = create_file_storage(settings, db)
    old_docs = list(
        db[PAST_PAPERS_COLLECTION].find({"_id": {"$regex": "^e2e-pp-"}})
    )
    for doc in old_docs:
        key = doc.get("storageKey")
        if key:
            try:
                storage.delete(key)
            except Exception:
                pass
    db[PAST_PAPERS_COLLECTION].delete_many({"_id": {"$regex": "^e2e-pp-"}})
    db[PAST_QUESTIONS_COLLECTION].delete_many({"paperId": {"$regex": "^e2e-pp-"}})

    now = datetime.now(timezone.utc)
    inserted = []
    for spec in E2E_PAST_PAPER_SPECS:
        subject_record = find_subject_by_title(spec["subject"])
        if subject_record is None:
            raise SystemExit(f"E2E seed subject not found: {spec['subject']}")
        paper_id = f"e2e-pp-{spec['key']}"
        storage_key = f"{paper_id}.pdf"
        pdf_bytes = E2E_PAST_PAPER_PDF + spec["key"].encode("ascii")
        storage.save(storage_key, pdf_bytes)
        document = {
            "_id": paper_id,
            "id": paper_id,
            "fileName": spec["fileName"],
            "title": spec["title"],
            "subject": subject_record["title"],
            "year": spec["year"],
            "paperCode": subject_record["code"],
            "fileSize": len(pdf_bytes),
            "mimeType": "application/pdf",
            "source": "fpsc.gov.pk",
            "provenance": "official",
            "sourceUrl": "https://fpsc.gov.pk",
            "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
            "storageKey": storage_key,
            "uploadedAt": now,
            "uploadedBy": "e2e-test-script",
        }
        db[PAST_PAPERS_COLLECTION].insert_one(document)
        inserted.append(paper_id)

    # Two extracted questions on the Pakistan Affairs paper so the
    # questions panel and questionCount are exercised in E2E.
    pa_paper_id = "e2e-pp-pa-2024"
    db[PAST_QUESTIONS_COLLECTION].insert_many(
        [
            {
                "_id": f"{pa_paper_id}#0001",
                "paperId": pa_paper_id,
                "fileName": "e2e-pakistan-affairs-2024.pdf",
                "paperTitle": "Pakistan Affairs 2024",
                "subject": "Pakistan Affairs",
                "subjectGroup": "compulsory",
                "paperCode": "PA",
                "year": 2024,
                "seq": 1,
                "number": 1,
                "questionType": "descriptive",
                "answerStatus": "not_applicable",
                "section": "Section A",
                "page": 1,
                "marks": 10,
                "text": "E2E question: Discuss the Ideology of Pakistan.",
                "options": [],
                "subparts": [],
                "source": "fpsc.gov.pk",
                "provenance": "official",
                "parserVersion": "e2e",
                "tagStatus": "untagged",
                "topicId": None,
                "topicTitle": None,
                "createdAt": now,
            },
            {
                "_id": f"{pa_paper_id}#0002",
                "paperId": pa_paper_id,
                "fileName": "e2e-pakistan-affairs-2024.pdf",
                "paperTitle": "Pakistan Affairs 2024",
                "subject": "Pakistan Affairs",
                "subjectGroup": "compulsory",
                "paperCode": "PA",
                "year": 2024,
                "seq": 2,
                "number": 2,
                "questionType": "mcq",
                "answerStatus": "no_answer",
                "section": "Section B",
                "page": 2,
                "marks": 1,
                "text": "E2E question: Which body frames the federal budget?",
                "options": ["National Assembly", "Senate", "President", "Cabinet"],
                "subparts": [],
                "source": "fpsc.gov.pk",
                "provenance": "official",
                "parserVersion": "e2e",
                "tagStatus": "untagged",
                "topicId": None,
                "topicTitle": None,
                "createdAt": now,
            },
        ]
    )
    return {
        "database": db.name,
        "firebaseProject": settings.firebase_project_id,
        "inserted": len(inserted),
        "papers": inserted,
    }


def set_user_created_at(email: str, days_ago: int):
    _safe_test_settings()
    cleaned = (email or "").strip().lower()
    if not cleaned:
        raise SystemExit("Refusing to shift createdAt: --email is required.")
    if days_ago is None or days_ago < 0:
        raise SystemExit("Refusing to shift createdAt: --days-ago must be 0 or greater.")
    db = get_database()
    if db.name != E2E_TEST_DATABASE:
        raise SystemExit(f"Refusing to modify unexpected database: {db.name}")
    created_at = datetime.now(timezone.utc) - timedelta(days=days_ago)
    result = db.users.update_one(
        {"email": cleaned},
        {"$set": {"createdAt": created_at, "updatedAt": datetime.now(timezone.utc)}},
    )
    if result.matched_count != 1:
        raise SystemExit(f"Refusing to shift createdAt: no unique test user for {cleaned}.")
    return {
        "database": db.name,
        "email": cleaned,
        "daysAgo": days_ago,
        "createdAt": created_at.isoformat(),
    }


def preflight():
    settings, emulator_host = _safe_test_settings()
    return {
        "safe": True,
        "database": settings.mongodb_db_name,
        "environment": settings.environment,
        "firebaseProject": settings.firebase_project_id,
        "authEmulator": emulator_host,
        "serviceAccountConfigured": bool(
            (settings.google_application_credentials or "").strip()
            or settings.firebase_service_account_json.get_secret_value().strip()
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare isolated CSS Rehbar E2E test data.")
    parser.add_argument(
        "action",
        choices=[
            "preflight",
            "reset",
            "users",
            "seed-tests",
            "seed-level-test",
            "seed-past-papers",
            "set-created-at",
        ],
    )
    parser.add_argument("--email", default="")
    parser.add_argument("--days-ago", type=int, default=None)
    args = parser.parse_args(argv)

    if args.action == "preflight":
        payload = preflight()
    elif args.action == "reset":
        payload = reset_database()
    elif args.action == "seed-tests":
        payload = seed_test_mcqs()
    elif args.action == "seed-level-test":
        payload = seed_level_test_mcqs()
    elif args.action == "seed-past-papers":
        payload = seed_past_papers()
    elif args.action == "set-created-at":
        payload = set_user_created_at(args.email, args.days_ago)
    else:
        payload = create_test_users()
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
