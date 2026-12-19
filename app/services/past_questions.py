"""MongoDB helpers for the ``past_questions`` collection (Phase 3).

Questions are split from official FPSC past papers by
``app.services.past_paper_parser`` and stored one document per question.
No answers are ever stored — FPSC publishes questions only.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.data.subjects import COMPULSORY_SUBJECTS

logger = logging.getLogger(__name__)

PAST_QUESTIONS_COLLECTION = "past_questions"
TOPIC_TAG_CACHE_COLLECTION = "topic_tag_cache"
PIPELINE_STATE_COLLECTION = "pipeline_state"

_COMPULSORY_TITLES = {s["title"] for s in COMPULSORY_SUBJECTS}

TAG_SOURCE_NONE = "none"
TAG_SOURCE_CODE = "code"
TAG_SOURCE_AI = "ai"
TAG_SOURCE_AI_CACHE = "ai-cache"

TAG_STATUS_UNTAGGED = "untagged"
TAG_STATUS_CODE = "code"
TAG_STATUS_AI = "ai"
TAG_STATUS_AI_CACHE = "ai-cache"
TAG_STATUS_AI_PENDING = "ai-pending"
TAG_STATUS_AI_FAILED = "ai-failed"
TAG_STATUS_UNSUPPORTED = "unsupported"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def subject_group(subject_title: str) -> str:
    return "compulsory" if subject_title in _COMPULSORY_TITLES else "optional"


def question_document(
    paper: dict,
    parsed_question: dict,
    *,
    seq: int,
    parser_version: str,
) -> dict:
    """Build one ``past_questions`` document from a parsed question."""
    paper_id = str(paper.get("_id") or paper.get("id") or "")
    subject = paper.get("subject") or ""
    now = utcnow()
    return {
        "_id": f"{paper_id}#{seq:04d}",
        "paperId": paper_id,
        "fileName": paper.get("fileName") or "",
        "paperTitle": paper.get("title") or "",
        "subject": subject,
        "subjectGroup": subject_group(subject),
        "paperCode": paper.get("paperCode") or "",
        "year": paper.get("year"),
        "seq": seq,
        "number": parsed_question.get("number"),
        "questionType": parsed_question.get("questionType") or "descriptive",
        # FPSC publishes questions only — MCQs never carry an answer key.
        "answerStatus": (
            "no_answer"
            if (parsed_question.get("questionType") or "") == "mcq"
            else "not_applicable"
        ),
        "section": parsed_question.get("section") or "",
        "page": parsed_question.get("page"),
        "marks": parsed_question.get("marks"),
        "text": parsed_question.get("text") or "",
        "options": list(parsed_question.get("options") or []),
        "subparts": list(parsed_question.get("subparts") or []),
        "source": "fpsc.gov.pk",
        "provenance": "official",
        "parserVersion": parser_version,
        "tagStatus": TAG_STATUS_UNTAGGED,
        "topicId": None,
        "topicTitle": None,
        "tagSource": TAG_SOURCE_NONE,
        "tagConfidence": None,
        "tagNote": None,
        "taggedAt": None,
        "createdAt": now,
        "updatedAt": now,
    }


_TAG_FIELDS = (
    "tagStatus",
    "tagSource",
    "tagConfidence",
    "tagNote",
    "topicId",
    "topicTitle",
    "taggedAt",
    "tagModel",
    "tagError",
    "attempts",
)


def replace_paper_questions(db, paper_id: str, documents: list[dict]) -> int:
    """Idempotent per-paper replace: delete old docs, insert new ones.

    Tagging progress is preserved: ``_id`` values are deterministic
    (``paperId#seq``), so tag fields from existing documents are copied onto
    the replacements before the swap.
    """
    collection = db[PAST_QUESTIONS_COLLECTION]
    existing = {
        doc["_id"]: doc
        for doc in collection.find({"paperId": paper_id}, {field: 1 for field in _TAG_FIELDS})
    }
    for doc in documents:
        old = existing.get(doc["_id"])
        if old:
            for field in _TAG_FIELDS:
                if field in old:
                    doc[field] = old[field]
    collection.delete_many({"paperId": paper_id})
    if documents:
        collection.insert_many(documents)
    return len(documents)


def count_questions(db) -> int:
    try:
        return db[PAST_QUESTIONS_COLLECTION].count_documents({})
    except Exception:
        logger.exception("Failed to count past questions")
        return -1


def topic_frequency(db) -> list[dict]:
    """Topic counts grouped by subject, year and topic (code-computed)."""
    pipeline = [
        {"$match": {"topicId": {"$ne": None}}},
        {
            "$group": {
                "_id": {
                    "subject": "$subject",
                    "subjectGroup": "$subjectGroup",
                    "year": "$year",
                    "topicId": "$topicId",
                    "topicTitle": "$topicTitle",
                },
                "count": {"$sum": 1},
            }
        },
        {"$sort": {"_id.subject": 1, "_id.year": -1, "count": -1}},
    ]
    try:
        rows = list(db[PAST_QUESTIONS_COLLECTION].aggregate(pipeline))
    except Exception:
        logger.exception("Failed to compute topic frequency")
        return []
    return [
        {
            "subject": row["_id"]["subject"],
            "subjectGroup": row["_id"].get("subjectGroup") or "",
            "year": row["_id"].get("year"),
            "topicId": row["_id"]["topicId"],
            "topicTitle": row["_id"].get("topicTitle") or "",
            "count": row["count"],
        }
        for row in rows
    ]
