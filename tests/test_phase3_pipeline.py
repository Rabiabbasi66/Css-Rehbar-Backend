"""Phase 3 pipeline tests: parser helpers, question docs, tagging, reports.

All tests run offline — no MongoDB, Firebase or Gemini credentials needed.
"""

import io
import json
from pathlib import Path
from types import SimpleNamespace

import mongomock
import pytest

from app.services import gemini_client
from app.services.past_paper_extraction import extract_pdf_document, render_text_file
from app.services.past_paper_parser import parse_paper
from app.services.past_questions import (
    PAST_QUESTIONS_COLLECTION,
    TOPIC_TAG_CACHE_COLLECTION,
    question_document,
    replace_paper_questions,
    subject_group,
    topic_frequency,
)
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION
from scripts import parse_past_papers as parse_script
from scripts import tag_past_questions as tag_script


def make_pdf_bytes(text: str) -> bytes:
    """Minimal single-page PDF with a real text layer (pypdf-readable)."""
    stream = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return out.getvalue()


SAMPLE_PAGES = [
    """FEDERAL PUBLIC SERVICE COMMISSION
COMPETITIVE EXAMINATION - 2024
PAPER: PAKISTAN AFFAIRS
PART-I (MCQS)
MAXIMUM MARKS = 20
Q.1. SELECT THE BEST OPTION.
1. The Kashmir dispute was referred to the United Nations in
(A) 1948 (B) 1956 (C) 1965 (D) 1971
2. Which amendment to the constitution introduced the prime minister?
(A) 8th (B) 18th (C) 21st (D) 22nd
PART-II (DESCRIPTIVE)
MAXIMUM MARKS = 80
Q.2. Discuss the role of the Kashmir dispute in Pakistan's foreign policy. (20)
Q.3. Critically examine the 1973 Constitution. (20)
""",
]


def test_extract_pdf_document_text_layer(tmp_path: Path):
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(make_pdf_bytes("CSS Phase Three Test Paper"))
    doc = extract_pdf_document(pdf, allow_ocr=False)
    assert doc.used_ocr is False
    assert doc.page_count >= 1
    assert "CSS Phase Three Test Paper" in "".join(doc.pages)
    rendered = render_text_file(doc.pages)
    assert "===== PAGE 1 =====" in rendered


def test_pages_from_text_roundtrip():
    rendered = render_text_file(["alpha", "beta"])
    pages = parse_past_papers_pages(rendered)
    assert len(pages) == 2
    assert "alpha" in pages[0] and "beta" in pages[1]


def parse_past_papers_pages(text: str):
    return parse_script.pages_from_text(text)


def test_parse_paper_splits_mcq_and_descriptive():
    parsed = parse_paper(
        subject="Pakistan Affairs",
        year=2024,
        pages=SAMPLE_PAGES,
        canonical_subject="Pakistan Affairs",
        filename_stem="2024_Pakistan-Affairs",
    )
    mcqs = [q for q in parsed.questions if q.question_type == "mcq"]
    desc = [q for q in parsed.questions if q.question_type == "descriptive"]
    assert len(mcqs) == 2
    assert len(desc) == 2
    assert mcqs[0].options == ["1948", "1956", "1965", "1971"]
    assert desc[0].marks == 20
    assert "Kashmir" in desc[0].text


def test_count_flags():
    assert parse_script.count_flags({"mcq": 0, "descriptive": 0, "total": 0}) == ["no-questions"]
    assert parse_script.count_flags({"mcq": 20, "descriptive": 8, "total": 28}) == []
    assert any("mcq-count" in f for f in parse_script.count_flags({"mcq": 3, "descriptive": 5, "total": 8}))


def test_parse_one_unsupported_subject(tmp_path: Path):
    raw = tmp_path / "raw"
    text = tmp_path / "text"
    raw.mkdir()
    text.mkdir()
    pdf = raw / "2024_Pashto.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    (text / "2024_Pashto.txt").write_text("some text", encoding="utf-8")
    args = SimpleNamespace(text_dir=str(text))
    row = {"subject": "Pashto", "year": "2024", "category": "optional", "source_url": ""}
    entry = parse_script.parse_one(pdf, row, args)
    assert entry["parserStatus"] == "unsupported-parser"
    assert entry["questions"] == []


