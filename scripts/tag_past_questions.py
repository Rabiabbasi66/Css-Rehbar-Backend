"""Tag ``past_questions`` with official syllabus topics (code → cache → AI).

Order for every untagged question:

1. ``app.services.syllabus_topics.tag_with_topics`` — deterministic keyword
   matching against the REAL FPSC syllabus topic titles stored in the
   ``syllabus_topics`` collection (run ``extract_syllabus.py`` +
   ``import_syllabus.py`` first).
2. ``topic_tag_cache`` collection — previously seen (subject + text) pairs,
   including earlier AI answers, so repeats never cost another API call.
3. Gemini API (only with ``--ai`` and a configured ``GEMINI_API_KEY``), in
   batches of ``AI_BATCH_SIZE`` questions per call, compulsory subjects
   first, with ``GEMINI_REQUEST_PAUSE_SECONDS`` between calls and a daily
   cap of ``GEMINI_DAILY_CALL_CAP`` tracked in ``pipeline_state``.

``--dry-run`` is read-only: it prints how many questions need AI tagging,
how many API calls (batches) that means, and how many days the daily cap
needs. Run it before the real job.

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
from app.services.gemini_client import GeminiError, tag_questions_batch  # noqa: E402
from app.services.network import (  # noqa: E402
    friendly_network_error,
    is_network_error,
    is_transient_error,
    transient_retry_delay,
)
from app.services.syllabus_topics import (  # noqa: E402
    SYLLABUS_TOPICS_COLLECTION,
    tag_with_topics,
    topics_for_subject,
)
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
AI_BATCH_SIZE = 20

_GROUP_ORDER = {"compulsory": 0, "optional": 1, "": 2}


def cache_key(subject: str, text: str, options: list[str]) -> str:
    payload = "\n".join([subject or "", text or "", "|".join(options or [])])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _tag_update(
    tag_status: str,
    tag_source: str | None,
    topic_id,
    topic_title,
    tag_confidence=None,
    **extra,
):
    update = {
        "$set": {
            "tagStatus": tag_status,
            "tagSource": tag_source,
            "tagConfidence": tag_confidence,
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


def load_syllabus_topics(db) -> list[dict]:
    """All official syllabus topic docs (kind == "topic")."""
    try:
        return list(db[SYLLABUS_TOPICS_COLLECTION].find({"kind": "topic"}))
    except Exception:
        return []


def collect_work(db, args, syllabus_topics: list[dict]) -> dict:
    """Read-only pass: classify every candidate question."""
    query = {"tagStatus": {"$in": [TAG_STATUS_UNTAGGED, TAG_STATUS_AI_PENDING]}}
    if args.retry_failed:
        query["tagStatus"]["$in"].append(TAG_STATUS_AI_FAILED)
    if args.subject:
        query["subject"] = args.subject
    projection = {
        "_id": 1,
        "subject": 1,
        "subjectGroup": 1,
        "text": 1,
        "options": 1,
        "tagStatus": 1,
        "attempts": 1,
    }
    docs = list(db[PAST_QUESTIONS_COLLECTION].find(query, projection))
    if args.limit:
        docs = docs[: args.limit]

    code_ops = []
    code_by_subject: dict[str, int] = {}
    code_confidences: list[float] = []
    ambiguous_notes: dict[str, dict] = {}
    ambiguous_by_subject: dict[str, int] = {}
    ai_candidates = []  # (doc, cache_key)
    for doc in docs:
        attempts = int(doc.get("attempts") or 0)
        if doc.get("tagStatus") == TAG_STATUS_AI_FAILED and attempts >= MAX_AI_ATTEMPTS:
            continue
        subject = doc.get("subject") or ""
        result = tag_with_topics(
            subject,
            doc.get("text") or "",
            doc.get("options") or [],
            syllabus_topics,
        )
        if result is not None and not result.get("ambiguous"):
            code_ops.append(
                (
                    {"_id": doc["_id"]},
                    _tag_update(
                        TAG_STATUS_CODE,
                        TAG_SOURCE_CODE,
                        result["topicId"],
                        result["topicTitle"],
                        tag_confidence=result.get("confidence"),
                        tagMatchedTerms=list(result.get("matchedTerms") or []),
                    ),
                )
            )
            code_by_subject[subject] = code_by_subject.get(subject, 0) + 1
            if result.get("confidence") is not None:
                code_confidences.append(float(result["confidence"]))
        else:
            if result is not None and result.get("ambiguous"):
                # Two syllabus topics matched almost equally — do not trust
                # the code tag; queue for AI and keep a note for review.
                ambiguous_notes[str(doc["_id"])] = {
                    "codeTopicTitle": result.get("topicTitle") or "",
                    "ambiguousTopicTitle": result.get("ambiguousTopicTitle") or "",
                }
                ambiguous_by_subject[subject] = ambiguous_by_subject.get(subject, 0) + 1
            ai_candidates.append(
                (doc, cache_key(subject, doc.get("text") or "", doc.get("options") or []))
            )

    keys = sorted({key for _, key in ai_candidates})
    cached = {}
    if keys:
        for doc in db[TOPIC_TAG_CACHE_COLLECTION].find({"_id": {"$in": keys}}):
            cached[doc["_id"]] = doc

    source_by_subject: dict[str, dict[str, int]] = {
        subject: {"code": count, "ai-cache": 0, "ai": 0}
        for subject, count in code_by_subject.items()
    }

    def _bump(subject: str, source: str) -> None:
        entry = source_by_subject.setdefault(subject, {"code": 0, "ai-cache": 0, "ai": 0})
        entry[source] = entry.get(source, 0) + 1

    cache_ops = []
    ai_needed = []  # (doc, key) unique by key later
    seen_keys = set()
    for doc, key in ai_candidates:
        subject = doc.get("subject") or ""
        hit = cached.get(key)
        if hit is not None:
            _bump(subject, "ai-cache")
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
            _bump(subject, "ai")
            ai_needed.append((doc, key))
        else:
            # Duplicate text within this batch: same AI answer will apply;
            # handle after the API call via a second cache lookup pass.
            _bump(subject, "ai")
            ai_needed.append((doc, key))
    return {
        "docs": docs,
        "code_ops": code_ops,
        "code_by_subject": code_by_subject,
        "code_confidences": code_confidences,
        "ambiguous_notes": ambiguous_notes,
        "ambiguous_by_subject": ambiguous_by_subject,
        "source_by_subject": source_by_subject,
        "cache_ops": cache_ops,
        "ai_needed": ai_needed,
        "unique_ai_keys": len(seen_keys),
    }


def plan_ai_batches(ai_needed: list[tuple[dict, str]], batch_size: int = AI_BATCH_SIZE) -> list[dict]:
    """Group questions into per-subject AI batches (compulsory first).

    Questions sharing a cache key are grouped so one API item covers all of
    them. Returns ``[{"subject", "subjectGroup", "keys": [key, ...],
    "groups": {key: {"docs": [...], "sample": doc}}}]`` chunked to
    ``batch_size`` keys per batch.
    """
    # key -> {"docs": [doc,...], "sample": doc}
    key_groups: dict[str, dict] = {}
    for doc, key in ai_needed:
        group = key_groups.setdefault(key, {"docs": [], "sample": doc})
        group["docs"].append(doc)

    by_subject: dict[tuple[str, str], list[str]] = {}
    for key, group in key_groups.items():
        doc = group["sample"]
        subject = doc.get("subject") or ""
        gname = doc.get("subjectGroup") or ("compulsory" if subject else "")
        by_subject.setdefault((gname, subject), []).append(key)

    batches: list[dict] = []
    ordered = sorted(
        by_subject.items(),
        key=lambda kv: (_GROUP_ORDER.get(kv[0][0], 2), kv[0][1]),
    )
    for (gname, subject), keys in ordered:
        for start in range(0, len(keys), batch_size):
            chunk = keys[start : start + batch_size]
            batches.append(
                {
                    "subject": subject,
                    "subjectGroup": gname,
                    "keys": chunk,
                    "groups": {k: key_groups[k] for k in chunk},
                }
            )
    return batches


def apply_bulk_ops(db, ops, job: str = "tag-past-questions") -> int:
    """Apply (filter, update) pairs in chunks.

    ``bulk_write`` sends hundreds of updates in one round-trip — important
    for remote MongoDB (Atlas) where per-document ``update_one`` calls cost
    ~100-300 ms each. Falls back to one-by-one ``update_one`` when the
    driver/backend does not support bulk writes (e.g. mongomock), which
    also keeps the script resumable after interruptions.
    """
    from pymongo import UpdateOne

    collection = db[PAST_QUESTIONS_COLLECTION]
    applied = 0
    total = len(ops)
    chunk_size = 500
    for start in range(0, total, chunk_size):
        chunk = ops[start : start + chunk_size]
        done = False
        try:
            result = collection.bulk_write(
                [UpdateOne(filter_doc, update) for filter_doc, update in chunk],
                ordered=False,
            )
            applied += result.modified_count
            done = True
        except Exception:
            pass
        if not done:
            for filter_doc, update in chunk:
                try:
                    result = collection.update_one(filter_doc, update)
                    applied += result.modified_count
                except Exception:
                    continue
        index = min(start + chunk_size, total)
        if index % 500 == 0 or index == total:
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
    syllabus_topics = load_syllabus_topics(db)
    work = collect_work(db, args, syllabus_topics)
    batches = plan_ai_batches(work["ai_needed"])
    cap = settings.gemini_daily_call_cap
    blank_subjects = sum(
        1 for doc in work["docs"] if not (doc.get("subject") or "").strip()
    )
    blank_pct = (
        round(100 * blank_subjects / len(work["docs"]), 1) if work["docs"] else 0.0
    )
    warnings = []
    if blank_pct > 5:
        warnings.append(
            f"{blank_subjects} of {len(work['docs'])} candidate questions "
            f"({blank_pct}%) have a blank subject — the code tagger cannot "
            "match them and they would all go to the AI queue. Re-run "
            "import_past_questions.py to repair the documents first."
        )
    summary = {
        "dryRun": bool(args.dry_run),
        "warnings": warnings,
        "blankSubjectQuestions": blank_subjects,
        "blankSubjectPct": blank_pct,
        "aiEnabled": bool(args.ai),
        "geminiConfigured": bool(settings.gemini_api_key.get_secret_value().strip()),
        "dailyCap": cap,
        "syllabusTopics": len(syllabus_topics),
        "candidates": len(work["docs"]),
        "codeTagged": len(work["code_ops"]),
        "codeTaggedBySubject": work["code_by_subject"],
        "codeConfidenceMean": (
            round(sum(work["code_confidences"]) / len(work["code_confidences"]), 3)
            if work["code_confidences"]
            else None
        ),
        "ambiguousBySubject": work["ambiguous_by_subject"],
        "tagSourceBySubject": work["source_by_subject"],
        "cacheHits": len(work["cache_ops"]),
        "aiNeededQuestions": len(work["ai_needed"]),
        "aiCallsNeeded": len(batches),
        "aiBatchesNeeded": len(batches),
        "batchSize": AI_BATCH_SIZE,
        "aiCallsUsed": 0,
        "aiTagged": 0,
        "aiFailed": 0,
        "aiInvalid": 0,
        "aiTransientBatches": 0,
        "aiTransientQuestions": 0,
        "stoppedByCap": False,
    }

    if args.dry_run:
        calls = len(batches)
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

    # Pass 3: AI tagging for the remainder, batched per subject.
    if (
        args.ai
        and settings.gemini_api_key.get_secret_value().strip()
        and batches
        and syllabus_topics
    ):
        api_key = settings.gemini_api_key.get_secret_value()
        state = _ai_state(db)
        pause = settings.gemini_request_pause_seconds
        cache_collection = db[TOPIC_TAG_CACHE_COLLECTION]
        questions = db[PAST_QUESTIONS_COLLECTION]
        topics_by_id = {
            (t.get("_id") or t.get("id")): t for t in syllabus_topics
        }

        for batch in batches:
            # cap <= 0 means AI tagging is disabled for the day.
            if cap <= 0 or int(state.get("calls") or 0) >= cap:
                summary["stoppedByCap"] = True
                break
            subject = batch["subject"]
            allowed = [
                {
                    "id": t.get("_id") or t.get("id"),
                    "title": t.get("title") or "",
                    "paper": t.get("paper") or "",
                }
                for t in topics_for_subject(syllabus_topics, subject)
            ]
            if not allowed:
                continue
            items = [
                {
                    "id": key,
                    "text": (group["sample"].get("text") or "")[:1500],
                    "options": group["sample"].get("options") or [],
                }
                for key, group in batch["groups"].items()
            ]
            results = None
            error_text = ""
            transient_attempts = 0
            nontransient_attempts = 0
            transient_failed = False
            permanent_failed = False
            # Invalid/unusable replies get one retry; transient network/DNS
            # failures get exponential backoff, do not consume the daily AI
            # quota, and leave the question pending instead of failed.
            while (
                transient_attempts < 4
                and nontransient_attempts < 2
                and transient_attempts + nontransient_attempts < 6
            ):
                if cap > 0 and int(state.get("calls") or 0) >= cap:
                    summary["stoppedByCap"] = True
                    break
                try:
                    results = tag_questions_batch(
                        api_key=api_key,
                        model=settings.gemini_model,
                        subject_title=subject,
                        topics=allowed,
                        items=items,
                    )
                    error_text = ""
                    _increment_ai_calls(db, state)
                    summary["aiCallsUsed"] += 1
                    break
                except GeminiError as exc:
                    error_text = str(exc)[:200]
                    results = None
                    if is_transient_error(exc):
                        transient_attempts += 1
                        transient_failed = True
                        permanent_failed = False
                        if transient_attempts < 4:
                            time.sleep(
                                transient_retry_delay(exc, transient_attempts - 1)
                            )
                            continue
                        break
                    nontransient_attempts += 1
                    permanent_failed = True
                    transient_failed = False
                    _increment_ai_calls(db, state)
                    summary["aiCallsUsed"] += 1
                    if nontransient_attempts < 2:
                        if pause > 0:
                            time.sleep(pause)
                        continue
                    break
            if results is None and summary["stoppedByCap"]:
                break
            if pause > 0:
                time.sleep(pause)

            if results is None and transient_failed and not permanent_failed:
                summary["aiTransientBatches"] += 1
                summary["aiTransientQuestions"] += sum(
                    len(group["docs"]) for group in batch["groups"].values()
                )
                continue

            if results is None:
                for group in batch["groups"].values():
                    for doc in group["docs"]:
                        questions.update_one(
                            {"_id": doc["_id"]},
                            {
                                "$set": {
                                    "tagStatus": TAG_STATUS_AI_FAILED,
                                    "tagError": error_text or "batch call failed",
                                    "taggedAt": utcnow(),
                                    "updatedAt": utcnow(),
                                },
                                "$inc": {"attempts": 1},
                            },
                        )
                        summary["aiFailed"] += 1
                continue

            allowed_ids = {t["id"] for t in allowed}
            for item in items:
                key = item["id"]
                topic_id = results.get(key)
                group_docs = batch["groups"][key]["docs"]
                # Defence in depth: a topic outside the subject's list is
                # untagged even if a client bug let it through.
                if topic_id and topic_id not in allowed_ids:
                    topic_id = None
                if topic_id:
                    topic = topics_by_id.get(topic_id) or {}
                    topic_title = topic.get("title") or ""
                    try:
                        cache_collection.update_one(
                            {"_id": key},
                            {
                                "$set": {
                                    "topicId": topic_id,
                                    "topicTitle": topic_title,
                                    "tagSource": TAG_SOURCE_AI,
                                    "model": settings.gemini_model,
                                    "createdAt": utcnow(),
                                }
                            },
                            upsert=True,
                        )
                    except Exception:
                        pass
                    for doc in group_docs:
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
                    # Model returned null or a topic outside the allowed
                    # list: the question stays untagged. A negative cache
                    # entry keeps later runs from spending another call.
                    summary["aiInvalid"] += len(group_docs)
                    try:
                        cache_collection.update_one(
                            {"_id": key},
                            {
                                "$set": {
                                    "topicId": None,
                                    "topicTitle": None,
                                    "tagSource": TAG_SOURCE_AI,
                                    "model": settings.gemini_model,
                                    "negative": True,
                                    "createdAt": utcnow(),
                                }
                            },
                            upsert=True,
                        )
                    except Exception:
                        pass
                    for doc in group_docs:
                        questions.update_one(
                            {"_id": doc["_id"]},
                            _tag_update(
                                TAG_STATUS_AI_CACHE,
                                TAG_SOURCE_AI_CACHE,
                                None,
                                None,
                            ),
                        )
            if summary["aiCallsUsed"] % 20 == 0:
                record_progress(
                    "tag-past-questions",
                    status="running",
                    progress=f"{summary['aiCallsUsed']} AI batch calls used",
                )
    elif batches:
        # Mark leftovers so the queue state is explicit.
        pending_ops = []
        for doc, _ in work["ai_needed"]:
            note = work["ambiguous_notes"].get(str(doc["_id"]))
            update: dict = {
                "$set": {
                    "tagStatus": TAG_STATUS_AI_PENDING,
                    "updatedAt": utcnow(),
                }
            }
            if note:
                update["$set"]["tagNote"] = "ambiguous-code-match"
                update["$set"]["ambiguousCodeTopic"] = note["codeTopicTitle"]
                update["$set"]["ambiguousRunnerUpTopic"] = note["ambiguousTopicTitle"]
            pending_ops.append(({"_id": doc["_id"]}, update))
        apply_bulk_ops(db, pending_ops, job="tag-past-questions-pending")

    summary["dbSize"] = _db_size(db)
    summary["aiCallsToday"] = int((_ai_state(db)).get("calls") or 0)
    close_client()
    job_finished(
        "tag-past-questions",
        progress=(
            f"code={summary['codeTagged']} cache={summary['cacheHits']} "
            f"ai={summary['aiTagged']} failed={summary['aiFailed']} "
            f"pending={len(work['ai_needed']) - summary['aiTagged'] - summary['aiFailed'] - summary['aiInvalid']}"
        ),
        aiCallsUsed=summary["aiCallsUsed"],
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai", action="store_true", help="Enable Gemini API calls.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--subject", default="")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    try:
        summary = run(args)
    except Exception as exc:
        if is_network_error(exc):
            print(friendly_network_error(exc), file=sys.stderr)
            return 1
        raise
    for warning in summary.get("warnings") or []:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
