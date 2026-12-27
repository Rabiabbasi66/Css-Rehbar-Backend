"""Evaluate RAG retrieval: hit@1 / hit@5 per subject.

Embeds each question from ``rag_eval_questions.QUESTIONS`` with the
``RETRIEVAL_QUERY`` task type, runs ``rag_search.search_rag`` filtered to
the question's subject (lessons excluded, OCR excluded), and counts a
hit when any returned chunk's ``sourceId`` equals the expected id.

Refuses to run until the Atlas vector index exists — check first:

    backend/.venv/Scripts/python.exe backend/scripts/rag_eval.py --check-index
    backend/.venv/Scripts/python.exe backend/scripts/rag_eval.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/rag_eval.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db import close_client, get_database  # noqa: E402
from app.services import gemini_client, rag_search  # noqa: E402
from scripts.build_rag_chunks import RAG_CHUNKS_COLLECTION  # noqa: E402
from scripts.rag_eval_questions import BY_SUBJECT, QUESTIONS  # noqa: E402


def index_exists(db, index_name: str = rag_search.RAG_INDEX_NAME) -> bool | None:
    """True/False when Atlas answers; None when the command is unsupported."""
    try:
        cursor = db[RAG_CHUNKS_COLLECTION].list_search_indexes(index_name)
        return cursor.alive if hasattr(cursor, "alive") else True
    except Exception:
        pass
    try:
        names = [ix.get("name") for ix in db[RAG_CHUNKS_COLLECTION].list_search_indexes()]
        return index_name in names
    except Exception:
        return None


def run_eval(db, settings, k: int = 5, pause: float = 0.3,
             subjects: list[str] | None = None, limit: int | None = None) -> dict:
    api_key = settings.gemini_api_key.get_secret_value()
    dims = settings.rag_vector_dims
    model = settings.gemini_embedding_model

    items = QUESTIONS
    if subjects:
        items = [q for q in items if q["subject"] in subjects]
    if limit:
        items = items[:limit]

    per_subject: dict[str, dict] = defaultdict(
        lambda: {"n": 0, "hit1": 0, "hit5": 0, "misses": []}
    )
    calls = 0
    for i, item in enumerate(items):
        try:
            vector = rag_search.embed_query(
                api_key=api_key, model=model, query=item["q"],
                output_dimensionality=dims,
            )
        except gemini_client.GeminiError as exc:
            return {"error": f"embed failed at question {i}: {exc}"}
        calls += 1
        results = rag_search.search_rag(
            db,
            query=item["q"],
            query_vector=vector,
            k=k,
            subject=item["subject"],
            app_mode=settings.app_mode,
        )
        expected = item["expected"]
        source_ids = [r.get("sourceId") for r in results]
        bucket = per_subject[item["subject"]]
        bucket["n"] += 1
        if source_ids and source_ids[0] == expected:
            bucket["hit1"] += 1
        if expected in source_ids:
            bucket["hit5"] += 1
        else:
            bucket["misses"].append({
                "q": item["q"][:90],
                "expected": expected,
                "got": source_ids[:5],
            })
        if pause > 0 and i + 1 < len(items):
            time.sleep(pause)

    summary = {}
    for subj, b in per_subject.items():
        n = b["n"] or 1
        summary[subj] = {
            "questions": b["n"],
            "hitAt1": round(b["hit1"] / n, 3),
            "hitAt5": round(b["hit5"] / n, 3),
            "misses": b["misses"],
        }
    return {"embedCalls": calls, "k": k, "appMode": settings.app_mode,
            "subjects": summary}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-index", action="store_true",
                        help="Only verify the Atlas vector index exists.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print question counts; no API calls.")
    parser.add_argument("--subject", action="append", default=None,
                        help="Limit to a subject (repeatable).")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--pause", type=float, default=0.3)
    args = parser.parse_args()

    settings = get_settings()
    db = get_database()

    exists = index_exists(db)
    if args.check_index:
        print(json.dumps({"index": rag_search.RAG_INDEX_NAME,
                          "exists": exists}, indent=2))
        close_client()
        return
    if exists is False:
        print(json.dumps({
            "error": "rag_chunks_vector index not found on rag_chunks. "
                     "Create it in Atlas first (see docs/RAG_INDEX.md), "
                     "then chunks must be embedded via embed_rag_chunks.py.",
        }, indent=2))
        close_client()
        return
    if exists is None:
        print("# warning: could not list search indexes; attempting anyway")

    if args.dry_run:
        counts = {s: len(qs) for s, qs in BY_SUBJECT.items()}
        print(json.dumps({
            "questions": len(QUESTIONS),
            "bySubject": counts,
            "indexExists": exists,
            "note": "dry-run: no embed calls made",
        }, indent=2, ensure_ascii=False))
        close_client()
        return

    result = run_eval(db, settings, k=args.k, pause=args.pause,
                      subjects=args.subject, limit=args.limit)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    close_client()


if __name__ == "__main__":
    main()
