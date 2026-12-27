"""Syllabus foundation tests: extraction helpers, mapping, curriculum
drafts, answer_status guard and tag preservation on re-import.

All tests run offline — no MongoDB, Firebase or Gemini credentials needed.
"""

import json
from types import SimpleNamespace

import mongomock

from app.services import gemini_client
from app.services.content_service import MCQS_COLLECTION, list_approved_mcqs
from app.services.curriculum_service import list_curriculum, seed_curriculum
from app.services.past_questions import (
    PAST_QUESTIONS_COLLECTION,
    question_document,
    replace_paper_questions,
)
from app.services.syllabus_topics import (
    SYLLABUS_TOPICS_COLLECTION,
    canonical_subject_for_paper,
    topic_keywords,
    topic_title,
)
from scripts import extract_syllabus as extract_script
from scripts import import_syllabus as import_script


def _paper_doc():
    return {
        "_id": "pp-x",
        "id": "pp-x",
        "fileName": "2024_Pakistan-Affairs.pdf",
        "title": "Pakistan Affairs 2024",
        "subject": "Pakistan Affairs",
        "paperCode": "CE-05",
        "year": 2024,
    }


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------


def test_topic_title_prefers_dash_segment():
    assert (
        topic_title("Ideology of Pakistan-----definition and elucidation, historical aspects")
        == "Ideology of Pakistan"
    )
    assert topic_title("Land and people of Pakistan------- Geography, Society") == (
        "Land and people of Pakistan"
    )
    assert topic_title("Introduction to Islam.") == "Introduction to Islam"


def test_topic_keywords_use_real_words_only():
    kw = topic_keywords("Kashmir Dispute & Foreign Policy", "The Kashmir Issue.")
    assert "kashmir" in kw and "dispute" in kw and "foreign" in kw
    assert "the" not in kw and "and" not in kw


# --------------------------------------------------------------------------
# PAPER heading -> canonical subject mapping
# --------------------------------------------------------------------------


def test_canonical_subject_for_paper():
    assert canonical_subject_for_paper("PAKISTAN AFFAIRS")["code"] == "CE-05"
    assert canonical_subject_for_paper("ENGLISH (PRECIS & COMPOSITION)")["id"] == (
        "english-precis"
    )
    assert canonical_subject_for_paper("TOWN PLANNING & URBAN MANAGEMENT")["id"] == (
        "town-planning"
    )
    # CE-06 covers both papers of the compulsory slot.
    islamic = canonical_subject_for_paper("ISLAMIC STUDIES")
    comparative = canonical_subject_for_paper("COMPARATIVE STUDY OF MAJOR RELIGIONS")
    assert islamic["code"] == "CE-06"
    assert comparative["code"] == "CE-06"
    assert canonical_subject_for_paper("NO SUCH SUBJECT") is None


# --------------------------------------------------------------------------
# Layout-line parsing (the state machine behind extract_syllabus.py)
# --------------------------------------------------------------------------


def test_topic_start_recognises_numbering_styles():
    assert extract_script._topic_start("I.   Origin of Pashto language") == (
        "I",
        "Origin of Pashto language",
    )
    assert extract_script._topic_start("12.  Nuclear Program of Pakistan") == (
        "12",
        "Nuclear Program of Pakistan",
    )
    assert extract_script._topic_start("A.  Pre-Islamic period") == (
        "A",
        "Pre-Islamic period",
    )
    # RTL sheets print the number after the text.
    assert extract_script._topic_start(" History of Urdu literature     .7") == (
        "7",
        "History of Urdu literature",
    )
    assert extract_script._topic_start("just some prose line") is None


def test_paper_accumulator_collects_topics_and_stops_at_readings():
    paper = extract_script.PaperAccumulator("PAKISTAN AFFAIRS", "100", 1, "url")
    lines = [
        "I.   Ideology of Pakistan-----definition and elucidation",
        "     the Sub-Continent, its downfall.",
        "II.   Land and people of Pakistan------- Geography, Society",
        "     Agriculture, Industry and education.",
        "",
        "SUGGESTED READINGS",
        " 1.  Some Book Title",
    ]
    for line in lines:
        paper.feed_line(line, 15)
    paper.finalize()
    assert len(paper.topics) == 2
    assert paper.topics[0]["number"] == "I"
    assert "Sub-Continent" in paper.topics[0]["text"]
    # Readings are not topics.
    assert all("Some Book" not in t["text"] for t in paper.topics)


def test_paper_accumulator_prose_fallback_for_english_essay():
    paper = extract_script.PaperAccumulator("ENGLISH ESSAY", "100", 1, "url")
    paper.feed_line("Candidates will be required to write one or more Essay in English.", 7)
    paper.feed_line("A wide choice of topics will be given.", 7)
    paper.finalize()
    assert len(paper.topics) == 1
    assert paper.topics[0]["number"] == ""
    assert "Essay" in paper.topics[0]["text"]


def test_import_syllabus_summarize(tmp_path):
    payload = {
        "documents": [
            {"kind": "topic", "_id": "t1", "subject": "Pakistan Affairs"},
            {"kind": "topic", "_id": "t2", "subject": "Pakistan Affairs"},
            {"kind": "coverage", "subject": "Law", "status": "not-found"},
            {"kind": "coverage", "subject": "Pakistan Affairs", "status": "ok"},
        ]
    }
    path = tmp_path / "syllabus_topics.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    docs = import_script.load_documents(path)
    stats = import_script.summarize(docs)
    assert stats["topics"] == 2
    assert stats["subjectsNotFound"] == ["Law"]


