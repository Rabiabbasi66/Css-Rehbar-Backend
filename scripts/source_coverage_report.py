"""Report syllabus-topic source coverage for the six compulsory subjects.

For each compulsory subject, prints how many syllabus topics have at least
one usable source excerpt (same ``pick_sources`` logic the lesson drafter
uses), split into ``production_ok`` and ``personal_only`` scopes.

``--before-wiki`` excludes ``wiki-*`` library records so the gap-fill
effect of :mod:`add_wiki_sources` can be compared.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/source_coverage_report.py
    backend/.venv/Scripts/python.exe backend/scripts/source_coverage_report.py --before-wiki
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

from app.config import get_settings  # noqa: E402
from app.data.subjects import COMPULSORY_SUBJECTS  # noqa: E402
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION  # noqa: E402
from scripts import draft_study_lessons as lessons  # noqa: E402


def run(args) -> dict:
    from app.db import close_client, get_database

    settings = get_settings()
    db = get_database()
    sources = lessons.load_library(app_mode=settings.app_mode)
    if args.before_wiki:
        sources = [s for s in sources if not str(s.get("id") or "").startswith("wiki-")]

    titles = [s["title"] for s in COMPULSORY_SUBJECTS]
    topics = list(
        db[SYLLABUS_TOPICS_COLLECTION].find(
            {"kind": "topic", "subject": {"$in": titles}}
        ).sort([("subject", 1), ("_id", 1)])
    )

    rows = []
    for title in titles:
        subject_topics = [t for t in topics if t.get("subject") == title]
        covered = 0
        uncovered_ids = []
        for topic in subject_topics:
            if lessons.pick_sources(topic, sources):
                covered += 1
            else:
                uncovered_ids.append(str(topic.get("_id") or topic.get("id")))
        total = len(subject_topics)
        rows.append(
            {
                "subject": title,
                "topics": total,
                "covered": covered,
                "pct": round(100.0 * covered / total, 1) if total else 0.0,
                "uncovered": total - covered,
            }
        )
    total_topics = sum(r["topics"] for r in rows)
    total_covered = sum(r["covered"] for r in rows)
    summary = {
        "appMode": settings.app_mode,
        "beforeWiki": bool(args.before_wiki),
        "usableSources": len(sources),
        "rows": rows,
        "totals": {
            "topics": total_topics,
            "covered": total_covered,
            "pct": round(100.0 * total_covered / total_topics, 1) if total_topics else 0.0,
        },
    }
    close_client()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before-wiki", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = run(args)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    print(f"APP_MODE={result['appMode']}  beforeWiki={result['beforeWiki']}  usableSources={result['usableSources']}")
    print(f"{'Subject':38} {'Topics':>6} {'Covered':>7} {'%':>6} {'Gap':>5}")
    for r in result["rows"]:
        print(f"{r['subject']:38} {r['topics']:>6} {r['covered']:>7} {r['pct']:>5.1f}% {r['uncovered']:>5}")
    t = result["totals"]
    print(f"{'TOTAL':38} {t['topics']:>6} {t['covered']:>7} {t['pct']:>5.1f}% {t['topics'] - t['covered']:>5}")


if __name__ == "__main__":
    main()
