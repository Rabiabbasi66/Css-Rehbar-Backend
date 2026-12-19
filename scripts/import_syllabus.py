"""Import extracted syllabus topics into the ``syllabus_topics`` collection.

Reads ``data/syllabus/parsed/syllabus_topics.json`` (produced by
``extract_syllabus.py``) and replaces all documents that came from the same
source URL — safe to re-run. ``--dry-run`` prints counts without touching
MongoDB.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/import_syllabus.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/import_syllabus.py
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

from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION, SYLLABUS_SOURCE_URL  # noqa: E402
from scripts.pipeline_lib import job_finished, record_progress  # noqa: E402

PARSED_JSON = REPO_ROOT / "data" / "syllabus" / "parsed" / "syllabus_topics.json"


def load_documents(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("documents") or []


def summarize(documents: list[dict]) -> dict:
    topics = [d for d in documents if d.get("kind") == "topic"]
    coverage = [d for d in documents if d.get("kind") == "coverage"]
    return {
        "documents": len(documents),
        "topics": len(topics),
        "coverage": len(coverage),
        "subjectsOk": sum(1 for c in coverage if c.get("status") == "ok"),
        "subjectsNotFound": sorted(
            c["subject"] for c in coverage if c.get("status") != "ok"
        ),
    }


def run(args) -> dict:
    path = Path(args.parsed_json)
    if not path.is_file():
        raise SystemExit(f"Parsed syllabus JSON not found: {path}. Run extract_syllabus.py first.")
    documents = load_documents(path)
    stats = summarize(documents)
    summary = {"dryRun": bool(args.dry_run), "parsedJson": str(path), **stats}
    if args.dry_run:
        return summary

    from app.db import close_client, get_database

    db = get_database()
    collection = db[SYLLABUS_TOPICS_COLLECTION]
    # Idempotent: this source owns every doc carrying its sourceUrl.
    deleted = collection.delete_many({"sourceUrl": SYLLABUS_SOURCE_URL}).deleted_count
    if documents:
        collection.insert_many(documents, ordered=False)
    record_progress(
        "import-syllabus",
        status="running",
        progress=f"{stats['topics']} topics, {stats['subjectsOk']}/{stats['coverage']} subjects",
    )
    close_client()
    summary["deleted"] = deleted
    summary["inserted"] = len(documents)
    summary["status"] = "done"
    job_finished(
        "import-syllabus",
        progress=(
            f"{stats['topics']} topics imported; "
            f"{len(stats['subjectsNotFound'])} subjects not found"
        ),
        topics=stats["topics"],
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parsed-json", default=str(PARSED_JSON))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
