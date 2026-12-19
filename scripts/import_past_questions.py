"""Import parsed past-paper questions into the ``past_questions`` collection.

Reads ``data/past_papers/parsed/<stem>.json`` (produced by
``parse_past_papers.py``) and the ``past_papers`` collection, then replaces
each paper's questions idempotently. Papers whose parser status is
``unsupported-parser`` are recorded on the paper document and skipped.

``--dry-run`` never touches MongoDB: it reports how many papers/questions
would be imported from the parsed cache alone. Without ``--dry-run`` the
script connects to MongoDB (uses ``backend/.env`` credentials).

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/import_past_questions.py --dry-run
    backend/.venv/Scripts/python.exe backend/scripts/import_past_questions.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.content_service import PAST_PAPERS_COLLECTION  # noqa: E402
from app.services.past_questions import (  # noqa: E402
    PAST_QUESTIONS_COLLECTION,
    question_document,
    replace_paper_questions,
)
from scripts.pipeline_lib import (  # noqa: E402
    PARSED_DIR,
    PARSER_VERSION,
    ensure_dirs,
    job_finished,
    pdf_stem,
    record_progress,
    utcnow_iso,
)


def load_parsed(parsed_dir: Path) -> dict[str, dict]:
    """Map file_name -> parsed entry for every parsed/*.json file."""
    entries: dict[str, dict] = {}
    if not parsed_dir.is_dir():
        return entries
    for path in sorted(parsed_dir.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        file_name = entry.get("fileName") or f"{path.stem}.pdf"
        entries[file_name] = entry
    return entries


def parsed_stats(entries: dict[str, dict]) -> dict:
    stats = {
        "papers": len(entries),
        "questions": 0,
        "byStatus": {},
        "unsupported": 0,
        "noQuestions": 0,
        "missingText": 0,
        "unmapped": 0,
    }
    for entry in entries.values():
        status = entry.get("parserStatus", "?")
        stats["byStatus"][status] = stats["byStatus"].get(status, 0) + 1
        stats["questions"] += int((entry.get("counts") or {}).get("total") or 0)
        if status == "unsupported-parser":
            stats["unsupported"] += 1
        elif status == "no-questions":
            stats["noQuestions"] += 1
        elif status == "missing-text":
            stats["missingText"] += 1
        elif status == "unmapped-subject":
            stats["unmapped"] += 1
    return stats


def run(args) -> dict:
    parsed_dir = Path(args.parsed_dir)
    ensure_dirs()
    entries = load_parsed(parsed_dir)
    stats = parsed_stats(entries)
    summary = {
        "dryRun": bool(args.dry_run),
        "parsedDir": str(parsed_dir),
        "stats": stats,
        "imported": 0,
        "skippedNoPaper": [],
        "skippedStatus": {},
        "updatedPapers": 0,
        "failed": [],
    }
    if args.dry_run:
        return summary

    from app.db import close_client, get_database  # noqa: E402

    db = get_database()
    papers = {
        doc.get("fileName"): doc
        for doc in db[PAST_PAPERS_COLLECTION].find({}, {"fileName": 1})
    }
    total = len(entries)
    for index, (file_name, entry) in enumerate(sorted(entries.items()), start=1):
        paper = papers.get(file_name)
        if paper is None:
            summary["skippedNoPaper"].append(file_name)
            continue
        status = entry.get("parserStatus", "?")
        paper_id = str(paper.get("_id"))
        questions = entry.get("questions") or []
        counts = entry.get("counts") or {}
        try:
            if status == "ok" and questions:
                docs = [
                    question_document(paper, q, seq=i, parser_version=PARSER_VERSION)
                    for i, q in enumerate(questions, start=1)
                ]
                replace_paper_questions(db, paper_id, docs)
                summary["imported"] += len(docs)
            else:
                replace_paper_questions(db, paper_id, [])
                summary["skippedStatus"][status] = (
                    summary["skippedStatus"].get(status, 0) + 1
                )
            db[PAST_PAPERS_COLLECTION].update_one(
                {"_id": paper.get("_id")},
                {
                    "$set": {
                        "questionCount": int(counts.get("total") or 0),
                        "parserStatus": status,
                        "parserVersion": PARSER_VERSION,
                        "pipelineParsedAt": utcnow_iso(),
                    }
                },
            )
            summary["updatedPapers"] += 1
        except Exception as exc:
            summary["failed"].append({"file": file_name, "error": str(exc)[:300]})
        if index % 25 == 0:
            record_progress(
                "import-past-questions",
                status="running",
                progress=f"{index}/{total} papers",
            )
    close_client()
    if summary["failed"]:
        summary["status"] = "partial"
    else:
        summary["status"] = "done"
    job_finished(
        "import-past-questions",
        progress=(
            f"{summary['imported']} questions from {summary['updatedPapers']} papers, "
            f"{len(summary['failed'])} failed"
        ),
        questions=summary["imported"],
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parsed-dir", default=str(PARSED_DIR))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    summary = run(args)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
