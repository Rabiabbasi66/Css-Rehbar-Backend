"""Offline tests for the study-notes source library and lesson drafting.

No network access: fetch/robots calls are monkeypatched.
"""

import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import curriculum_service  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402


# ---------------------------------------------------------------------------
# build_source_library
# ---------------------------------------------------------------------------


def test_licence_downgrade_nc_sa():
    rec = {"decision": "allowed", "reason": "ok", "licenceFound": "CC BY-NC-SA 4.0"}
    lib._apply_licence_decision(rec)
    assert rec["decision"] == "restricted"
    assert "restricted" in rec["reason"].lower()


def test_licence_keeps_allowed_for_plain_cc_by():
    rec = {"decision": "allowed", "reason": "ok", "licenceFound": "CC BY 4.0"}
    lib._apply_licence_decision(rec)
    assert rec["decision"] == "allowed"


def test_licence_does_not_touch_restricted_or_skipped():
    for decision in ("restricted", "skipped", "not-found"):
        rec = {"decision": decision, "licenceFound": "CC BY-NC"}
        lib._apply_licence_decision(rec)
        assert rec["decision"] == decision


def test_fetch_source_skipped_never_fetches(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("must not fetch skipped sources")

    monkeypatch.setattr(lib, "_http_get", _boom)
    monkeypatch.setattr(lib, "_robots_allows", _boom)
    record = lib.fetch_source(
        {"id": "x", "decision_hint": "skipped", "reason_hint": "prep site"},
        pause=0,
    )
    assert record["decision"] == "skipped"
    assert record["fetched"] is False


def test_fetch_source_robots_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (False, "robots.txt disallows"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not fetch")),
    )
    record = lib.fetch_source(
        {"id": "x", "url": "https://example.com/a", "decision_hint": "allowed"},
        pause=0,
    )
    assert record["decision"] == "skipped"
    assert "robots" in record["reason"].lower()


def test_fetch_source_allowed_writes_text(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda url, timeout=30: (200, b"<html><body>Hello CC BY 4.0 world</body></html>", "text/html"),
    )
    record = lib.fetch_source(
        {
            "id": "src-1",
            "subject": "Pakistan Affairs",
            "title": "T",
            "url": "https://example.com/a",
            "decision_hint": "allowed",
        },
        pause=0,
    )
    assert record["decision"] == "allowed"
    assert record["fetched"] is True
    assert record["savedAs"] == "src-1.txt"
    assert (tmp_path / "src-1.txt").is_file()


def test_fetch_source_nc_page_becomes_restricted(monkeypatch, tmp_path):
    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))
    monkeypatch.setattr(
        lib, "_http_get",
        lambda url, timeout=30: (
            200,
            b"<html><body>Licensed under Creative Commons Attribution-NonCommercial-ShareAlike</body></html>",
            "text/html",
        ),
    )
    record = lib.fetch_source(
        {"id": "src-2", "url": "https://example.com/b", "decision_hint": "allowed"},
        pause=0,
    )
    assert record["decision"] == "restricted"


def test_fetch_source_http_404_not_found(monkeypatch, tmp_path):
    import urllib.error

    monkeypatch.setattr(lib, "RAW_DIR", tmp_path)
    monkeypatch.setattr(lib, "_robots_allows", lambda url: (True, "robots.txt ok"))

    def _raise(url, timeout=30):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(lib, "_http_get", _raise)
    record = lib.fetch_source(
        {"id": "src-3", "url": "https://example.com/missing", "decision_hint": "allowed"},
        pause=0,
    )
    assert record["decision"] == "not-found"
    assert record["httpStatus"] == 404


# ---------------------------------------------------------------------------
# draft_study_lessons helpers
# ---------------------------------------------------------------------------


def test_load_library_only_allowed_and_fetched(tmp_path):
    lines = [
        {"id": "a", "decision": "allowed", "fetched": True},
        {"id": "b", "decision": "restricted", "fetched": True},
        {"id": "c", "decision": "allowed", "fetched": False},
        {"id": "d", "decision": "skipped", "fetched": False},
    ]
    path = tmp_path / "library.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in lines), encoding="utf-8")
    loaded = lessons.load_library(path)
    assert [r["id"] for r in loaded] == ["a"]


def test_keywords_for_topic_filters_stopwords():
    topic = {"title": "Simla Agreement and its impact", "text": "Simla agreement 1972 Kashmir"}
    kws = lessons._keywords_for(topic)
    assert "simla" in kws
    assert "the" not in kws
    assert "and" not in kws
    assert len(kws) <= 12