# --------------------------------------------------------------------------
# Curriculum draft topics
# --------------------------------------------------------------------------


def test_curriculum_includes_syllabus_drafts(mongo_db):
    seed_curriculum(mongo_db)
    mongo_db[SYLLABUS_TOPICS_COLLECTION].insert_many(
        [
            {
                "_id": "syl-pa-001",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "Kashmir Dispute & Foreign Policy",
                "text": "The Kashmir Issue and Pakistan-India relations.",
                "paper": "PAKISTAN AFFAIRS",
                "topicNumber": "XXII",
                "status": "draft",
            },
            {
                "_id": "syl-econ-001",
                "kind": "topic",
                "subject": "Economics",
                "title": "Microeconomics",
                "text": "Demand, supply and elasticity.",
                "paper": "ECONOMICS",
                "topicNumber": "I",
                "status": "draft",
            },
            {"_id": "coverage-x", "kind": "coverage", "subject": "Law", "status": "ok"},
        ]
    )
    subjects = list_curriculum(mongo_db)
    pa = next(s for s in subjects if s["id"] == "pakistan-affairs")
    draft_ids = [t["id"] for t in pa["topics"] if t.get("status") == "draft"]
    assert "syllabus-syl-pa-001" in draft_ids
    draft = next(t for t in pa["topics"] if t["id"] == "syllabus-syl-pa-001")
    assert draft["lessons"][0]["summary"].startswith("The Kashmir Issue")
    # A subject with no curriculum doc is added from syllabus topics.
    econ = next(s for s in subjects if s["title"] == "Economics")
    assert econ["code"]
    # Coverage docs never become topics.
    law = next((s for s in subjects if s["title"] == "Law"), None)
    assert law is None or not any(t.get("source") == "syllabus" for t in law["topics"])


# --------------------------------------------------------------------------
# answerStatus guard: unkeyed MCQs must never enter mock/Grand tests
# --------------------------------------------------------------------------


def test_past_question_mcq_marked_no_answer():
    q = {
        "number": 1,
        "questionType": "mcq",
        "text": "The Kashmir dispute was referred to the UN in",
        "options": ["1948", "1956"],
    }
    doc = question_document(_paper_doc(), q, seq=1, parser_version="test")
    assert doc["answerStatus"] == "no_answer"
    desc = dict(q, questionType="descriptive")
    assert question_document(_paper_doc(), desc, seq=2, parser_version="t")[
        "answerStatus"
    ] == "not_applicable"


def test_approved_mcqs_excludes_no_answer():
    db = mongomock.MongoClient().db
    base = {
        "subject": "Pakistan Affairs",
        "year": 2024,
        "prompt": "Q?",
        "options": ["a", "b"],
        "correctIndex": 0,
        "status": "approved",
    }
    db[MCQS_COLLECTION].insert_many(
        [
            dict(base, _id="ok-1"),
            dict(base, _id="noans-1", answerStatus="no_answer"),
            dict(base, _id="pend-1", status="pending"),
        ]
    )
    approved = list_approved_mcqs(db)
    ids = {m["id"] for m in approved}
    assert ids == {"ok-1"}


def test_replace_paper_questions_preserves_tags():
    db = mongomock.MongoClient().db
    paper = _paper_doc()
    q = {
        "number": 2,
        "questionType": "descriptive",
        "text": "Discuss Kashmir.",
        "options": [],
        "subparts": [],
    }
    doc = question_document(paper, q, seq=1, parser_version="v1")
    replace_paper_questions(db, "pp-x", [doc])
    db[PAST_QUESTIONS_COLLECTION].update_one(
        {"_id": "pp-x#0001"},
        {"$set": {"tagStatus": "ai", "topicId": "syl-1", "topicTitle": "Kashmir"}},
    )
    # Re-import (e.g. after adding answerStatus) must keep the tag.
    doc2 = question_document(paper, q, seq=1, parser_version="v2")
    replace_paper_questions(db, "pp-x", [doc2])
    stored = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "pp-x#0001"})
    assert stored["tagStatus"] == "ai"
    assert stored["topicId"] == "syl-1"
    assert stored["parserVersion"] == "v2"


# --------------------------------------------------------------------------
# Gemini batch client strict validation
# --------------------------------------------------------------------------


def test_gemini_batch_strict_validation(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            [
                                                {"id": "k1", "topic_id": "t-allowed"},
                                                {"id": "k2", "topic_id": "t-bogus"},
                                                {"id": "k3", "topic_id": None},
                                                {"id": "k-unknown", "topic_id": "t-allowed"},
                                            ]
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                }
            ).encode()

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResponse())
    topics = [{"id": "t-allowed", "title": "Kashmir", "paper": "PA"}]
    items = [
        {"id": "k1", "text": "q1", "options": []},
        {"id": "k2", "text": "q2", "options": []},
        {"id": "k3", "text": "q3", "options": []},
        {"id": "k4", "text": "q4", "options": []},
    ]
    result = gemini_client.tag_questions_batch(
        api_key="k",
        model="m",
        subject_title="Pakistan Affairs",
        topics=topics,
        items=items,
    )
    assert result == {"k1": "t-allowed", "k2": None, "k3": None, "k4": None}
