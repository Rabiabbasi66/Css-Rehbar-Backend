"""Import the MPT (MCQ Preliminary Test) syllabus outline as draft
``syllabus_topics`` documents.

The FPSC MPT syllabus is a scanned PDF (``fpsc-mpt-syllabus`` in the
source library). OCR shows it states the five test sections use the
existing CSS CE syllabus of compulsory subjects (Annexure-B), while
Civics & Ethics and Urdu have their own outlines printed on the page.

Each document carries ``status: "draft"`` and ``category: "mpt"`` so it
is visible for review but does not masquerade as an official CE syllabus
topic. Re-running replaces documents by deterministic ``_id``.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import get_database  # noqa: E402

COLLECTION = "syllabus_topics"

SOURCE_URL = (
    "https://www.fpsc.gov.pk/uploads/syllabus/1767073666057_MPT-Syllabus.pdf"
)
SOURCE = "FPSC MPT Syllabus (S.R.O. 1516(I)/2021) — scanned PDF, OCR'd"
SOURCE_LIB_ID = "fpsc-mpt-syllabus"

# (subject, subjectId, title, marks, outline text)
SECTIONS = [
    (
        "MPT General Abilities",
        "mpt-general-abilities",
        "General Abilities (60 marks)",
        60,
        "As per the FPSC MPT syllabus, subjects of the Preliminary Test follow "
        "the existing CSS CE Syllabus of compulsory subjects (Annexure-B of "
        "the MPT Rules/Syllabus PDF). Covers arithmetic, algebra, geometry, "
        "logic and mental ability per the CE-2016-and-onwards general "
        "abilities outline. OCR of the scanned syllabus page was verified "
        "manually; confirm the exact sub-topics against the CE syllabus "
        "document before use.",
    ),
    (
        "MPT English",
        "mpt-english",
        "English (50 marks)",
        50,
        "As per the FPSC MPT syllabus, English follows the existing CSS CE "
        "syllabus of compulsory subjects (Annexure-B). Covers vocabulary, "
        "grammar and comprehension per the CE-2016-and-onwards English "
        "compulsory syllabus. Confirm exact sub-topics against the CE "
        "syllabus document before use.",
    ),
    (
        "MPT General Knowledge",
        "mpt-general-knowledge",
        "General Knowledge (50 marks)",
        50,
        "As per the FPSC MPT syllabus, General Knowledge follows the existing "
        "CSS CE syllabus of compulsory subjects (Annexure-B) — everyday "
        "science, current affairs and Pakistan affairs at MPT level. "
        "Confirm exact sub-topics against the CE syllabus document before use.",
    ),
    (
        "MPT Urdu",
        "mpt-urdu",
        "Urdu (20 marks)",
        20,
        "Urdu has its own MPT outline (OCR of scanned syllabus page): "
        "اجزاے کلام / ترکیبی فعل / زمانے (parts of speech, compound verbs, "
        "tenses) — Urdu script OCR via Tesseract; verify exact wording "
        "against the original scanned page before use.",
    ),
    (
        "MPT Islamic Studies",
        "mpt-islamic-studies",
        "Islamic Studies / Civics & Ethics (20 marks each alternative)",
        20,
        "Islamic Studies: per existing CSS CE syllabus (Annexure-B); for "
        "non-Muslim candidates the alternative is Civics & Ethics. "
        "CIVICS outline (verbatim from the MPT syllabus PDF): "
        "Definition, Nature & Significance. State & its elements. Organs of "
        "State. Fundamental Human Rights. Rights & Obligations of Non-Muslims "
        "under the Constitution of Pakistan-1973. UN aim & Objectives, main "
        "Organs and Agencies. ETHICS outline: Human Values — role of family, "
        "society & educational institutions towards inculcating universal "
        "moral values; Integrity, impartiality & non-partisanship, objectivity, "
        "dedication to public service, empathy, tolerance and compassion "
        "towards the weaker-sections; Emotional intelligence — concepts and "
        "application in administration/governance. OCR text saved in the "
        "source library record; verify against the scanned page.",
    ),
]


def _keywords(text: str) -> list[str]:
    words = [w.strip(".,;:()[]—-").lower() for w in text.split()]
    seen: dict[str, None] = {}
    for w in words:
        if len(w) > 3 and w not in seen:
            seen[w] = None
    return list(seen)[:12]


def import_mpt_topics(db=None, dry_run: bool = False) -> dict:
    db = db or get_database()
    col = db[COLLECTION]
    now = datetime.now(timezone.utc).isoformat()
    written = []
    for i, (subject, subject_id, title, marks, text) in enumerate(SECTIONS, 1):
        doc_id = f"syl-mpt-{subject_id.split('-', 1)[1]}-001"
        doc = {
            "_id": doc_id,
            "kind": "topic",
            "id": doc_id,
            "subject": subject,
            "subjectId": subject_id,
            "code": f"MPT-{i:02d}",
            "category": "mpt",
            "paper": "MPT (MCQ Preliminary Test)",
            "paperTitle": "MPT (MCQ Preliminary Test)",
            "paperSlug": "mpt",
            "occurrence": 1,
            "part": "",
            "topicNumber": "",
            "title": title,
            "text": text,
            "keywords": _keywords(title + " " + text[:200]),
            "marks": marks,
            "source": SOURCE,
            "sourceUrl": SOURCE_URL,
            "sourceLibId": SOURCE_LIB_ID,
            "sourceTextKind": "ocr",
            "page": "1",
            "status": "draft",
            "createdAt": now,
            "updatedAt": now,
        }
        if not dry_run:
            col.replace_one({"_id": doc_id}, doc, upsert=True)
        written.append({"id": doc_id, "subject": subject, "marks": marks})
    return {"written": written, "dryRun": dry_run}


def main() -> None:
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = import_mpt_topics(dry_run=args.dry_run)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
