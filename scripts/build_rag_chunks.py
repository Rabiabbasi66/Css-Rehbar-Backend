"""Build the ``rag_chunks`` collection for RAG retrieval.

Reads four corpora and writes one document per chunk::

    { _id, chunkHash, kind, subject, year, sourceId, sourceTitle, url,
      page, text, use_scope, dated, textKind, language, managedBy }

kinds: ``syllabus`` | ``mpt`` | ``past_question`` | ``source`` | ``lesson``

Cleaning before embedding: Project Gutenberg boilerplate is stripped,
chunks under ``MIN_CHUNK_CHARS`` meaningful characters are dropped,
navigation/index-like chunks (mostly short link lines) are dropped, and
exact-duplicate chunks are deduplicated by ``chunkHash`` across the whole
build. OCR'd Urdu pages are held back (``heldForReview``) until the
source record gets ``"ocrReviewed": true``.

Dry-run by default — pass ``--apply`` to write. Re-running is safe:
chunk ``_id`` is derived from content, so unchanged chunks keep their
``_id`` and any embedding already stored on the doc survives (only
metadata fields are ``$set``). Stale managed chunks are pruned.

    backend/.venv/Scripts/python.exe backend/scripts/build_rag_chunks.py
    backend/.venv/Scripts/python.exe backend/scripts/build_rag_chunks.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services import rag_chunks as rc  # noqa: E402
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402

RAG_CHUNKS_COLLECTION = "rag_chunks"
MANAGED_BY = "build_rag_chunks"
SYLLABUS_SOURCE_ID = "fpsc-ce-syllabus"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _add(
    out: list[dict],
    seen: set[str],
    stats: dict,
    *,
    kind: str,
    source_id: str,
    text: str,
    subject: str = "",
    year=None,
    source_title: str = "",
    url: str = "",
    page: str = "",
    use_scope: str = "production_ok",
    dated: bool = False,
    text_kind: str = "text",
    min_chars: int = rc.MIN_CHUNK_CHARS,
    strip_nav: bool = False,
    extra: dict | None = None,
) -> None:
    if strip_nav:
        text = rc.strip_nav_lines(text)
    chunks, st = rc.chunk_with_stats(text, min_chars=min_chars)
    bucket = stats.setdefault(kind, {"raw": 0, "kept": 0, "tooShort": 0,
                                     "navLike": 0, "duplicates": 0,
                                     "heldOcrUrdu": 0, "heldIds": []})
    bucket["raw"] += st["raw"]
    for chunk in chunks:
        chash = rc.chunk_hash(chunk)
        if chash in seen:
            bucket["duplicates"] += 1
            continue
        language = rc.language_of(chunk)
        # Hold OCR'd Urdu text until a human marks the source reviewed.
        if text_kind == "ocr" and language == "ur" and not (extra or {}).get("ocrReviewed"):
            bucket["heldOcrUrdu"] += 1
            held_ids = bucket.setdefault("heldIds", [])
            if source_id not in held_ids:
                held_ids.append(source_id)
            continue
        seen.add(chash)
        doc = {
            "_id": rc.chunk_id(kind, source_id, page, chash),
            "chunkHash": chash,
            "kind": kind,
            "subject": subject,
            "year": year,
            "sourceId": source_id,
            "sourceTitle": source_title[:300],
            "url": url[:1000],
            "page": str(page or ""),
            "text": chunk[:4000],
            "use_scope": use_scope,
            "dated": bool(dated),
            "textKind": text_kind,
            "language": language,
            "managedBy": MANAGED_BY,
            "builtAt": _now(),
        }
        if extra:
            doc.update(extra)
        out.append(doc)
        bucket["kept"] += 1
    bucket["tooShort"] += st["tooShort"]
    bucket["navLike"] += st["navLike"]


def _syllabus_docs(db) -> tuple[list[dict], dict]:
    out: list[dict] = []
    seen: set[str] = set()
    stats: dict = {}
    for topic in db[SYLLABUS_TOPICS_COLLECTION].find({"kind": "topic"}):
        is_mpt = topic.get("category") == "mpt"
        kind = "mpt" if is_mpt else "syllabus"
        source_id = topic.get("sourceLibId") or SYLLABUS_SOURCE_ID
        text = f"{topic.get('title') or ''}\n{topic.get('text') or ''}"
        _add(
            out, seen, stats,
            kind=kind,
            source_id=str(source_id),
            source_title=topic.get("source") or "FPSC syllabus",
            url=topic.get("sourceUrl") or "",
            subject=topic.get("subject") or "",
            page=topic.get("page") or "",
            text=text,
            use_scope="production_ok",
            min_chars=60,
            text_kind="ocr" if topic.get("sourceTextKind") == "ocr" else "text",
            extra={"topicId": str(topic.get("_id") or topic.get("id") or "")},
        )
    return out, stats


def _past_question_docs(db) -> tuple[list[dict], dict]:
    out: list[dict] = []
    seen: set[str] = set()
    stats: dict = {}
    cursor = db["past_questions"].find(
        {},
        {"text": 1, "options": 1, "subject": 1, "year": 1, "page": 1,
         "paperId": 1, "paperTitle": 1, "fileName": 1},
    )
    for q in cursor:
        options = q.get("options")
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except Exception:
                options = []
        opt_text = "\n".join(str(o) for o in (options or []))
        text = f"{q.get('text') or ''}\n{opt_text}".strip()
        year = q.get("year")
        try:
            year = int(str(year)[:4])
        except (TypeError, ValueError):
            year = None
        _add(
            out, seen, stats,
            kind="past_question",
            source_id=str(q.get("paperId") or q.get("fileName") or ""),
            source_title=q.get("paperTitle") or q.get("fileName") or "",
            subject=q.get("subject") or "",
            year=year,
            page=q.get("page") or "",
            text=text,
            use_scope="production_ok",
            min_chars=60,
            text_kind="text",
            extra={"questionId": str(q.get("_id") or "")},
        )
    return out, stats


def _source_docs(app_mode: str) -> tuple[list[dict], dict]:
    out: list[dict] = []
    seen: set[str] = set()
    stats: dict = {}
    for rec in lessons.load_library(app_mode="personal"):
        # personal_only sources are chunked too — retrieval and the
        # embedding job filter them by APP_MODE / purge handles removal.
        # incompleteText records are landing-page stubs; skip them until
        # a full-text fetch replaces savedAs.
        if rec.get("incompleteText"):
            continue
        saved = rec.get("savedAs") or ""
        path = lib.RAW_DIR / saved if saved else None
        if not path or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.strip():
            continue
        text_kind = "ocr" if rec.get("textSource") == "ocr" else "text"
        _add(
            out, seen, stats,
            kind="source",
            source_id=rec.get("id") or "",
            source_title=rec.get("title") or "",
            url=rec.get("url") or "",
            subject=rec.get("subject") or "",
            text=text,
            use_scope=rec.get("useScope") or "personal_only",
            dated=bool(rec.get("dated")),
            text_kind=text_kind,
            strip_nav=True,
            extra={
                "ocrReviewed": bool(rec.get("ocrReviewed")),
                "pubYear": rec.get("pubYear"),
            },
        )
    return out, stats


def _lesson_docs(db) -> tuple[list[dict], dict]:
    out: list[dict] = []
    seen: set[str] = set()
    stats: dict = {}
    try:
        notes = list(db[lessons.STUDY_NOTES_COLLECTION].find({}))
    except Exception:
        notes = []
    # dated lookup from the library for checkModernUsage propagation
    dated_by_source: dict[str, bool] = {}
    for rec in lessons.load_library(app_mode="personal"):
        dated_by_source[rec.get("id") or ""] = bool(rec.get("dated"))
    for note in notes:
        citations = note.get("citations") or []
        cite_ids = [str(c.get("sourceId")) for c in citations if isinstance(c, dict)]
        primary = cite_ids[0] if cite_ids else str(note.get("_id") or "")
        cite_meta = {c.get("sourceId"): c for c in citations if isinstance(c, dict)}
        body = "\n".join(
            p for p in [note.get("title"), note.get("body"),
                        "\n".join(note.get("keyPoints") or [])] if p
        )
        _add(
            out, seen, stats,
            kind="lesson",
            source_id=primary,
            source_title=(cite_meta.get(primary) or {}).get("title")
            or note.get("topicTitle") or "",
            url=(cite_meta.get(primary) or {}).get("url") or "",
            subject=note.get("subject") or "",
            text=body,
            use_scope=note.get("sourceScope") or "production_ok",
            min_chars=60,
            dated=any(dated_by_source.get(sid) for sid in cite_ids),
            text_kind="text",
            extra={
                "noteId": str(note.get("_id") or ""),
                "topicId": str(note.get("topicId") or ""),
                "sourceIds": cite_ids,
                "sourceScope": note.get("sourceScope") or "production_ok",
                "needsHumanReview": bool(note.get("needsHumanReview")),
                "needsScholarReview": bool(note.get("needsScholarReview")),
                "checkModernUsage": bool(note.get("checkModernUsage")),
                "status": note.get("status") or "",
            },
        )
    return out, stats


def collect_chunks(db, app_mode: str = "personal") -> tuple[list[dict], dict]:
    """Build all chunk docs (deduplicated) plus a drop report.

    Each corpus builder dedupes internally; a final global pass removes
    cross-corpus duplicates (identical text kept under the first kind in
    processing order: syllabus/mpt -> past_question -> source -> lesson).
    """
    docs: list[dict] = []
    stats: dict = {}

    def merge(result: tuple[list[dict], dict]) -> None:
        sub_docs, sub_stats = result
        for k, v in sub_stats.items():
            bucket = stats.setdefault(
                k, {"raw": 0, "kept": 0, "tooShort": 0, "navLike": 0,
                    "duplicates": 0, "heldOcrUrdu": 0, "heldIds": []})
            for key in bucket:
                if key == "heldIds":
                    for sid in v.get("heldIds") or []:
                        if sid not in bucket["heldIds"]:
                            bucket["heldIds"].append(sid)
                    continue
                bucket[key] += int(v.get(key) or 0)
        docs.extend(sub_docs)

    merge(_syllabus_docs(db))
    merge(_past_question_docs(db))
    merge(_source_docs(app_mode))
    merge(_lesson_docs(db))

    # Global dedupe pass (cross-corpus identical text).
    final: list[dict] = []
    shared_seen: set[str] = set()
    for doc in docs:
        h = doc["chunkHash"]
        if h in shared_seen:
            bucket = stats.setdefault(
                doc["kind"], {"raw": 0, "kept": 0, "tooShort": 0,
                              "navLike": 0, "duplicates": 0,
                              "heldOcrUrdu": 0, "heldIds": []})
            bucket["kept"] -= 1
            bucket["duplicates"] += 1
            continue
        shared_seen.add(h)
        final.append(doc)
    return final, stats


def run(args) -> dict:
    from app.config import get_settings
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    docs, stats = collect_chunks(db, app_mode=settings.app_mode)

    total_chunks = len(docs)
    by_kind: dict[str, int] = {}
    for d in docs:
        by_kind[d["kind"]] = by_kind.get(d["kind"], 0) + 1

    report = {
        "apply": bool(args.apply),
        "appMode": settings.app_mode,
        "chunks": total_chunks,
        "byKind": by_kind,
        "stats": stats,
        "heldOcrUrduSources": _held_ocr_sources(stats),
    }

    if args.apply:
        from pymongo import UpdateOne

        col = db[RAG_CHUNKS_COLLECTION]
        ids = [d["_id"] for d in docs]
        # upsert metadata only — preserves any existing `embedding`;
        # bulk_write keeps remote Atlas round-trips reasonable
        ops = []
        for doc in docs:
            set_fields = {k: v for k, v in doc.items() if k != "_id"}
            ops.append(UpdateOne({"_id": doc["_id"]}, {"$set": set_fields}, upsert=True))
        for i in range(0, len(ops), 500):
            col.bulk_write(ops[i:i + 500], ordered=False)
        # prune stale managed chunks (deleted/renamed sources, changed text)
        stale = col.delete_many(
            {"managedBy": MANAGED_BY, "_id": {"$nin": ids}}
        )
        report["pruned"] = stale.deleted_count
        report["written"] = len(docs)

    close_client()
    return report


def _held_ocr_sources(stats: dict) -> list[str]:
    """List source ids whose OCR-Urdu chunks were held back."""
    held: list[str] = []
    for kind, bucket in stats.items():
        for sid in bucket.get("heldIds") or []:
            held.append(f"{kind}:{sid}")
    return held


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Write chunks to rag_chunks (default: dry-run).")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
