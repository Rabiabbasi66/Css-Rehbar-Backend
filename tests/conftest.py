import os
import sys
from pathlib import Path

import mongomock
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ["CORS_ORIGINS"] = "http://localhost:5173,http://127.0.0.1:5173"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["APP_MODE"] = "production"

import app.auth.dependencies as auth_dependencies  # noqa: E402
from app.db import get_database  # noqa: E402
from app.main import app  # noqa: E402
from tests.support import TokenVerifier  # noqa: E402


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def mongo_db():
    db = mongomock.MongoClient().css_rehbar_test
    db.users.create_index("email", unique=True, name="unique_user_email")
    return db


@pytest.fixture
def api_client(mongo_db):
    app.dependency_overrides[get_database] = lambda: mongo_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def token_verifier(monkeypatch) -> TokenVerifier:
    verifier = TokenVerifier()
    monkeypatch.setattr(auth_dependencies, "verify_firebase_id_token", verifier)
    return verifier