def test_parse_one_missing_text(tmp_path: Path):
    raw = tmp_path / "raw"
    text = tmp_path / "text"
    raw.mkdir()
    text.mkdir()
    pdf = raw / "2024_Pakistan-Affairs.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    args = SimpleNamespace(text_dir=str(text))
    row = {"subject": "Pakistan Affairs", "year": "2024", "category": "compulsory"}
    entry = parse_script.parse_one(pdf, row, args)
    assert entry["parserStatus"] == "missing-text"


def test_parse_one_ok_writes_questions(tmp_path: Path):
    raw = tmp_path / "raw"
    text = tmp_path / "text"
    raw.mkdir()
    text.mkdir()
    pdf = raw / "2024_Pakistan-Affairs.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    rendered = render_text_file(SAMPLE_PAGES)
    (text / "2024_Pakistan-Affairs.txt").write_text(rendered, encoding="utf-8")
    args = SimpleNamespace(text_dir=str(text))
    row = {"subject": "Pakistan Affairs", "year": "2024", "category": "compulsory"}
    entry = parse_script.parse_one(pdf, row, args)
    assert entry["parserStatus"] == "ok"
    assert entry["counts"]["total"] == 4
    assert entry["canonicalSubject"] == "Pakistan Affairs"


def _paper_doc():
    return {
        "_id": "pp-test-1",
        "id": "pp-test-1",
        "fileName": "2024_Pakistan-Affairs.pdf",
        "title": "Pakistan Affairs 2024",
        "subject": "Pakistan Affairs",
        "paperCode": "CE-05",
        "year": 2024,
    }


def test_question_document_and_replace():
    db = mongomock.MongoClient().db
    paper = _paper_doc()
    q = {
        "number": 2,
        "questionType": "descriptive",
        "text": "Discuss Kashmir.",
        "section": "Part-II (Descriptive)",
        "page": 2,
        "marks": 20,
        "options": [],
        "subparts": [],
    }
    doc = question_document(paper, q, seq=1, parser_version="phase3-v1")
    assert doc["_id"] == "pp-test-1#0001"
    assert doc["subjectGroup"] == "compulsory"
    assert doc["tagStatus"] == "untagged"
    assert doc["source"] == "fpsc.gov.pk"
    replace_paper_questions(db, "pp-test-1", [doc])
    replace_paper_questions(db, "pp-test-1", [doc])  # idempotent
    assert db[PAST_QUESTIONS_COLLECTION].count_documents({"paperId": "pp-test-1"}) == 1


def test_subject_group():
    assert subject_group("Pakistan Affairs") == "compulsory"
    assert subject_group("Economics") == "optional"


def _seed_syllabus_topics(db):
    """Minimal official-style syllabus topics for Pakistan Affairs."""
    db[SYLLABUS_TOPICS_COLLECTION].insert_many(
        [
            {
                "_id": "syl-pa-kashmir",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "Kashmir Dispute & Foreign Policy",
                "text": "Pakistan and India Relations Since 1947. The Kashmir Issue.",
                "keywords": ["kashmir", "dispute", "foreign", "policy", "india", "relations"],
                "paper": "PAKISTAN AFFAIRS",
                "status": "draft",
            },
            {
                "_id": "syl-pa-ideology",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "Ideology of Pakistan",
                "text": "Ideology of Pakistan in the light of speeches of Allama Iqbal.",
                "keywords": ["ideology", "pakistan", "iqbal", "jinnah", "speeches"],
                "paper": "PAKISTAN AFFAIRS",
                "status": "draft",
            },
            {
                "_id": "syl-pa-economy",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "Economic Challenges in Pakistan",
                "text": "Economic Conditions, budgets and sectors of economy.",
                "keywords": ["economic", "economy", "budget", "imf", "sectors"],
                "paper": "PAKISTAN AFFAIRS",
                "status": "draft",
            },
        ]
    )


def test_tag_with_syllabus_topics():
    from app.services.syllabus_topics import tag_with_topics

    topics = [
        {
            "_id": "syl-pa-kashmir",
            "subject": "Pakistan Affairs",
            "title": "Kashmir Dispute & Foreign Policy",
            "text": "The Kashmir Issue.",
            "keywords": ["kashmir", "dispute", "foreign", "policy"],
        }
    ]
    result = tag_with_topics(
        "Pakistan Affairs",
        "Discuss the Kashmir dispute and foreign policy towards India.",
        None,
        topics,
    )
    assert result is not None
    assert result["topicId"] == "syl-pa-kashmir"
    assert result["confidence"] is not None
    assert result["matchedTerms"]
    assert result["ambiguous"] is False
    assert tag_with_topics("Pakistan Affairs", "xyzzy quux blorp", None, topics) is None
    assert tag_with_topics("Economics", "Kashmir dispute foreign policy", None, topics) is None