def test_source_excerpt_picks_keyword_dense_window():
    filler = "lorem ipsum dolor sit amet " * 400
    text = filler + "Indus Waters Treaty 1960 Karachi agreement " + filler
    excerpt = lessons.source_excerpt(text, ["indus", "treaty", "karachi"])
    assert "Indus Waters Treaty" in excerpt
    assert len(excerpt) <= lessons.EXCERPT_CHARS


def test_pick_sources_matches_subject_and_limits(tmp_path):
    raw = tmp_path
    (raw / "s1.txt").write_text("flood 2010 pakistan disaster " * 50, encoding="utf-8")
    (raw / "s2.txt").write_text("unrelated chemistry text " * 50, encoding="utf-8")
    sources = [
        {"id": "s1", "subject": "Pakistan Affairs", "savedAs": "s1.txt", "title": "A", "url": "u", "publisher": "p"},
        {"id": "s2", "subject": "Chemistry", "savedAs": "s2.txt", "title": "B", "url": "u", "publisher": "p"},
    ]
    topic = {"subject": "Pakistan Affairs", "title": "Floods 2010", "text": "flood 2010"}
    picked = lessons.pick_sources(topic, sources, raw_dir=raw)
    assert [p["id"] for p in picked] == ["s1"]
    assert picked[0]["text"]


def test_note_doc_draft_status_and_citations():
    topic = {"_id": "t-1", "subject": "Pakistan Affairs", "title": "Topic", "paper": "PA", "topicNumber": "1"}
    payload = {
        "title": "Lesson",
        "body": "Body text",
        "keyPoints": ["a", "b"],
        "citations": [
            {"source_id": "s1", "title": "Src", "url": "https://x"},
            {"source_id": "s1", "title": "dup", "url": "https://x"},
            {"title": "no id"},
        ],
    }
    doc = lessons._note_doc(topic, payload, insufficient=False, model="m")
    assert doc["_id"] == "note-t-1"
    assert doc["status"] == "ai_draft"
    assert doc["needsScholarReview"] is False
    assert len(doc["citations"]) == 1


def test_note_doc_not_found_and_scholar_review():
    topic = {"_id": "t-2", "subject": "Islamic Studies / Ethics", "title": "Topic"}
    doc = lessons._note_doc(topic, None, insufficient=True, model="")
    assert doc["status"] == "not_found"
    assert doc["needsScholarReview"] is True
    assert doc["body"] == ""


# ---------------------------------------------------------------------------
# curriculum_service study-notes merge
# ---------------------------------------------------------------------------


def _subject_with_topics():
    return {
        "id": "subj-1",
        "topics": [
            {
                "id": curriculum_service.SYLLABUS_TOPIC_PREFIX + "t-1",
                "title": "Topic One",
                "topics": [],
                "lessons": [],
            }
        ],
    }


def test_merge_study_notes_appends_ai_draft(mongo_db):
    mongo_db["study_notes"].insert_one(
        {
            "_id": "note-t-1",
            "topicId": "t-1",
            "status": "ai_draft",
            "topicTitle": "Topic One",
            "body": "Draft body",
            "keyPoints": ["k1"],
            "citations": [{"title": "Src A", "url": "https://a"}],
        }
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    lessons_list = subject["topics"][0]["lessons"]
    assert len(lessons_list) == 1
    assert lessons_list[0]["id"] == "note-t-1"
    assert lessons_list[0]["duration"] == "ai_draft"
    assert "Src A" in lessons_list[0]["summary"]


def test_merge_study_notes_appends_not_found(mongo_db):
    mongo_db["study_notes"].insert_one(
        {"_id": "note-t-1", "topicId": "t-1", "status": "not_found", "topicTitle": "Topic One"}
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    lesson = subject["topics"][0]["lessons"][0]
    assert lesson["duration"] == "not found"
    assert "not found" in lesson["summary"].lower()


def test_merge_study_notes_idempotent(mongo_db):
    mongo_db["study_notes"].insert_one(
        {"_id": "note-t-1", "topicId": "t-1", "status": "ai_draft", "body": "x", "topicTitle": "T"}
    )
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    curriculum_service._merge_study_notes(mongo_db, [subject])
    assert len(subject["topics"][0]["lessons"]) == 1


def test_merge_study_notes_no_collection_is_safe(mongo_db):
    subject = _subject_with_topics()
    curriculum_service._merge_study_notes(mongo_db, [subject])
    assert subject["topics"][0]["lessons"] == []
