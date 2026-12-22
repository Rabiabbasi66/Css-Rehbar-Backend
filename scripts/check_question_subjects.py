"""Read-only diagnostic: check ``subject`` values on ``past_questions``.

Prints:

- count of questions per ``subject`` value (blank shown as ``(blank)``)
- for ``--sample N`` questions: the question's subject/subjectGroup/year,
  whether any ``syllabus_topics`` doc uses that exact subject, and the
  closest syllabus subjects when there is no exact match

Use this when ``tag_past_questions.py --dry-run`` shows an empty subject
key or unexpectedly zero code-tagged questions.

Run from the project root (uses ``backend/.env`` credentials; writes nothing):
    backend/.venv/Scripts/python.exe backend/scripts/check_question_subjects.py
    backend/.venv/Scripts/python.exe backend/scripts/check_question_subjects.py --sample 5
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import Counter
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.past_questions import PAST_QUESTIONS_COLLECTION  # noqa: E402
from app.services.syllabus_topics import (  # noqa: E402
    SYLLABUS_TOPICS_COLLECTION,
    topics_for_subject,
)


def run(args) -> dict:
    from app.db import close_client, get_database

    db = get_database()
    questions = db[PAST_QUESTIONS_COLLECTION]

    counts = Counter()
    blank_other_fields = Counter()
    samples = []
    for doc in questions.find(
        {},
        {
            "subject": 1,
            "subjectGroup": 1,
            "year": 1,
            "paperTitle": 1,
            "text": 1,
            "tagStatus": 1,
            "_id": 1,
        },
    ):
        subject = (doc.get("subject") or "").strip()
        counts[subject or "(blank)"] += 1
        if not subject:
            blank_other_fields[
                f"group={doc.get('subjectGroup')!r} year={doc.get('year')!r} "
                f"title={str(doc.get('paperTitle'))[:40]!r} tag={doc.get('tagStatus')!r}"
            ] += 1
        if len(samples) < args.sample:
            samples.append(doc)

    syllabus_subjects = sorted(
        {
            (t.get("subject") or "")
            for t in db[SYLLABUS_TOPICS_COLLECTION].find(
                {"kind": "topic"}, {"subject": 1}
            )
        }
        - {""}
    )
    all_topics = list(
        db[SYLLABUS_TOPICS_COLLECTION].find({"kind": "topic"}, {"subject": 1})
    )

    sample_reports = []
    for doc in samples:
        subject = (doc.get("subject") or "").strip()
        matches = topics_for_subject(all_topics, subject) if subject else []
        closest = (
            difflib.get_close_matches(subject, syllabus_subjects, n=3, cutoff=0.3)
            if subject
            else syllabus_subjects[:5]
        )
        sample_reports.append(
            {
                "id": doc.get("_id"),
                "subject": subject or None,
                "subjectGroup": doc.get("subjectGroup"),
                "year": doc.get("year"),
                "paperTitle": doc.get("paperTitle"),
                "textPreview": (doc.get("text") or "")[:120],
                "syllabusTopicsForSubject": len(matches),
                "closestSyllabusSubjects": closest,
            }
        )

    summary = {
        "totalQuestions": sum(counts.values()),
        "questionsPerSubject": dict(counts.most_common()),
        "blankSubjectDetails": dict(blank_other_fields.most_common(10)),
        "syllabusSubjectCount": len(syllabus_subjects),
        "sampleQuestions": sample_reports,
    }
    close_client()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=5)
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
