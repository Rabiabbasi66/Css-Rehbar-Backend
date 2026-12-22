"""Offline tests for MongoDB timeout/DNS resilience and transient retries."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import mongomock
import pytest
from pydantic import SecretStr

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import db as app_db  # noqa: E402
from app.config import Settings  # noqa: E402
from app.services import gemini_client, network  # noqa: E402
from app.services.past_questions import (  # noqa: E402
    PAST_QUESTIONS_COLLECTION,
    PIPELINE_STATE_COLLECTION,
)
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import backup_data, draft_study_lessons, embed_rag_chunks  # noqa: E402
from scripts import tag_past_questions as tag_script  # noqa: E402


def test_mongodb_timeout_settings_defaults_and_env(monkeypatch) -> None:
    settings = Settings(_env_file=None)
    assert settings.mongodb_server_selection_timeout_ms == 20000
    assert settings.mongodb_connect_timeout_ms == 20000
    assert settings.mongodb_socket_timeout_ms == 60000
    assert settings.mongodb_dns_fallback_servers == "1.1.1.1,1.0.0.1"

    monkeypatch.setenv("MONGODB_SOCKET_TIMEOUT_MS", "45000")
    monkeypatch.setenv("MONGODB_CONNECT_TIMEOUT_MS", "25000")
    monkeypatch.setenv("MONGODB_DNS_SERVERS", "9.9.9.9; 1.1.1.1")
    custom = Settings(_env_file=None)
    assert custom.mongodb_socket_timeout_ms == 45000
    assert custom.mongodb_connect_timeout_ms == 25000
    assert custom.mongodb_dns_servers == "9.9.9.9,1.1.1.1"


def test_get_client_uses_configured_timeouts(monkeypatch) -> None:
    captured = {}

    class FakeClient:
        def __init__(self, uri, **kwargs):
            captured["uri"] = uri
            captured["kwargs"] = kwargs

        def close(self):
            pass

    settings = SimpleNamespace(
        mongodb_uri=SecretStr("mongodb://localhost:27017/css_rehbar"),
        mongodb_server_selection_timeout_ms=21000,
        mongodb_connect_timeout_ms=22000,
        mongodb_socket_timeout_ms=63000,
        mongodb_dns_servers="",
        mongodb_dns_fallback_servers="",
    )
    monkeypatch.setattr(app_db, "get_settings", lambda: settings)
    monkeypatch.setattr(app_db, "MongoClient", FakeClient)
    app_db.close_client()
    try:
        client = app_db.get_client()
        assert client is not None
        assert captured["kwargs"]["serverSelectionTimeoutMS"] == 21000
        assert captured["kwargs"]["connectTimeoutMS"] == 22000
        assert captured["kwargs"]["socketTimeoutMS"] == 63000
    finally:
        app_db.close_client()


def test_dns_nameserver_order_and_srv_resolver(monkeypatch) -> None:
    settings = SimpleNamespace(
        mongodb_dns_servers="9.9.9.9, 1.1.1.1",
        mongodb_dns_fallback_servers="8.8.8.8",
    )
    monkeypatch.setattr(app_db, "_system_dns_nameservers", lambda: ["5.5.5.5"])
    assert app_db._ordered_dns_nameservers(settings) == [
        "9.9.9.9",
        "1.1.1.1",
        "5.5.5.5",
        "8.8.8.8",
    ]

    resolver = app_db._mongodb_dns_resolver(
        settings, "mongodb+srv://cluster0.example.mongodb.net/"
    )
    assert resolver is not None
    assert resolver.nameservers == ["9.9.9.9", "1.1.1.1", "5.5.5.5", "8.8.8.8"]
    assert app_db._mongodb_dns_resolver(settings, "mongodb://localhost:27017") is None


def test_transient_error_classification() -> None:
    assert network.is_transient_error(
        gemini_client.GeminiError("Gemini embed request failed: RemoteDisconnected")
    )
    assert network.is_transient_error(TimeoutError("read operation timed out"))
    assert network.is_transient_error(
        Exception("The resolution lifetime expired after 5.000 seconds")
    )
    assert not network.is_transient_error(
        gemini_client.GeminiError("Gemini reply was not valid JSON.")
    )
    assert "\n" not in network.friendly_network_error(
        TimeoutError("read operation timed out")
    )


class _FlakyCollection:
    def __init__(self, failures: int = 1):
        self.failures = failures
        self.calls = 0
        self.batch_size = None

    def find(self, _query, batch_size=0):
        self.calls += 1
        self.batch_size = batch_size
        if self.calls <= self.failures:
            raise TimeoutError("read operation timed out")
        return iter([{"_id": "doc-1"}, {"_id": "doc-2"}])


def test_backup_collection_retries_transient_timeout(tmp_path, monkeypatch) -> None:
    collection = _FlakyCollection(failures=1)
    monkeypatch.setattr(backup_data.time, "sleep", lambda _seconds: None)

    path = tmp_path / "collection.jsonl"
    count = backup_data._export_collection(collection, path)

    assert count == 2
    assert collection.calls == 2
    assert collection.batch_size == backup_data.BACKUP_BATCH_SIZE
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_backup_failure_leaves_no_complete_folder(tmp_path, monkeypatch) -> None:
    class AlwaysTimeout:
        def find(self, _query, batch_size=0):
            raise TimeoutError("read operation timed out")

    class FakeDB:
        name = "fake_db"

        def command(self, *_args, **_kwargs):
            return {"dataSize": 1, "storageSize": 1, "collections": 1}

        def list_collection_names(self):
            return ["rag_chunks"]

        def __getitem__(self, _name):
            return AlwaysTimeout()

    monkeypatch.setattr(backup_data.time, "sleep", lambda _seconds: None)
    out_dir = tmp_path / "backups"

    with pytest.raises(TimeoutError):
        backup_database = backup_data.backup_database
        backup_database(FakeDB(), out_dir, now=None)

    assert out_dir.exists()
    assert list(out_dir.iterdir()) == []


def test_embed_transient_retry_does_not_spend_quota(monkeypatch, mongo_db) -> None:
    col = mongo_db["rag_chunks"]
    col.insert_one(
        {
            "_id": "chunk-1",
            "kind": "source",
            "subject": "Pakistan Affairs",
            "text": "x" * 300,
            "chunkHash": "hash-1",
            "use_scope": "production_ok",
        }
    )
    monkeypatch.setattr("app.db.get_database", lambda: mongo_db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(embed_rag_chunks.time, "sleep", lambda _seconds: None)

    attempts = 0

    def flaky_embed(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise gemini_client.GeminiError(
                "Gemini embed request failed: RemoteDisconnected"
            )
        return [[0.5] * kwargs["output_dimensionality"]]

    monkeypatch.setattr(gemini_client, "embed_texts_batch", flaky_embed)
    fake_settings = SimpleNamespace(
        app_mode="personal",
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_embedding_model="gemini-test",
        gemini_embedding_batch_size=50,
        gemini_embedding_daily_cap=900,
        gemini_embedding_pause_seconds=0,
        rag_vector_dims=768,
    )
    monkeypatch.setattr(embed_rag_chunks, "get_settings", lambda: fake_settings)

    result = embed_rag_chunks.run(SimpleNamespace(apply=True, kind=None, subject=None))

    assert attempts == 3
    assert result["embeddedNow"] == 1
    assert result["errors"] == []
    state = mongo_db[PIPELINE_STATE_COLLECTION].find_one({"_id": "rag-embed"})
    assert state["calls"] == 1
    assert state["embedded"] == 1


def _tag_settings():
    return SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )


def _seed_tag_question(mongo_db):
    mongo_db[SYLLABUS_TOPICS_COLLECTION].insert_one(
        {
            "_id": "syl-1",
            "kind": "topic",
            "subject": "Pakistan Affairs",
            "title": "Kashmir Dispute",
            "text": "Kashmir dispute and foreign policy.",
            "keywords": ["kashmir", "dispute", "foreign", "policy"],
            "paper": "PAKISTAN AFFAIRS",
            "status": "draft",
        }
    )
    mongo_db[PAST_QUESTIONS_COLLECTION].insert_one(
        {
            "_id": "q-transient",
            "paperId": "paper-1",
            "subject": "Pakistan Affairs",
            "subjectGroup": "compulsory",
            "year": 2024,
            "text": "xyzzy quux blorp frobnicate.",
            "options": [],
            "tagStatus": "untagged",
            "attempts": 0,
        }
    )


def _patch_tag_run(monkeypatch, mongo_db):
    monkeypatch.setattr("app.db.get_database", lambda: mongo_db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(tag_script, "get_settings", _tag_settings)
    monkeypatch.setattr(tag_script.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(tag_script, "record_progress", lambda *args, **kwargs: {})
    monkeypatch.setattr(tag_script, "job_finished", lambda *args, **kwargs: {})


def test_tag_transient_retry_does_not_spend_quota(monkeypatch, mongo_db) -> None:
    _seed_tag_question(mongo_db)
    _patch_tag_run(monkeypatch, mongo_db)
    attempts = 0

    def flaky_batch(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise gemini_client.GeminiError(
                "Gemini request failed: RemoteDisconnected"
            )
        return {
            item["id"]: kwargs["topics"][0]["id"] for item in kwargs["items"]
        }

    monkeypatch.setattr(tag_script, "tag_questions_batch", flaky_batch)
    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )

    summary = tag_script.run(args)

    assert attempts == 3
    assert summary["aiCallsUsed"] == 1
    assert summary["aiTagged"] == 1
    assert summary["aiFailed"] == 0
    state = mongo_db[PIPELINE_STATE_COLLECTION].find_one({"_id": "ai-tagging"})
    assert state["calls"] == 1
    doc = mongo_db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-transient"})
    assert doc["tagStatus"] == "ai"


def test_tag_transient_exhaustion_stays_pending(monkeypatch, mongo_db) -> None:
    _seed_tag_question(mongo_db)
    _patch_tag_run(monkeypatch, mongo_db)
    attempts = 0

    def always_transient(**kwargs):
        nonlocal attempts
        attempts += 1
        raise gemini_client.GeminiError("Gemini request failed: TimeoutError")

    monkeypatch.setattr(tag_script, "tag_questions_batch", always_transient)
    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )

    summary = tag_script.run(args)

    assert attempts == 4
    assert summary["aiCallsUsed"] == 0
    assert summary["aiFailed"] == 0
    assert summary["aiTransientBatches"] == 1
    assert summary["aiTransientQuestions"] == 1
    state = mongo_db[PIPELINE_STATE_COLLECTION].find_one({"_id": "ai-tagging"})
    assert state["calls"] == 0
    doc = mongo_db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-transient"})
    assert doc["tagStatus"] == "untagged"
    assert doc.get("attempts", 0) == 0


def _patch_draft_run(monkeypatch, mongo_db):
    monkeypatch.setattr("app.db.get_database", lambda: mongo_db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(draft_study_lessons.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        draft_study_lessons, "record_progress", lambda *args, **kwargs: {}
    )
    fake_settings = SimpleNamespace(
        app_mode="personal",
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(draft_study_lessons, "get_settings", lambda: fake_settings)


def _seed_draft_topic(mongo_db):
    mongo_db[SYLLABUS_TOPICS_COLLECTION].insert_one(
        {
            "_id": "topic-1",
            "kind": "topic",
            "subject": "Pakistan Affairs",
            "title": "Kashmir Dispute",
            "text": "Kashmir dispute.",
            "paper": "PAKISTAN AFFAIRS",
            "status": "draft",
        }
    )


def _patch_draft_sources(monkeypatch):
    monkeypatch.setattr(
        draft_study_lessons,
        "load_library",
        lambda app_mode="personal": [{"id": "src-1", "pubYear": 2024}],
    )
    monkeypatch.setattr(
        draft_study_lessons,
        "pick_sources",
        lambda topic, sources: [
            {
                "id": "src-1",
                "title": "Source",
                "publisher": "Test",
                "url": "https://example.com",
                "text": "excerpt",
                "useScope": "production_ok",
            }
        ],
    )


def test_draft_transient_retry_does_not_spend_quota(monkeypatch, mongo_db) -> None:
    _seed_draft_topic(mongo_db)
    _patch_draft_run(monkeypatch, mongo_db)
    _patch_draft_sources(monkeypatch)
    attempts = 0

    def flaky_draft(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise gemini_client.GeminiError(
                "Gemini request failed: RemoteDisconnected"
            )
        return {
            "title": "Lesson",
            "body": "Body",
            "keyPoints": [],
            "citations": [{"source_id": "src-1", "title": "Source", "url": "u"}],
            "sections": {},
        }

    monkeypatch.setattr(draft_study_lessons, "draft_lesson", flaky_draft)
    args = SimpleNamespace(
        subject=None, topic_id=None, dry_run=False, refresh=True
    )

    summary = draft_study_lessons.run(args)

    assert attempts == 3
    assert summary["drafted"] == 1
    assert summary["callsUsed"] == 1
    assert summary["failed"] == 0
    state = mongo_db[PIPELINE_STATE_COLLECTION].find_one(
        {"_id": "ai-lesson-drafting"}
    )
    assert state["calls"] == 1
    assert mongo_db["study_notes"].count_documents({}) == 1


def test_draft_transient_exhaustion_is_not_permanent(monkeypatch, mongo_db) -> None:
    _seed_draft_topic(mongo_db)
    _patch_draft_run(monkeypatch, mongo_db)
    _patch_draft_sources(monkeypatch)
    attempts = 0

    def always_transient(**kwargs):
        nonlocal attempts
        attempts += 1
        raise gemini_client.GeminiError("Gemini request failed: TimeoutError")

    monkeypatch.setattr(draft_study_lessons, "draft_lesson", always_transient)
    args = SimpleNamespace(
        subject=None, topic_id=None, dry_run=False, refresh=True
    )

    summary = draft_study_lessons.run(args)

    assert attempts == 4
    assert summary["transientFailures"] == 1
    assert summary["failed"] == 0
    assert summary["callsUsed"] == 0
    state = mongo_db[PIPELINE_STATE_COLLECTION].find_one(
        {"_id": "ai-lesson-drafting"}
    )
    assert state["calls"] == 0
    assert mongo_db["study_notes"].count_documents({}) == 0
