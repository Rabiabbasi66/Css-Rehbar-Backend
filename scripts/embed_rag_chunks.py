"""Embed ``rag_chunks`` documents with Gemini ``gemini-embedding-001``.

Resumable queue: only chunks whose ``embedHash`` differs from
``chunkHash`` (or that have no ``embedding`` yet) are sent. Results are
written back onto the same document, so re-running continues where it
stopped and unchanged chunks are never embedded twice.

- Batches of ``GEMINI_EMBEDDING_BATCH_SIZE`` texts per API call.
- ``GEMINI_EMBEDDING_PAUSE_SECONDS`` pause between calls.
- Daily cap from ``GEMINI_EMBEDDING_DAILY_CAP`` (settings) counts
  **texts**, not HTTP calls — Google's free tier allows ~1,000 embed
  requests/day and each text in a batch counts as one request. Tracked
  in ``pipeline_state`` under ``rag-embed``, reset on the Pacific-date
  boundary to match Google's quota reset.
- Task type ``RETRIEVAL_DOCUMENT``, dims ``RAG_VECTOR_DIMS`` (768),
  vectors L2-normalised by the client.
- Chunks with ``use_scope == "personal_only"`` are skipped while
  ``APP_MODE=production``; ``use_scope == "blocked"`` and chunks whose
  ``sourceId`` is in ``BLOCKED_SOURCE_IDS`` (religious texts awaiting
  scholar review) are never embedded in any mode.
- Embedding order is priority-based (stable within each tier):
  (a) ``past_question`` chunks, (b) ``source`` chunks for the compulsory
  subjects and MPT papers, (c) ``source`` chunks for other subjects,
  (d) everything else (syllabus/mpt/lesson kinds). ``--kind`` and
  ``--subject`` narrow the queue.
- Safety stop: if the estimated database size would pass 250 MB the job
  warns and exits before calling the API.

Dry-run by default — ``--apply`` performs the real embedding job:

    backend/.venv/Scripts/python.exe backend/scripts/embed_rag_chunks.py
    backend/.venv/Scripts/python.exe backend/scripts/embed_rag_chunks.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services import gemini_client  # noqa: E402
from app.services.network import (  # noqa: E402
    friendly_network_error,
    is_network_error,
    is_transient_error,
    transient_retry_delay,
)
from scripts.build_rag_chunks import RAG_CHUNKS_COLLECTION  # noqa: E402
from scripts.build_source_library import BLOCKED_SOURCE_IDS  # noqa: E402

STATE_ID = "rag-embed"
MAX_DB_MB = 250
BYTES_PER_DIM = 4  # float32
OVERHEAD_FACTOR = 1.15  # BSON/doc overhead estimate
MONGO_BATCH_SIZE = 100
_PENDING_PROJECTION = {
    "_id": 1,
    "kind": 1,
    "subject": 1,
    "text": 1,
    "chunkHash": 1,
    "embedHash": 1,
    "sourceId": 1,
    "use_scope": 1,
}

# Compulsory CSS subjects + the five MPT papers — their sources embed
# before optional-subject sources (owner priority order).
PRIORITY_SUBJECTS = frozenset({
    "Pakistan Affairs",
    "Islamic Studies / Ethics",
    "General Science & Ability",
    "English Essay",
    "English Literature",
    "English Precis & Composition",
    "Current Affairs",
    "MPT English",
    "MPT General Abilities",
    "MPT General Knowledge",
    "MPT Islamic Studies",
    "MPT Urdu",
})


def _priority(doc: dict) -> int:
    """Embedding priority tier — lower embeds first."""
    kind = doc.get("kind") or ""
    if kind == "past_question":
        return 0
    if kind == "source" and (doc.get("subject") or "") in PRIORITY_SUBJECTS:
        return 1
    if kind == "source":
        return 2
    return 3


# Google resets the free-tier daily quota at midnight Pacific time.
_QUOTA_TZ = ZoneInfo("America/Los_Angeles")


def _today() -> str:
    return datetime.now(_QUOTA_TZ).date().isoformat()


def _embed_state(db) -> dict:
    today = _today()
    doc = db["pipeline_state"].find_one({"_id": STATE_ID})
    if not doc or doc.get("day") != today:
        doc = {"_id": STATE_ID, "day": today, "calls": 0, "embedded": 0}
        db["pipeline_state"].replace_one({"_id": STATE_ID}, doc, upsert=True)
    return doc


def _bump(db, doc: dict, embedded: int = 0) -> None:
    doc["calls"] = int(doc.get("calls") or 0) + 1
    doc["embedded"] = int(doc.get("embedded") or 0) + embedded
    db["pipeline_state"].replace_one({"_id": STATE_ID}, doc)


def _pending_query(app_mode: str) -> dict:
    """Chunks needing (re-)embedding."""
    query: dict = {
        "$or": [
            {"embedding": {"$exists": False}},
            {"embedHash": {"$exists": False}},
        ]
    }
    # embedHash mismatch is checked in Python (cannot compare fields cheaply)
    if app_mode == "production":
        query["use_scope"] = {"$ne": "personal_only"}
    return query


def _db_size_mb(db) -> float:
    try:
        stats = db.command("dbStats")
        return (stats.get("dataSize", 0) + stats.get("storageSize", 0)) / 1e6
    except Exception:
        return -1.0


def _find_chunks(col, query: dict):
    return col.find(query, _PENDING_PROJECTION).batch_size(MONGO_BATCH_SIZE)


def collect_pending(db, app_mode: str) -> tuple[list[dict], dict]:
    """Return (pending chunks needing embedding, stats)."""
    col = db[RAG_CHUNKS_COLLECTION]
    total = col.count_documents({})
    embedded = col.count_documents({"embedding": {"$exists": True}})
    pending = []
    skipped_scope = 0
    skipped_blocked = 0
    hash_mismatch = 0
    for doc in _find_chunks(col, _pending_query(app_mode)):
        if doc.get("embedHash") and doc.get("embedHash") != doc.get("chunkHash"):
            hash_mismatch += 1
        if app_mode == "production" and doc.get("use_scope") == "personal_only":
            skipped_scope += 1
            continue
        if doc.get("use_scope") == "blocked" or (
            doc.get("sourceId") in BLOCKED_SOURCE_IDS
        ):
            skipped_blocked += 1
            continue
        pending.append(doc)
    # docs WITH embedding but stale embedHash also need re-embedding
    for doc in _find_chunks(
        col,
        {"embedding": {"$exists": True}, "embedHash": {"$exists": True}},
    ):
        if doc.get("embedHash") != doc.get("chunkHash"):
            if app_mode == "production" and doc.get("use_scope") == "personal_only":
                continue
            if doc.get("use_scope") == "blocked" or (
                doc.get("sourceId") in BLOCKED_SOURCE_IDS
            ):
                continue
            hash_mismatch += 1
            pending.append(doc)
    by_kind: dict[str, int] = {}
    for d in pending:
        by_kind[d.get("kind") or "?"] = by_kind.get(d.get("kind") or "?", 0) + 1
    return pending, {
        "total": total,
        "embedded": embedded,
        "pending": len(pending),
        "pendingByKind": by_kind,
        "skippedPersonalOnly": skipped_scope,
        "skippedBlocked": skipped_blocked,
        "staleHash": hash_mismatch,
    }


def run(args) -> dict:
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    col = db[RAG_CHUNKS_COLLECTION]
    app_mode = settings.app_mode
    dims = settings.rag_vector_dims
    batch_size = settings.gemini_embedding_batch_size
    cap = settings.gemini_embedding_daily_cap
    pause = settings.gemini_embedding_pause_seconds

    pending, stats = collect_pending(db, app_mode)
    kind_filter = getattr(args, "kind", None) or []
    subject_filter = getattr(args, "subject", None) or []
    if kind_filter:
        wanted = set(kind_filter)
        pending = [d for d in pending if (d.get("kind") or "") in wanted]
    if subject_filter:
        wanted_subj = set(subject_filter)
        pending = [
            d for d in pending if (d.get("subject") or "") in wanted_subj
        ]
    # Priority order (stable): past_question > priority-subject sources >
    # other sources > everything else.
    pending.sort(key=_priority)
    tiers: dict[int, int] = {}
    for d in pending:
        tiers[_priority(d)] = tiers.get(_priority(d), 0) + 1
    est_tokens = sum(max(1, len(d.get("text") or "") // 4) for d in pending)
    calls_needed = max(
        -(-len(pending) // batch_size) if pending else 0,
        -(-est_tokens // 20000) if pending else 0,
    )
    est_vector_mb = len(pending) * dims * BYTES_PER_DIM * OVERHEAD_FACTOR / 1e6
    current_mb = _db_size_mb(db)

    summary = {
        "dryRun": not args.apply,
        "appMode": app_mode,
        "model": settings.gemini_embedding_model,
        "dims": dims,
        "taskType": "RETRIEVAL_DOCUMENT",
        **stats,
        "filteredPending": len(pending),
        "kindFilter": kind_filter or None,
        "subjectFilter": subject_filter or None,
        "priorityTiers": {str(k): tiers[k] for k in sorted(tiers)},
        "batchSize": batch_size,
        "callsNeeded": calls_needed,
        "dailyCap": cap,
        "estNewVectorMB": round(est_vector_mb, 1),
        "currentDbMB": round(current_mb, 1) if current_mb >= 0 else "unknown",
        "projectedDbMB": (
            round(current_mb + est_vector_mb, 1) if current_mb >= 0 else "unknown"
        ),
    }

    # 250 MB guard
    if current_mb >= 0 and current_mb + est_vector_mb > MAX_DB_MB:
        summary["stoppedBySizeGuard"] = True
        summary["warning"] = (
            f"Estimated database size {current_mb + est_vector_mb:.0f} MB would "
            f"pass the {MAX_DB_MB} MB limit — job stopped before any API call."
        )
        close_client()
        return summary

    if not args.apply:
        close_client()
        return summary

    api_key = settings.gemini_api_key.get_secret_value()
    state = _embed_state(db)
    calls_today = int(state.get("calls") or 0)
    embedded_today = int(state.get("embedded") or 0)

    # Token-aware batching: the free tier allows ~30k tokens/minute, so a
    # batch must stay well under that. ~4 chars/token estimate.
    max_batch_tokens = 20000

    def _batches():
        buf, buf_tokens = [], 0
        for d in pending:
            est = max(1, len(d.get("text") or "") // 4)
            if buf and (buf_tokens + est > max_batch_tokens
                        or len(buf) >= batch_size):
                yield buf
                buf, buf_tokens = [], 0
            buf.append(d)
            buf_tokens += est
        if buf:
            yield buf

    done = 0
    stopped_by_cap = False
    errors = []
    batch_list = list(_batches())
    for bi, batch in enumerate(batch_list):
        # The free-tier daily quota counts texts, not HTTP calls.
        if cap > 0 and embedded_today >= cap:
            stopped_by_cap = True
            break
        texts = [d.get("text") or "" for d in batch]
        vectors = None
        batch_tokens = sum(max(1, len(t) // 4) for t in texts)
        for attempt in range(4):
            try:
                vectors = gemini_client.embed_texts_batch(
                    api_key=api_key,
                    model=settings.gemini_embedding_model,
                    texts=texts,
                    task_type="RETRIEVAL_DOCUMENT",
                    output_dimensionality=dims,
                )
                break
            except gemini_client.GeminiError as exc:
                msg = str(exc)
                if attempt < 3 and ("429" in msg or is_transient_error(exc)):
                    # Rate limits wait for the per-minute window; other
                    # transient network/DNS failures use exponential backoff.
                    delay = 70.0 if "429" in msg else transient_retry_delay(exc, attempt)
                    time.sleep(delay)
                    continue
                errors.append(msg[:300])
                break
        if vectors is None:
            break
        now = datetime.now(_QUOTA_TZ).isoformat()
        from pymongo import UpdateOne
        ops = [
            UpdateOne(
                {"_id": d["_id"]},
                {"$set": {
                    "embedding": vec,
                    "embedHash": d.get("chunkHash"),
                    "embedModel": settings.gemini_embedding_model,
                    "embeddedAt": now,
                }},
            )
            for d, vec in zip(batch, vectors)
        ]
        try:
            col.bulk_write(ops, ordered=False)
        except TypeError:
            # mongomock (tests) lacks bulk_write sort support
            for d, vec in zip(batch, vectors):
                col.update_one(
                    {"_id": d["_id"]},
                    {"$set": {
                        "embedding": vec,
                        "embedHash": d.get("chunkHash"),
                        "embedModel": settings.gemini_embedding_model,
                        "embeddedAt": now,
                    }},
                )
        _bump(db, state, embedded=len(batch))
        calls_today += 1
        embedded_today += len(batch)
        done += len(batch)
        # Pace by the ~30k tokens/minute free-tier limit so we stay under
        # TPM instead of hitting 429 and retrying. batch_tokens is an
        # estimate (chars/4); keep a safety margin.
        if bi + 1 < len(batch_list):
            tpm_wait = batch_tokens / 28000.0 * 60.0
            time.sleep(max(pause, tpm_wait))

    summary.update({
        "embeddedNow": done,
        "callsUsedToday": calls_today,
        "embeddedTotalToday": embedded_today,
        "stoppedByCap": stopped_by_cap,
        "errors": errors,
    })
    close_client()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Run the real embedding job (default: dry-run).")
    parser.add_argument("--kind", action="append", default=None,
                        help="Only embed chunks of this kind "
                             "(past_question|source|syllabus|mpt|lesson); repeatable.")
    parser.add_argument("--subject", action="append", default=None,
                        help="Only embed chunks of this subject; repeatable.")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args), indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        if is_network_error(exc):
            print(friendly_network_error(exc), file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
