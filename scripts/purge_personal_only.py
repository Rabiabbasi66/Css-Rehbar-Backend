"""List or remove everything licensed ``personal_only`` before a public
launch (see ``docs/PRODUCTION_SWITCH.md``).

``personal_only`` material = NC / SA licences (most OpenStax books,
Wikipedia/Wikibooks gap-fill sources, ...). It may be used for lessons
while ``APP_MODE=personal`` but must not ship in production.

What this command touches:

- ``data/sources/library.jsonl`` — records with ``useScope ==
  "personal_only"`` are listed and, with ``--apply``, removed (the raw
  files under ``data/sources/raw/`` are left on disk; delete manually if
  desired — they are gitignored anyway).
- ``study_notes`` collection — notes with ``sourceScope ==
  "personal_only"`` are listed and, with ``--apply``, deleted. Notes are
  AI drafts and can be regenerated after production-safe sources exist.
- ``rag_chunks`` collection — chunks built from ``personal_only``
  sources (``use_scope == "personal_only"``) and lesson chunks whose
  ``sourceScope`` is ``personal_only`` are listed and deleted with
  ``--apply``. Chunks are rebuilt by ``build_rag_chunks.py``; their
  embeddings live on the same document and are removed with it.
- embedding collections — any collection whose name contains ``embed``
  is scanned for docs flagged ``personalOnly``/``sourceScope ==
  "personal_only"`` or referencing a removed note id, and those docs are
  deleted with ``--apply``.

Dry-run by default: ``--list`` prints what would be removed; ``--apply``
performs the removal. Run from the project root:

    backend/.venv/Scripts/python.exe backend/scripts/purge_personal_only.py --list
    backend/.venv/Scripts/python.exe backend/scripts/purge_personal_only.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402


def _personal_sources() -> list[dict]:
    records = lib.load_existing()
    return [
        r for r in records.values()
        if r.get("useScope") == "personal_only" and r.get("decision") == "allowed"
    ]


def _embedding_collections(db) -> list[str]:
    try:
        names = db.list_collection_names()
    except Exception:
        return []
    return [n for n in names if "embed" in n.lower()]


def _embedding_docs(db, note_ids: set[str]) -> dict[str, list]:
    """Embedding docs tied to personal_only notes (or self-flagged)."""
    found: dict[str, list] = {}
    for name in _embedding_collections(db):
        docs = []
        try:
            cursor = db[name].find(
                {
                    "$or": [
                        {"personalOnly": True},
                        {"sourceScope": "personal_only"},
                        {"noteId": {"$in": list(note_ids)}},
                        {"topicId": {"$in": list(note_ids)}},
                    ]
                },
                {"_id": 1, "noteId": 1, "topicId": 1, "sourceId": 1},
            )
            docs = list(cursor)
        except Exception:
            continue
        if docs:
            found[name] = docs
    return found


def run(args) -> dict:
    from app.db import close_client, get_database

    db = get_database()
    personal = _personal_sources()
    notes = db[lessons.STUDY_NOTES_COLLECTION]
    personal_notes = list(
        notes.find({"sourceScope": "personal_only"}, {"_id": 1, "topicId": 1, "subject": 1})
    )
    note_ids = {str(n.get("_id")) for n in personal_notes}
    # notes embed docs via note-<topicId> style ids too
    note_ids |= {f"note-{n.get('topicId')}" for n in personal_notes if n.get("topicId")}
    embed_docs = _embedding_docs(db, note_ids)

    # rag_chunks: personal_only source chunks + personal_only lesson chunks
    rag_query = {
        "$or": [
            {"use_scope": "personal_only"},
            {"kind": "lesson", "sourceScope": "personal_only"},
        ]
    }
    rag_docs = []
    try:
        rag_docs = list(db["rag_chunks"].find(rag_query, {"_id": 1, "kind": 1, "sourceId": 1}))
    except Exception:
        pass

    summary = {
        "apply": bool(args.apply),
        "personalSources": [
            {"id": r.get("id"), "subject": r.get("subject"), "title": r.get("title")}
            for r in personal
        ],
        "personalSourceCount": len(personal),
        "personalNotes": [
            {"id": n.get("_id"), "subject": n.get("subject"), "topicId": n.get("topicId")}
            for n in personal_notes
        ],
        "personalNoteCount": len(personal_notes),
        "embeddingDocs": {
            coll: len(docs) for coll, docs in embed_docs.items()
        },
        "ragChunks": [
            {"id": str(d.get("_id")), "kind": d.get("kind"), "sourceId": d.get("sourceId")}
            for d in rag_docs[:50]
        ],
        "ragChunkCount": len(rag_docs),
        "removed": {"sources": 0, "notes": 0, "embeddings": 0, "ragChunks": 0},
    }

    if args.apply:
        if personal:
            records = lib.load_existing()
            for rec in personal:
                records.pop(rec.get("id"), None)
            lib.save_library(records)
            summary["removed"]["sources"] = len(personal)
        if personal_notes:
            result = notes.delete_many({"sourceScope": "personal_only"})
            summary["removed"]["notes"] = result.deleted_count
        for coll, docs in embed_docs.items():
            ids = [d["_id"] for d in docs]
            result = db[coll].delete_many({"_id": {"$in": ids}})
            summary["removed"]["embeddings"] += result.deleted_count
        if rag_docs:
            result = db["rag_chunks"].delete_many(rag_query)
            summary["removed"]["ragChunks"] = result.deleted_count

    close_client()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="List personal_only items (default).")
    parser.add_argument("--apply", action="store_true", help="Actually remove them.")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