def test_tag_with_topics_ambiguous_two_areas():
    from app.services.syllabus_topics import tag_with_topics

    # Two syllabus topics whose keywords match the question almost equally.
    topics = [
        {
            "_id": "syl-a",
            "subject": "Pakistan Affairs",
            "title": "Kashmir Dispute & Foreign Policy",
            "text": "The Kashmir Issue.",
            "keywords": ["kashmir", "dispute", "foreign", "policy", "india"],
        },
        {
            "_id": "syl-b",
            "subject": "Pakistan Affairs",
            "title": "India Pakistan Relations",
            "text": "Bilateral relations and conflicts.",
            "keywords": ["kashmir", "dispute", "foreign", "policy", "india"],
        },
    ]
    result = tag_with_topics(
        "Pakistan Affairs",
        "Discuss the Kashmir dispute and foreign policy with India.",
        None,
        topics,
    )
    assert result is not None
    assert result["ambiguous"] is True
    assert result["ambiguousTopicId"] in {"syl-a", "syl-b"}
    assert result["topicId"] in {"syl-a", "syl-b"}


def test_tag_with_topics_runner_up_weak_not_ambiguous():
    from app.services.syllabus_topics import tag_with_topics

    topics = [
        {
            "_id": "syl-a",
            "subject": "Pakistan Affairs",
            "title": "Kashmir Dispute & Foreign Policy",
            "text": "The Kashmir Issue.",
            "keywords": ["kashmir", "dispute", "foreign", "policy", "india"],
        },
        {
            "_id": "syl-b",
            "subject": "Pakistan Affairs",
            "title": "Economic Challenges",
            "text": "Budgets and sectors.",
            "keywords": ["economic", "budget", "imf", "sectors"],
        },
    ]
    result = tag_with_topics(
        "Pakistan Affairs",
        "Discuss the Kashmir dispute and foreign policy with India.",
        None,
        topics,
    )
    assert result is not None
    assert result["ambiguous"] is False
    assert result["topicId"] == "syl-a"


def _seed_questions(db):
    paper = _paper_doc()
    base = {
        "paperId": "pp-test-1",
        "subject": "Pakistan Affairs",
        "subjectGroup": "compulsory",
        "year": 2024,
        "options": [],
    }
    db[PAST_QUESTIONS_COLLECTION].insert_many(
        [
            dict(
                base,
                _id="q-code",
                text="Discuss the Kashmir dispute in foreign policy.",
                tagStatus="untagged",
            ),
            dict(
                base,
                _id="q-ai",
                text="xyzzy quux blorp frobnicate.",
                tagStatus="untagged",
            ),
        ]
    )


