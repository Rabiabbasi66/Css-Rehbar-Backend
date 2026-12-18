import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from firebase_admin import auth as firebase_auth  # noqa: E402

from app import db as db_module  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import E2E_TEST_DATABASE, get_database  # noqa: E402
from app.services.curriculum_service import seed_curriculum  # noqa: E402
from app.services.firebase_auth import ensure_firebase_app  # noqa: E402
from scripts.admin_role import change_user_role  # noqa: E402

E2E_PROJECT_ID = "demo-css-rehbar-e2e"
E2E_PASSWORD = "E2ePass123!"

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
    parser.add_argument("action", choices=["preflight", "reset", "users"])
    args = parser.parse_args(argv)

    if args.action == "preflight":
        payload = preflight()
    elif args.action == "reset":
        payload = reset_database()
    else:
        payload = create_test_users()
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
