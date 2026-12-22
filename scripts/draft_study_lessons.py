"""Draft study lessons per syllabus topic from the allowed source library.

For every ``syllabus_topics`` doc (official FPSC syllabus outline) the
script:

1. finds allowed sources for the subject in ``data/sources/library.jsonl``
   (decision ``allowed`` + fetched text in ``data/sources/raw/``);
2. extracts the most relevant excerpts for the topic;
3. calls Gemini to draft a lesson **in its own words with citations** —
   exact quotes only for laws — and stores it in the ``study_notes``
   collection with ``status: "ai_draft"``;
4. marks religious subjects ``needsScholarReview: true``;
5. stores ``status: "not_found"`` when no allowed source covers the topic
   (nothing is invented).

Idempotent: ``_id`` is deterministic (``note-<topicId>``), so re-running
upserts. ``--subject`` limits the run (repeatable); ``--dry-run`` prints
how many Gemini calls are needed; the daily call cap in settings applies.

This script NEVER writes to ``past_questions``.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/draft_study_lessons.py --subject "Pakistan Affairs" --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/draft_study_lessons.py --subject "Pakistan Affairs"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.services.gemini_client import GeminiError, draft_lesson  # noqa: E402
from app.services.network import (  # noqa: E402
    friendly_network_error,
    is_network_error,
    is_transient_error,
    transient_retry_delay,
)
from app.services.syllabus_topics import (  # noqa: E402
    SYLLABUS_TOPICS_COLLECTION,
    topic_keywords,
)
from scripts.pipeline_lib import record_progress, utcnow_iso  # noqa: E402

SOURCES_DIR = REPO_ROOT / "data" / "sources"
LIBRARY_PATH = SOURCES_DIR / "library.jsonl"
RAW_DIR = SOURCES_DIR / "raw"

STUDY_NOTES_COLLECTION = "study_notes"
LESSON_STATE_ID = "ai-lesson-drafting"
TAG_STATE_ID = "ai-tagging"
AI_BATCH_SIZE = 20

# Subjects whose content requires a human scholar before student use.
SCHOLAR_REVIEW_SUBJECTS = frozenset(
    {
        "Islamic Studies / Ethics",
        "Islamic History & Culture",
        "Muslim Law & Jurisprudence",
    }
)

EXCERPT_CHARS = 6000
MAX_SOURCES_PER_TOPIC = 4
# MPT papers reuse the matching CSS subject's sources (declared mapping,
# not a guess): MPT English ≈ the three English papers, etc.
SUBJECT_ALIASES = {
    "MPT English": [
        "English Essay",
        "English Literature",
        "English Precis & Composition",
    ],
    "MPT General Abilities": ["General Science & Ability"],
    "MPT General Knowledge": [
        "Current Affairs",
        "Pakistan Affairs",
        "General Science & Ability",
    ],
    "MPT Islamic Studies": ["Islamic Studies / Ethics"],
}
MAX_EXCERPT_CANDIDATES = 8
_STOP = frozenset(
    "the and for with from that this its are was were has have had not but all any can will would should into over under between through about against during each other such than then them they there these those what when where which while who whom why how also been being does did done only very just more most some same both few own off out per via etc or of in on at to by as is it be an a no so".split()
)
_WORD = re.compile(r"[a-z][a-z0-9]+", re.I)
_PAPER_MARKER = re.compile(
    r"(?im)^\s*PAPER:\s*(?P<name>.+?)\s*\(\s*\d+\s*MARKS?\s*\)"
)

# Time-sensitive topics (constitution, amendments, current affairs,
# budgets, elections...) need a freshness check: if every cited source is
# older than this many years the lesson gets an "outdated" label.
TIME_SENSITIVE_RE = re.compile(
    r"constitution|amendment|current affairs|recent|latest|budget|"
    r"economic survey|census|election|visit|talks|agreement|accord|"
    r"summit|crisis|deadlock|impeach|martial|takeover|coup",
    re.I,
)
OUTDATED_YEARS = 2
FRESHNESS_LABEL = "may be outdated - verify with a recent source"
LESSON_SECTIONS = (
    "introduction",
    "background",
    "keyPoints",
    "causesOrDevelopments",
    "impact",
    "examAngle",
)


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def paper_sections(text: str) -> list[tuple[str, str]]:
    """Split a multi-paper document (the FPSC syllabus PDF) into
    ``(paper_name, block_text)`` pairs on ``PAPER: <name> (N MARKS)``
    markers. Returns ``[]`` when the document has no such markers."""
    matches = list(_PAPER_MARKER.finditer(text or ""))
    if not matches:
        return []
    out = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out.append((_norm_name(m.group("name")), text[m.start():end]))
    return out


def scope_text_to_paper(text: str, paper: str) -> str:
    """Return only the blocks of ``text`` belonging to ``paper``.

    Multi-subject documents (the FPSC syllabus lists every CSS paper)
    must never feed a lesson excerpts from another subject's section —
    that is how Sociology text reached a Pakistan Affairs lesson.
    Documents without PAPER markers are returned unchanged.
    """
    sections = paper_sections(text)
    if not sections:
        return text
    wanted = _norm_name(paper)
    if not wanted:
        # A sectioned document with no paper hint cannot be scoped —
        # return nothing rather than risk another subject's text.
        return ""
    blocks = [block for name, block in sections if name == wanted]
    return "\n".join(blocks) if blocks else ""


def load_library(path: Path = LIBRARY_PATH, app_mode: str = "personal") -> list[dict]:
    """Allowed sources usable in the current APP_MODE.

    ``production_ok`` sources always qualify; ``personal_only`` sources
    (NC / SA licences, e.g. Wikipedia, most OpenStax books) qualify only
    while ``APP_MODE=personal``. ``blocked``/missing scopes never qualify.
    """
    records = []
    if not path.is_file():
        return records
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("decision") != "allowed" or not rec.get("fetched"):
            continue
        scope = rec.get("useScope") or "personal_only"  # unknown -> conservative
        if scope == "production_ok" or (scope == "personal_only" and app_mode == "personal"):
            records.append(rec)
    return records


def _keywords_for(topic: dict) -> list[str]:
    words = [w.lower() for w in _WORD.findall(topic.get("title") or "")]
    words += [
        w.lower()
        for w in _WORD.findall((topic.get("text") or "")[:400])
    ]
    out = []
    for w in words:
        if len(w) < 4 or w in _STOP or w in out:
            continue
        out.append(w)
        if len(out) >= 12:
            break
    return out


def source_excerpt(text: str, keywords: list[str], max_chars: int = EXCERPT_CHARS) -> str:
    """Return the most keyword-dense window of ``text`` (cheap relevance)."""
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    lowered = text.lower()
    # Score each ~2000-char window by keyword hits; keep the best window and
    # merge neighbours if they also score.
    window = 2000
    best_start, best_score = 0, -1
    for start in range(0, len(text) - window + 1, window // 2):
        chunk = lowered[start : start + window]
        score = sum(chunk.count(kw) for kw in keywords)
        if score > best_score:
            best_score, best_start = score, start
    lo = max(0, best_start - window // 2)
    hi = min(len(text), best_start + window * 2)
    return text[lo:hi].strip()[:max_chars]


def pick_sources(
    topic: dict, sources: list[dict], raw_dir: Path = RAW_DIR
) -> list[dict]:
    """Return up to MAX_SOURCES_PER_TOPIC source dicts with excerpts."""
    subject = topic.get("subject") or ""
    keywords = _keywords_for(topic)
    # ``incompleteText`` marks sources whose saved text is only a landing
    # page, navigation stub or first chapter — excerpting them produces
    # junk windows, so they never feed lesson drafts.
    allowed_subjects = {subject, *(SUBJECT_ALIASES.get(subject) or [])}
    candidates = [
        s
        for s in sources
        if not s.get("incompleteText")
        and not s.get("noLessonExcerpts")
        and (
            s.get("subject") in allowed_subjects
            or subject in (s.get("extraSubjects") or [])
        )
    ]
    scored = []
    for src in candidates:
        saved = src.get("savedAs") or ""
        path = raw_dir / saved if saved else None
        if path is None or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Multi-paper documents (FPSC syllabus) are scoped to the
        # topic's own paper so no other subject's section can leak in.
        text = scope_text_to_paper(text, topic.get("paper") or "")
        excerpt = source_excerpt(text, keywords)
        if not excerpt:
            continue
        score = sum(excerpt.lower().count(kw) for kw in keywords)
        scored.append((score, src, excerpt))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "id": src["id"],
            "title": src.get("title") or "",
            "publisher": src.get("publisher") or "",
            "url": src.get("url") or "",
            "useScope": src.get("useScope") or "production_ok",
            "dated": bool(src.get("dated")),
            "text": excerpt,
        }
        for _score, src, excerpt in scored[:MAX_SOURCES_PER_TOPIC]
    ]


def _lesson_state(db) -> dict:
    today = datetime.now(timezone.utc).date().isoformat()
    collection = db["pipeline_state"]
    doc = collection.find_one({"_id": LESSON_STATE_ID})
    if not doc or doc.get("day") != today:
        doc = {"_id": LESSON_STATE_ID, "day": today, "calls": 0}
        collection.replace_one({"_id": LESSON_STATE_ID}, doc, upsert=True)
    return doc


def _bump_calls(db, doc: dict) -> None:
    doc["calls"] = int(doc.get("calls") or 0) + 1
    db["pipeline_state"].replace_one({"_id": LESSON_STATE_ID}, doc)


def _tagging_reserve(db, cap: int) -> int:
    """API calls today's lesson drafting must leave for question tagging.

    Tagging has priority: we estimate the batches still needed for the AI
    tagging queue (``ai-pending`` plus retryable ``ai-failed`` docs) and
    reserve that many calls — capped at what tagging could still use today
    after its own calls. While the tagging backlog exceeds the daily cap,
    lesson drafting gets zero calls.
    """
    if cap <= 0:
        return 0
    tag_doc = db["pipeline_state"].find_one({"_id": TAG_STATE_ID})
    today = datetime.now(timezone.utc).date().isoformat()
    tag_calls = int(tag_doc.get("calls") or 0) if tag_doc and tag_doc.get("day") == today else 0
    try:
        pending = db["past_questions"].count_documents(
            {
                "$or": [
                    {"tagStatus": "ai-pending"},
                    {"tagStatus": "ai-failed", "attempts": {"$lt": 3}},
                ]
            }
        )
    except Exception:
        pending = 0
    batches_needed = -(-pending // AI_BATCH_SIZE)  # ceil
    return min(batches_needed, max(0, cap - tag_calls))


def _source_year(rec: dict) -> int | None:
    """Best available publication/access year for a library record."""
    for key in ("pubYear", "year"):
        val = rec.get(key)
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val[:4].isdigit():
            return int(val[:4])
    ts = str(rec.get("archiveTimestamp") or "")
    if ts[:4].isdigit():
        return int(ts[:4])
    access = str(rec.get("accessDate") or "")
    if access[:4].isdigit():
        return int(access[:4])
    return None


def _is_time_sensitive(topic: dict) -> bool:
    haystack = f"{topic.get('title') or ''} {topic.get('text') or ''}"
    return bool(TIME_SENSITIVE_RE.search(haystack))


def _clean_sections(payload: dict | None) -> dict:
    """Keep only the fixed lesson sections; missing ones get the honest
    'not covered' marker instead of model-memory filler."""
    raw = (payload or {}).get("sections")
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key in LESSON_SECTIONS:
        value = str(raw.get(key) or "").strip()[:6000]
        out[key] = value if value else "not covered in our sources"
    return out


def _sections_to_body(sections: dict) -> str:
    labels = {
        "introduction": "Introduction",
        "background": "Background",
        "keyPoints": "Key points",
        "causesOrDevelopments": "Causes or developments",
        "impact": "Impact",
        "examAngle": "Exam angle",
    }
    return "\n\n".join(
        f"## {labels[key]}\n{sections[key]}" for key in LESSON_SECTIONS
    )


def _note_doc(
    topic: dict,
    payload: dict | None,
    *,
    insufficient: bool,
    model: str,
    source_scope: str = "production_ok",
    check_modern_usage: bool = False,
    source_years: dict | None = None,
) -> dict:
    topic_id = topic.get("_id") or topic.get("id")
    now = datetime.now(timezone.utc)
    source_years = source_years or {}
    citations = []
    seen = set()
    for cite in (payload or {}).get("citations") or []:
        if not isinstance(cite, dict):
            continue
        sid = str(cite.get("source_id") or "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        entry = {
            "sourceId": sid,
            "title": str(cite.get("title") or "")[:300],
            "url": str(cite.get("url") or "")[:1000],
        }
        year = source_years.get(sid)
        if year:
            entry["year"] = year
        citations.append(entry)
    sections = _clean_sections(payload)
    body = _sections_to_body(sections) if any(
        v != "not covered in our sources" for v in sections.values()
    ) else str((payload or {}).get("body") or "").strip()
    key_points = [
        str(p).strip()[:400]
        for p in ((payload or {}).get("keyPoints") or [])
        if str(p).strip()
    ][:8]
    subject = topic.get("subject") or ""
    is_draft = not insufficient and bool(body)
    cited_years = [c["year"] for c in citations if c.get("year")]
    may_be_outdated = bool(
        is_draft
        and _is_time_sensitive(topic)
        and (
            not cited_years
            or max(cited_years) < now.year - OUTDATED_YEARS
        )
    )
    return {
        "_id": f"note-{topic_id}",
        "topicId": topic_id,
        "subject": subject,
        "paper": topic.get("paper") or "",
        "topicNumber": topic.get("topicNumber") or "",
        "topicTitle": topic.get("title") or "",
        "status": "not_found" if insufficient or not body else "ai_draft",
        "needsScholarReview": subject in SCHOLAR_REVIEW_SUBJECTS,
        "needsHumanReview": is_draft,
        "sourceScope": "personal_only" if is_draft and source_scope == "personal_only" else "production_ok",
        "checkModernUsage": bool(is_draft and check_modern_usage),
        "mayBeOutdated": may_be_outdated,
        "freshnessNote": FRESHNESS_LABEL if may_be_outdated else "",
        "sections": sections if is_draft else {},
        "title": str((payload or {}).get("title") or topic.get("title") or "")[:300],
        "body": body[:12000],
        "keyPoints": key_points,
        "citations": citations,
        "model": model,
        "createdAt": now,
        "updatedAt": now,
    }


def run(args) -> dict:
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    query: dict = {"kind": "topic"}
    if args.subject:
        query["subject"] = {"$in": args.subject}
    if getattr(args, "topic_id", None):
        query["_id"] = {"$in": args.topic_id}
    topics = list(db[SYLLABUS_TOPICS_COLLECTION].find(query).sort("_id", 1))
    notes = db[STUDY_NOTES_COLLECTION]
    existing_ids = set()
    if not args.refresh:
        existing_ids = {
            d["_id"]
            for d in notes.find({}, {"_id": 1})
        }

    sources = load_library(app_mode=settings.app_mode)
    source_years = {
        (s.get("id") or ""): _source_year(s) for s in sources
    }
    state = _lesson_state(db)
    cap = settings.gemini_daily_call_cap
    reserve = _tagging_reserve(db, cap)
    pause = settings.gemini_request_pause_seconds
    api_key = settings.gemini_api_key.get_secret_value().strip()

    summary = {
        "dryRun": bool(args.dry_run),
        "topics": len(topics),
        "allowedSources": len(sources),
        "alreadyDrafted": 0,
        "noSource": 0,
        "callsNeeded": 0,
        "callsUsed": 0,
        "taggingReserve": reserve,
        "drafted": 0,
        "notFound": 0,
        "failed": 0,
        "transientFailures": 0,
        "stoppedByCap": False,
        "stoppedByTaggingPriority": False,
        "geminiConfigured": bool(api_key),
    }

    for topic in topics:
        topic_id = topic.get("_id") or topic.get("id")
        note_id = f"note-{topic_id}"
        # --topic-id is an explicit redraft request: never skip those.
        if note_id in existing_ids and not (args.refresh or args.topic_id):
            summary["alreadyDrafted"] += 1
            continue
        picked = pick_sources(topic, sources)
        if not picked:
            summary["noSource"] += 1
            if not args.dry_run:
                notes.replace_one(
                    {"_id": note_id},
                    _note_doc(
                topic, None, insufficient=True, model="",
                source_years=source_years,
            ),
                    upsert=True,
                )
                summary["notFound"] += 1
            continue
        summary["callsNeeded"] += 1
        if args.dry_run:
            continue
        tag_calls_today = 0
        tag_doc = db["pipeline_state"].find_one({"_id": TAG_STATE_ID})
        if tag_doc and tag_doc.get("day") == datetime.now(timezone.utc).date().isoformat():
            tag_calls_today = int(tag_doc.get("calls") or 0)
        shared_used = tag_calls_today + int(state.get("calls") or 0)
        if not api_key or (cap > 0 and shared_used + reserve >= cap):
            summary["stoppedByCap"] = True
            summary["stoppedByTaggingPriority"] = reserve > 0 and shared_used < cap
            break
        payload = None
        error_text = ""
        transient_attempts = 0
        nontransient_attempts = 0
        transient_failed = False
        permanent_failed = False
        # Transient network/DNS failures retry with backoff and do not use
        # the daily Gemini quota or count as a permanent lesson failure.
        while transient_attempts < 4 and nontransient_attempts < 1:
            try:
                payload = draft_lesson(
                    api_key=api_key,
                    model=settings.gemini_model,
                    subject_title=topic.get("subject") or "",
                    topic_title=topic.get("title") or "",
                    topic_text=topic.get("text") or "",
                    sources=picked,
                )
                _bump_calls(db, state)
                summary["callsUsed"] += 1
                break
            except GeminiError as exc:
                error_text = str(exc)[:200]
                if is_transient_error(exc):
                    transient_attempts += 1
                    transient_failed = True
                    permanent_failed = False
                    if transient_attempts < 4:
                        time.sleep(transient_retry_delay(exc, transient_attempts - 1))
                        continue
                    break
                nontransient_attempts += 1
                permanent_failed = True
                transient_failed = False
                _bump_calls(db, state)
                summary["callsUsed"] += 1
                break
        if payload is None and transient_failed and not permanent_failed:
            summary["transientFailures"] += 1
            record_progress(
                "draft-study-lessons",
                status="running",
                progress=(
                    f"temporary network failure for {topic_id}; "
                    "will retry on the next run"
                ),
            )
            if pause > 0:
                time.sleep(pause)
            continue
        if payload is None:
            summary["failed"] += 1
            record_progress(
                "draft-study-lessons",
                status="running",
                progress=f"lesson draft failed for {topic_id}: {error_text[:120]}",
            )
            if pause > 0:
                time.sleep(pause)
            continue
        insufficient = bool(payload.get("insufficient")) or not str(
            payload.get("body") or ""
        ).strip()
        source_scope = (
            "personal_only"
            if any(s.get("useScope") == "personal_only" for s in picked)
            else "production_ok"
        )
        check_modern_usage = any(s.get("dated") for s in picked)
        notes.replace_one(
            {"_id": note_id},
            _note_doc(
                topic, payload, insufficient=insufficient,
                model=settings.gemini_model, source_scope=source_scope,
                check_modern_usage=check_modern_usage,
                source_years=source_years,
            ),
            upsert=True,
        )
        if insufficient:
            summary["notFound"] += 1
        else:
            summary["drafted"] += 1
        if pause > 0:
            time.sleep(pause)
        if summary["callsUsed"] % 10 == 0:
            record_progress(
                "draft-study-lessons",
                status="running",
                progress=(
                    f"{summary['drafted']} drafted, {summary['notFound']} not-found, "
                    f"{summary['callsUsed']} calls"
                ),
            )

    summary["callsToday"] = int((_lesson_state(db)).get("calls") or 0)
    close_client()
    record_progress(
        "draft-study-lessons",
        status="done",
        finishedAt=utcnow_iso(),
        progress=(
            f"drafted={summary['drafted']} notFound={summary['notFound']} "
            f"noSource={summary['noSource']} failed={summary['failed']} "
            f"transient={summary['transientFailures']}"
        ),
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", action="append", default=None)
    parser.add_argument("--topic-id", action="append", default=None,
                        help="draft only these syllabus_topics _id values "
                             "(repeatable); existing notes are replaced")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--refresh", action="store_true")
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
