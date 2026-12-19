"""Tag ``past_questions`` with syllabus topics (code rules → cache → AI).

Order for every untagged question:

1. ``app.data.past_paper_topics.tag_with_code`` — deterministic keyword rules.
2. ``topic_tag_cache`` collection — previously seen (subject + text) pairs,
   including earlier AI answers, so repeats never cost another API call.
3. Gemini API (only with ``--ai`` and a configured ``GEMINI_API_KEY``), with
   ``GEMINI_REQUEST_PAUSE_SECONDS`` between calls and a daily cap of
   ``GEMINI_DAILY_CALL_CAP`` tracked in the ``pipeline_state`` collection.

``--dry-run`` is read-only: it prints how many questions need AI tagging,
how many unique API calls that means, and how many days the daily cap needs.
Run it before the real job.

Resumable: every question is updated independently; re-running continues
where the last run stopped. ``--limit`` and ``--subject`` narrow the batch.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/tag_past_questions.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/tag_past_questions.py --ai
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.data.past_paper_topics import (  # noqa: E402
    list_topics,
    tag_with_code,
    topic_id_for,
)
from app.services.gemini_client import GeminiError, tag_question_topic  # noqa: E402
from app.services.past_questions import (  # noqa: E402
    PIPELINE_STATE_COLLECTION,
    PAST_QUESTIONS_COLLECTION,
    TAG_SOURCE_AI,
    TAG_SOURCE_AI_CACHE,
    TAG_SOURCE_CODE,
    TAG_STATUS_AI,
    TAG_STATUS_AI_CACHE,
    TAG_STATUS_AI_FAILED,
    TAG_STATUS_AI_PENDING,
    TAG_STATUS_CODE,
    TAG_STATUS_UNTAGGED,
    TOPIC_TAG_CACHE_COLLECTION,
    utcnow,
)
from scripts.pipeline_lib import job_finished, record_progress  # noqa: E402

AI_STATE_ID = "ai-tagging"
MAX_AI_ATTEMPTS = 3


def cache_key(subject: str, text: str, options: list[str]) -> str:
    payload = "\n".join([subject or "", text or "", "|".join(options or [])])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _tag_update(tag_status: str, tag_source: str | None, topic_id, topic_title, **extra):
    update = {
        "$set": {
            "tagStatus": tag_status,
            "tagSource": tag_source,
            "topicId": topic_id,
            "topicTitle": topic_title,
            "taggedAt": utcnow(),
            "updatedAt": utcnow(),
        }
    }
    for key, value in extra.items():
        update["$set"][key] = value
    return update


def _ai_state(db) -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    collection = db[PIPELINE_STATE_COLLECTION]
    doc = collection.find_one({"_id": AI_STATE_ID})
    if not doc or doc.get("day") != today:
        doc = {"_id": AI_STATE_ID, "day": today, "calls": 0}
        collection.replace_one({"_id": AI_STATE_ID}, doc, upsert=True)
    return doc


def _increment_ai_calls(db, doc: dict) -> None:
    doc["calls"] = int(doc.get("calls") or 0) + 1
    db[PIPELINE_STATE_COLLECTION].replace_one({"_id": AI_STATE_ID}, doc)


def _db_size(db) -> dict:
    try:
        stats = db.command("dbStats")
        return {
            "dataSizeBytes": stats.get("dataSize"),
            "storageSizeBytes": stats.get("storageSize"),
            "collections": stats.get("collections"),
        }
    except Exception:
        return {}


def collect_work(db, args) -> dict:
    """Read-only pass: classify every candidate question."""
    query = {"tagStatus": {"$in": [TAG_STATUS_UNTAGGED, TAG_STATUS_AI_PENDING]}}
    if args.retry_failed:
        query["tagStatus"]["$in"].append(TAG_STATUS_AI_FAILED)
    if args.subject:
        query["subject"] = args.subject
    projection = {
        "_id": 1,
        "subject": 1,
        "text": 1,
        "options": 1,
        "tagStatus": 1,
        "attempts": 1,
    }
    docs = list(db[PAST_QUESTIONS_COLLECTION].find(query, projection))
    if args.limit:
        docs = docs[: args.limit]

    code_ops = []
    ai_candidates = []  # (doc, cache_key)
    for doc in docs:
        attempts = int(doc.get("attempts") or 0)
        if doc.get("tagStatus") == TAG_STATUS_AI_FAILED and attempts >= MAX_AI_ATTEMPTS:
            continue
        result = tag_with_code(doc.get("subject") or "", doc.get("text") or "", doc.get("options") or [])
        if result is not None:
            code_ops.append(
                (
                    {"_id": doc["_id"]},
                    _tag_update(TAG_STATUS_CODE, TAG_SOURCE_CODE, result.topic_id, result.topic_title),
                )
            )
        else:
            ai_candidates.append(
                (doc, cache_key(doc.get("subject") or "", doc.get("text") or "", doc.get("options") or []))
            )

    keys = sorted({key for _, key in ai_candidates})
    cached = {}
    if keys:
        for doc in db[TOPIC_TAG_CACHE_COLLECTION].find({"_id": {"$in": keys}}):
            cached[doc["_id"]] = doc

    cache_ops = []
    ai_needed = []  # (doc, key) unique by key later
    seen_keys = set()
    for doc, key in ai_candidates:
        hit = cached.get(key)
        if hit is not None:
            cache_ops.append(
                (
                    {"_id": doc["_id"]},
                    _tag_update(
                        TAG_STATUS_AI_CACHE,
                        TAG_SOURCE_AI_CACHE,
                        hit.get("topicId"),
                        hit.get("topicTitle"),
                    ),
                )
            )
        elif key not in seen_keys:
            seen_keys.add(key)
            ai_needed.append((doc, key))
        else:
            # Duplicate text within this batch: same AI answer will apply;
            # handle after the API call via a second cache lookup pass.
            ai_needed.append((doc, key))
    return {
        "docs": docs,
        "code_ops": code_ops,
        "cache_ops": cache_ops,
        "ai_needed": ai_needed,
        "unique_ai_keys": len(seen_keys),
    }


def apply_bulk_ops(db, ops, job: str = "tag-past-questions") -> int:
    """Apply (filter, update) pairs one by one.

    ``update_one`` is used instead of ``bulk_write`` so the script also runs
    on mongomock (test suite) and stays resumable after interruptions.
    """
    collection = db[PAST_QUESTIONS_COLLECTION]
    applied = 0
    total = len(ops)
    for index, (filter_doc, update) in enumerate(ops, start=1):
        try:
            result = collection.update_one(filter_doc, update)
            applied += result.modified_count
        except Exception:
            continue
        if index % 500 == 0:
            record_progress(
                job,
                status="running",
                progress=f"{index}/{total} deterministic tags applied",
            )
    return applied


def run(args) -> dict:
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    work = collect_work(db, args)
    summary = {
        "dryRun": bool(args.dry_run),
        "aiEnabled": bool(args.ai),
        "geminiConfigured": bool(settings.gemini_api_key.get_secret_value().strip()),
        "dailyCap": settings.gemini_daily_call_cap,
        "candidates": len(work["docs"]),
        "codeTagged": len(work["code_ops"]),
        "cacheHits": len(work["cache_ops"]),
        "aiNeededQuestions": len(work["ai_needed"]),
        "aiCallsNeeded": work["unique_ai_keys"],
        "aiCallsUsed": 0,
        "aiTagged": 0,
        "aiFailed": 0,
        "stoppedByCap": False,
    }

    if args.dry_run:
        cap = settings.gemini_daily_call_cap
        calls = work["unique_ai_keys"]
        if cap > 0:
            summary["daysNeeded"] = -(-calls // cap) if calls else 0
        else:
            summary["daysNeeded"] = None
        summary["dbSize"] = _db_size(db)
        close_client()
        return summary

    # Pass 1+2: deterministic tagging, no AI.
    applied = apply_bulk_ops(db, work["code_ops"] + work["cache_ops"])
    summary["written"] = applied

    # Pass 3: AI tagging for the remainder.
    ai_items = work["ai_needed"]
    if args.ai and settings.gemini_api_key.get_secret_value().strip() and ai_items:
        api_key = settings.gemini_api_key.get_secret_value()
        state = _ai_state(db)
        cap = settings.gemini_daily_call_cap
        pause = settings.gemini_request_pause_seconds
        topics_cache: dict[str, list[dict]] = {}
        cache_collection = db[TOPIC_TAG_CACHE_COLLECTION]
        questions = db[PAST_QUESTIONS_COLLECTION]

        # Group by cache key so duplicates share one API call.
        by_key: dict[str, list[dict]] = {}
        for doc, key in ai_items:
            by_key.setdefault(key, []).append(doc)

        for key, group in by_key.items():
            # cap <= 0 means AI tagging is disabled for the day.
            if cap <= 0 or int(state.get("calls") or 0) >= cap:
                summary["stoppedByCap"] = True
                break
            sample = group[0]
            subject = sample.get("subject") or ""
            if subject not in topics_cache:
                topics_cache[subject] = [
                    {"slug": t["slug"], "title": t["title"], "id": t["id"]}
                    for t in list_topics(subject)
                ]
            topics = topics_cache[subject]
            _increment_ai_calls(db, state)
            summary["aiCallsUsed"] += 1
            try:
                slug = tag_question_topic(
                    api_key=api_key,
                    model=settings.gemini_model,
                    subject_title=subject,
                    topics=topics,
                    question_text=sample.get("text") or "",
                    options=sample.get("options") or [],
                )
            except GeminiError as exc:
                slug = None
                error_text = str(exc)[:200]
            else:
                error_text = ""
            if pause > 0:
                time.sleep(pause)

            if slug:
                topic = next((t for t in topics if t["slug"] == slug), None)
                topic_id = topic["id"] if topic else topic_id_for(subject, slug)
                topic_title = topic["title"] if topic else slug
                try:
                    cache_collection.update_one(
                        {"_id": key},
                        {
                            "$set": {
                                "topicId": topic_id,
                                "topicTitle": topic_title,
                                "topicSlug": slug,
                                "tagSource": TAG_SOURCE_AI,
                                "model": settings.gemini_model,
                                "createdAt": utcnow(),
                            }
                        },
                        upsert=True,
                    )
                except Exception:
                    pass
                for doc in group:
                    questions.update_one(
                        {"_id": doc["_id"]},
                        _tag_update(
                            TAG_STATUS_AI,
                            TAG_SOURCE_AI,
                            topic_id,
                            topic_title,
                            tagModel=settings.gemini_model,
                        ),
                    )
                    summary["aiTagged"] += 1
            else:
                reason = error_text or "model returned no topic"
                for doc in group:
                    questions.update_one(
                        {"_id": doc["_id"]},
                        {
                            "$set": {
                                "tagStatus": TAG_STATUS_AI_FAILED,
                                "tagError": reason,
                                "taggedAt": utcnow(),
                                "updatedAt": utcnow(),
                            },
                            "$inc": {"attempts": 1},
                        },
                    )
                    summary["aiFailed"] += 1
            if summary["aiCallsUsed"] % 20 == 0:
                record_progress(
                    "tag-past-questions",
                    status="running",
                    progress=f"{summary['aiCallsUsed']} AI calls used",
                )
    elif ai_items:
        # Mark leftovers so the queue state is explicit.
        questions = db[PAST_QUESTIONS_COLLECTION]
        for index, (doc, _) in enumerate(ai_items, start=1):
            questions.update_one(
                {"_id": doc["_id"]},
                {
                    "$set": {
                        "tagStatus": TAG_STATUS_AI_PENDING,
                        "updatedAt": utcnow(),
                    }
                },
            )
            if index % 500 == 0:
                record_progress(
                    "tag-past-questions",
                    status="running",
                    progress=f"{index}/{len(ai_items)} queued for AI tagging",
                )

    summary["dbSize"] = _db_size(db)
    summary["aiCallsToday"] = int((_ai_state(db)).get("calls") or 0)
    close_client()
    job_finished(
        "tag-past-questions",
        progress=(
            f"code={summary['codeTagged']} cache={summary['cacheHits']} "
            f"ai={summary['aiTagged']} failed={summary['aiFailed']} "
            f"pending={len(work['ai_needed']) - summary['aiTagged'] - summary['aiFailed']}"
        ),
        aiCallsUsed=summary["aiCallsUsed"],
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai", action="store_true", help="Enable Gemini API calls.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--subject", default="")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    summary = run(args)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