def test_tag_dry_run_counts(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    args = SimpleNamespace(
        dry_run=True, ai=False, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["candidates"] == 2
    assert summary["codeTagged"] == 1
    assert summary["codeTaggedBySubject"] == {"Pakistan Affairs": 1}
    assert summary["aiBatchesNeeded"] == 1
    assert summary["aiCallsNeeded"] == 1
    assert summary["aiTagged"] == 0
    # Dry run must not write.
    statuses = {
        d["_id"]: d["tagStatus"]
        for d in db[PAST_QUESTIONS_COLLECTION].find({}, {"tagStatus": 1})
    }
    assert statuses == {"q-code": "untagged", "q-ai": "untagged"}


def test_tag_run_code_and_pending(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    args = SimpleNamespace(
        dry_run=False, ai=False, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["codeTagged"] == 1
    assert summary["aiNeededQuestions"] == 1
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-code"})
    assert doc["tagStatus"] == "code"
    assert doc["topicId"] == "syl-pa-kashmir"
    assert doc["tagSource"] == "code"
    assert isinstance(doc["tagConfidence"], float)
    assert doc["tagMatchedTerms"]
    pending = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-ai"})
    assert pending["tagStatus"] == "ai-pending"


def test_tag_ambiguous_question_goes_to_ai_queue(monkeypatch):
    db = mongomock.MongoClient().db
    db[SYLLABUS_TOPICS_COLLECTION].insert_many(
        [
            {
                "_id": "syl-amb-a",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "Kashmir Dispute & Foreign Policy",
                "text": "The Kashmir Issue.",
                "keywords": ["kashmir", "dispute", "foreign", "policy", "india"],
                "status": "draft",
            },
            {
                "_id": "syl-amb-b",
                "kind": "topic",
                "subject": "Pakistan Affairs",
                "title": "India Pakistan Relations",
                "text": "Bilateral relations.",
                "keywords": ["kashmir", "dispute", "foreign", "policy", "india"],
                "status": "draft",
            },
        ]
    )
    db[PAST_QUESTIONS_COLLECTION].insert_one(
        {
            "_id": "q-amb",
            "paperId": "pp-test-1",
            "subject": "Pakistan Affairs",
            "subjectGroup": "compulsory",
            "year": 2024,
            "text": "Discuss the Kashmir dispute and foreign policy with India.",
            "options": [],
            "tagStatus": "untagged",
            "attempts": 0,
        }
    )
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    args = SimpleNamespace(
        dry_run=False, ai=False, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["codeTagged"] == 0
    assert summary["ambiguousBySubject"] == {"Pakistan Affairs": 1}
    assert summary["aiNeededQuestions"] == 1
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-amb"})
    assert doc["tagStatus"] == "ai-pending"
    assert doc["tagNote"] == "ambiguous-code-match"
    assert doc.get("topicId") is None


def test_tag_ai_batch_path_with_fake_client(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    calls = []

    def fake_batch(**kwargs):
        calls.append(kwargs)
        # Return the first allowed topic for every item; also include one
        # bogus id to prove strict validation drops it.
        first = kwargs["topics"][0]["id"]
        result = {item["id"]: first for item in kwargs["items"]}
        result[kwargs["items"][0]["id"]] = "not-a-real-topic"
        return result

    monkeypatch.setattr(tag_script, "tag_questions_batch", fake_batch)
    monkeypatch.setattr(tag_script.time, "sleep", lambda *_: None)
    fake_settings = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(tag_script, "get_settings", lambda: fake_settings)

    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["aiCallsUsed"] == 1
    assert summary["aiBatchesNeeded"] == 1
    assert len(calls) == 1
    assert len(calls[0]["items"]) == 1  # one unique question per batch
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-ai"})
    # The fake returned an invalid topic id -> question stays untagged
    # (ai-cache with null topic) instead of being force-tagged.
    assert doc["tagStatus"] == "ai-cache"
    assert doc["topicId"] is None
    assert summary["aiInvalid"] == 1
    assert db[TOPIC_TAG_CACHE_COLLECTION].count_documents({}) == 1


def test_tag_ai_batch_valid_topic(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    def fake_batch(**kwargs):
        return {item["id"]: kwargs["topics"][0]["id"] for item in kwargs["items"]}

    monkeypatch.setattr(tag_script, "tag_questions_batch", fake_batch)
    monkeypatch.setattr(tag_script.time, "sleep", lambda *_: None)
    fake_settings = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(tag_script, "get_settings", lambda: fake_settings)

    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["aiTagged"] == 1
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-ai"})
    assert doc["tagStatus"] == "ai"
    assert doc["topicId"] == "syl-pa-kashmir"


def test_tag_ai_batch_retries_once_then_fails(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    attempts = []

    def flaky_batch(**kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise gemini_client.GeminiError("invalid reply")
        return {item["id"]: kwargs["topics"][0]["id"] for item in kwargs["items"]}

    monkeypatch.setattr(tag_script, "tag_questions_batch", flaky_batch)
    monkeypatch.setattr(tag_script.time, "sleep", lambda *_: None)
    fake_settings = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(tag_script, "get_settings", lambda: fake_settings)
    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert len(attempts) == 2  # one retry
    assert summary["aiCallsUsed"] == 2  # both attempts count toward the cap
    assert summary["aiTagged"] == 1
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-ai"})
    assert doc["tagStatus"] == "ai"


def test_tag_ai_batch_fails_after_retry(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    attempts = []

    def always_fail(**kwargs):
        attempts.append(1)
        raise gemini_client.GeminiError("boom")

    monkeypatch.setattr(tag_script, "tag_questions_batch", always_fail)
    monkeypatch.setattr(tag_script.time, "sleep", lambda *_: None)
    fake_settings = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=50,
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(tag_script, "get_settings", lambda: fake_settings)
    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert len(attempts) == 2
    assert summary["aiFailed"] == 1
    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "q-ai"})
    assert doc["tagStatus"] == "ai-failed"
    assert doc["attempts"] == 1


def test_tag_ai_daily_cap(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    _seed_questions(db)
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    def fake_batch(**kwargs):
        raise gemini_client.GeminiError("boom")

    monkeypatch.setattr(tag_script, "tag_questions_batch", fake_batch)
    monkeypatch.setattr(tag_script.time, "sleep", lambda *_: None)
    fake_settings = SimpleNamespace(
        gemini_api_key=SimpleNamespace(get_secret_value=lambda: "fake-key"),
        gemini_model="gemini-test",
        gemini_daily_call_cap=0,  # cap of 0 disables AI calls
        gemini_request_pause_seconds=0,
    )
    monkeypatch.setattr(tag_script, "get_settings", lambda: fake_settings)
    args = SimpleNamespace(
        dry_run=False, ai=True, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["aiCallsUsed"] == 0
    assert summary["aiFailed"] == 0


def test_gemini_client_response_parsing(monkeypatch):
    captured = {}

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
                                "parts": [{"text": '{"topic_slug": "foreign-policy-kashmir"}'}]
                            }
                        }
                    ]
                }
            ).encode()

    def fake_urlopen(request, timeout=60):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode())
        return FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    topics = [{"slug": "foreign-policy-kashmir", "title": "Foreign Policy", "id": "x:y"}]
    slug = gemini_client.tag_question_topic(
        api_key="test-key",
        model="gemini-test",
        subject_title="Pakistan Affairs",
        topics=topics,
        question_text="Kashmir policy?",
        options=["a", "b"],
    )
    assert slug == "foreign-policy-kashmir"
    assert "generativelanguage.googleapis.com" in captured["url"]
    assert "key=test-key" in captured["url"]


def test_import_past_questions_retries_transient_db_error(tmp_path, monkeypatch):
    """A transient Atlas timeout on one paper is retried, not failed."""
    import importlib

    from pymongo.errors import AutoReconnect

    import_mod = importlib.import_module("scripts.import_past_questions")
    from app.services.content_service import PAST_PAPERS_COLLECTION

    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    (parsed_dir / "2024_Test-Paper.json").write_text(
        json.dumps(
            {
                "fileName": "2024_Test-Paper.pdf",
                "parserStatus": "ok",
                "canonicalSubject": "Pakistan Affairs",
                "counts": {"total": 1},
                "questions": [
                    {
                        "number": 1,
                        "questionType": "descriptive",
                        "text": "Discuss Kashmir.",
                        "section": "",
                        "page": 1,
                        "marks": 20,
                        "options": [],
                        "subparts": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    db = mongomock.MongoClient().db
    db[PAST_PAPERS_COLLECTION].insert_one(
        {"_id": "pp-retry", "fileName": "2024_Test-Paper.pdf", "subject": "Pakistan Affairs", "year": 2024}
    )
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    monkeypatch.setattr(import_mod.time, "sleep", lambda *_: None)

    real_replace = import_mod.replace_paper_questions
    calls = {"n": 0}

    def flaky_replace(db_arg, paper_id, docs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AutoReconnect("SSL handshake timed out")
        return real_replace(db_arg, paper_id, docs)

    monkeypatch.setattr(import_mod, "replace_paper_questions", flaky_replace)

    args = SimpleNamespace(dry_run=False, parsed_dir=str(parsed_dir))
    summary = import_mod.run(args)
    assert calls["n"] == 2  # one transient failure, one retry
    assert summary["failed"] == []
    assert summary["imported"] == 1
    assert summary["status"] == "done"
    assert db[PAST_QUESTIONS_COLLECTION].count_documents({"paperId": "pp-retry"}) == 1


def test_import_past_questions_repairs_blank_subject_and_keeps_tags(
    tmp_path, monkeypatch
):
    """Regression: paper docs must project subject/title/year/paperCode so
    question docs get the canonical subject — and re-import must repair
    already-imported docs without dropping their topic tags."""
    import importlib

    import_mod = importlib.import_module("scripts.import_past_questions")
    from app.services.content_service import PAST_PAPERS_COLLECTION

    parsed_dir = tmp_path / "parsed"
    parsed_dir.mkdir()
    (parsed_dir / "2024_Pakistan-Affairs.json").write_text(
        json.dumps(
            {
                "fileName": "2024_Pakistan-Affairs.pdf",
                "parserStatus": "ok",
                "canonicalSubject": "Pakistan Affairs",
                "counts": {"total": 1},
                "questions": [
                    {
                        "number": 1,
                        "questionType": "descriptive",
                        "text": "Discuss the Kashmir dispute.",
                        "section": "",
                        "page": 1,
                        "marks": 20,
                        "options": [],
                        "subparts": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    db = mongomock.MongoClient().db
    # Paper doc shaped like the real collection: canonical title in
    # ``subject``, manifest-style title, numeric year.
    db[PAST_PAPERS_COLLECTION].insert_one(
        {
            "_id": "pp-real",
            "fileName": "2024_Pakistan-Affairs.pdf",
            "title": "Pakistan Affairs 2024",
            "subject": "Pakistan Affairs",
            "year": 2024,
            "paperCode": "CE-05",
        }
    )
    # Existing question doc as produced by the buggy projection:
    # blank subject/year, but already code-tagged.
    db[PAST_QUESTIONS_COLLECTION].insert_one(
        {
            "_id": "pp-real#0001",
            "paperId": "pp-real",
            "fileName": "2024_Pakistan-Affairs.pdf",
            "paperTitle": "",
            "subject": "",
            "subjectGroup": "",
            "paperCode": "",
            "year": None,
            "seq": 1,
            "number": 1,
            "questionType": "descriptive",
            "answerStatus": "not_applicable",
            "text": "Discuss the Kashmir dispute.",
            "options": [],
            "subparts": [],
            "tagStatus": "code",
            "tagSource": "code",
            "topicId": "syl-pa-kashmir",
            "topicTitle": "Kashmir Dispute",
            "taggedAt": "2026-01-01T00:00:00+00:00",
        }
    )
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)

    args = SimpleNamespace(dry_run=False, parsed_dir=str(parsed_dir))
    summary = import_mod.run(args)
    assert summary["failed"] == []
    assert summary["imported"] == 1

    doc = db[PAST_QUESTIONS_COLLECTION].find_one({"_id": "pp-real#0001"})
    assert doc["subject"] == "Pakistan Affairs"
    assert doc["subjectGroup"] == "compulsory"
    assert doc["year"] == 2024
    assert doc["paperTitle"] == "Pakistan Affairs 2024"
    assert doc["paperCode"] == "CE-05"
    # Tags survive the repair.
    assert doc["tagStatus"] == "code"
    assert doc["topicId"] == "syl-pa-kashmir"


def test_tag_dry_run_warns_on_blank_subjects(monkeypatch):
    db = mongomock.MongoClient().db
    _seed_syllabus_topics(db)
    # 20 questions with blank subject + 1 normal -> >5% blank.
    for i in range(20):
        db[PAST_QUESTIONS_COLLECTION].insert_one(
            {
                "_id": f"q-blank-{i}",
                "paperId": "pp-x",
                "subject": "",
                "subjectGroup": "",
                "text": f"Question number {i} about nothing.",
                "options": [],
                "tagStatus": "untagged",
            }
        )
    db[PAST_QUESTIONS_COLLECTION].insert_one(
        {
            "_id": "q-ok",
            "paperId": "pp-test-1",
            "subject": "Pakistan Affairs",
            "subjectGroup": "compulsory",
            "text": "Discuss the Kashmir dispute in foreign policy.",
            "options": [],
            "tagStatus": "untagged",
        }
    )
    monkeypatch.setattr("app.db.get_database", lambda: db)
    monkeypatch.setattr("app.db.close_client", lambda: None)
    args = SimpleNamespace(
        dry_run=True, ai=False, retry_failed=False, subject="", limit=0
    )
    summary = tag_script.run(args)
    assert summary["blankSubjectQuestions"] == 20
    assert summary["blankSubjectPct"] == 95.2
    assert summary["warnings"]


def test_topic_frequency(mongo_db):
    now_docs = [
        {
            "_id": f"q{i}",
            "paperId": "p1",
            "subject": "Pakistan Affairs",
            "subjectGroup": "compulsory",
            "year": 2024,
            "topicId": "pakistan-affairs:foreign-policy",
            "topicTitle": "Foreign Policy & Kashmir",
        }
        for i in range(3)
    ]
    now_docs.append(
        {
            "_id": "q9",
            "paperId": "p1",
            "subject": "Pakistan Affairs",
            "subjectGroup": "compulsory",
            "year": 2023,
            "topicId": "pakistan-affairs:ideology-movement",
            "topicTitle": "Ideology & Pakistan Movement",
        }
    )
    mongo_db[PAST_QUESTIONS_COLLECTION].insert_many(now_docs)
    rows = topic_frequency(mongo_db)
    assert len(rows) == 2
    foreign = next(r for r in rows if r["topicId"] == "pakistan-affairs:foreign-policy")
    assert foreign["count"] == 3
    assert foreign["year"] == 2024
