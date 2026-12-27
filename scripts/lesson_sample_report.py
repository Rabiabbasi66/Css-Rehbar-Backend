"""Write ``data/sources/reports/lesson_sample.md`` — N random ``ai_draft``
study notes for one subject, each shown next to the exact source passages
it cites, for manual checking.

For every sampled lesson the report includes: the lesson title/body
excerpt, its citations, and for each citation the keyword-densest passage
from that source's saved raw text (the same excerpting the drafter saw).

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/lesson_sample_report.py --subject "Pakistan Affairs" --count 10
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts import build_source_library as lib  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402

REPORT_PATH = REPO_ROOT / "data" / "sources" / "reports" / "lesson_sample.md"
SEED = 42
PASSAGE_CHARS = 1200


def _library_by_id() -> dict[str, dict]:
    records = lib.load_existing()
    return records


def _source_passage(rec: dict, topic: dict, raw_dir: Path) -> str:
    saved = rec.get("savedAs") or ""
    path = raw_dir / saved if saved else None
    if path is None or not path.is_file():
        return "_(source text not available)_"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "_(source text not readable)_"
    kws = lessons._keywords_for(topic)
    return lessons.source_excerpt(text, kws, max_chars=PASSAGE_CHARS) or text[:PASSAGE_CHARS]


def run(args) -> dict:
    from app.db import close_client, get_database

    db = get_database()
    query = {"status": "ai_draft", "subject": args.subject}
    notes = list(db[lessons.STUDY_NOTES_COLLECTION].find(query))
    rng = random.Random(SEED)
    sample = rng.sample(notes, min(args.count, len(notes))) if notes else []

    records = _library_by_id()
    topic_ids = [n.get("topicId") for n in sample]
    topics = {
        str(t.get("_id")): t
        for t in db["syllabus_topics"].find({"_id": {"$in": topic_ids}})
    }

    lines = [
        f"# Lesson sample — {args.subject}",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}  ",
        f"Lessons sampled: {len(sample)} of {len(notes)} ai_draft notes (seed {SEED}).",
        "",
        "Each lesson is an AI draft (`ai_draft`, needs human review). Source",
        "passages below are the keyword-densest excerpts the drafter saw.",
        "",
    ]
    for i, note in enumerate(sample, 1):
        topic = topics.get(str(note.get("topicId"))) or {}
        lines += [
            f"## {i}. {note.get('topicTitle') or note.get('title')}",
            "",
            f"- note id: `{note.get('_id')}`",
            f"- status: `{note.get('status')}`  needsScholarReview: `{note.get('needsScholarReview')}`  needsHumanReview: `{note.get('needsHumanReview')}`  sourceScope: `{note.get('sourceScope')}`",
            f"- model: `{note.get('model')}`",
            "",
            "### Lesson body",
            "",
            (note.get("body") or "")[:4000],
            "",
            "### Key points",
            "",
        ]
        for kp in note.get("keyPoints") or []:
            lines.append(f"- {kp}")
        lines += ["", "### Cited sources and passages", ""]
        citations = note.get("citations") or []
        if not citations:
            lines.append("_(no citations)_")
        for cite in citations:
            sid = cite.get("sourceId") or cite.get("source_id") or ""
            rec = records.get(sid) or {}
            lines += [
                f"#### Source `{sid}` — {cite.get('title') or rec.get('title') or ''}",
                "",
                f"- URL: {cite.get('url') or rec.get('url') or ''}",
                f"- licence: {rec.get('licence') or rec.get('licenceText') or ''} | useScope: {rec.get('useScope') or ''}",
                "",
                "```",
                _source_passage(rec, topic, lib.RAW_DIR),
                "```",
                "",
            ]
        lines.append("---")
        lines.append("")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    close_client()
    return {
        "report": str(REPORT_PATH),
        "subject": args.subject,
        "aiDraftNotes": len(notes),
        "sampled": len(sample),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--out", default=str(REPORT_PATH))
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
