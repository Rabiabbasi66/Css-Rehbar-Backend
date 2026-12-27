"""Split extracted past-paper text into questions (parsed JSON cache).

For every PDF in ``data/past_papers/raw/`` this script:

1. Finds the extracted text in ``data/past_papers/text/`` (``.txt`` or
   ``.ocr.txt``). Papers without text are reported and skipped.
2. Resolves the canonical subject via the manifest + subject aliases
   (same mapping as ``import_past_papers.py``).
3. Marks unsupported-parser subjects (Arabic, Balochi, Pashto, Persian,
   Punjabi, Sindhi, Urdu Literature) without attempting a split.
4. Runs ``app.services.past_paper_parser.parse_paper`` and writes
   ``data/past_papers/parsed/<stem>.json`` with questions, counts,
   warnings and a ``parserStatus``.

Resumable: a parsed file is skipped when it exists with the current
``PARSER_VERSION`` unless ``--force`` is passed. ``--dry-run`` prints the
per-paper counts without writing files.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/parse_past_papers.py
    backend/.venv/Scripts/python.exe backend/scripts/parse_past_papers.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.past_paper_parser import parse_paper  # noqa: E402
from scripts.import_past_papers import (  # noqa: E402
    _paper_part,
    build_title,
    resolve_subject,
)
from scripts.pipeline_lib import (  # noqa: E402
    EXPECTED_DESCRIPTIVE,
    PARSED_DIR,
    PARSER_VERSION,
    POOR_EXTRACTION_CHARS_PER_PAGE,
    RAW_DIR,
    REPORTS_DIR,
    TEXT_DIR,
    UNSUPPORTED_PARSER_SUBJECTS,
    ensure_dirs,
    job_finished,
    load_manifest,
    manifest_by_file,
    parsed_path_for,
    pdf_stem,
    record_progress,
    text_path_for,
    utcnow_iso,
)

PAGE_MARKER_RE = re.compile(r"^===== PAGE (\d+) =====\s*$")
MCQ_COUNT_MIN, MCQ_COUNT_MAX = 10, 30
DESC_COUNT_MAX = EXPECTED_DESCRIPTIVE + 8


def pages_from_text(text: str) -> list[str]:
    """Split render_text_file output back into per-page strings."""
    pages: list[str] = []
    current: list[str] = []
    for line in (text or "").split("\n"):
        if PAGE_MARKER_RE.match(line.strip()):
            if current:
                pages.append("\n".join(current))
            current = []
            continue
        current.append(line)
    if current:
        pages.append("\n".join(current))
    return [page for page in pages if page.strip()]


DESC_COUNT_MIN = 4


def count_flags(counts: dict) -> list[str]:
    flags: list[str] = []
    mcq, desc = counts.get("mcq", 0), counts.get("descriptive", 0)
    total = mcq + desc
    if total == 0:
        flags.append("no-questions")
        return flags
    if mcq and not (MCQ_COUNT_MIN <= mcq <= MCQ_COUNT_MAX):
        flags.append(f"mcq-count-unusual({mcq})")
    if 0 < desc < DESC_COUNT_MIN:
        flags.append(f"descriptive-count-low({desc})")
    if desc > DESC_COUNT_MAX:
        flags.append(f"descriptive-count-high({desc})")
    return flags


def parse_one(pdf_path: Path, row: dict, args) -> dict:
    stem = pdf_stem(pdf_path.name)
    manifest_subject = (row.get("subject") or "").strip()
    year_text = (row.get("year") or "").strip()
    entry = {
        "fileName": pdf_path.name,
        "stem": stem,
        "manifestSubject": manifest_subject,
        "year": year_text,
        "category": (row.get("category") or "").strip(),
        "sourceUrl": (row.get("source_url") or "").strip(),
        "parserVersion": PARSER_VERSION,
        "parsedAt": utcnow_iso(),
    }

    text_path = text_path_for(pdf_path, Path(args.text_dir))
    if not text_path.is_file():
        entry.update(
            {
                "parserStatus": "missing-text",
                "questions": [],
                "counts": {"mcq": 0, "descriptive": 0, "total": 0},
                "flags": ["missing-text"],
                "warnings": [f"No extracted text at {text_path.name}"],
            }
        )
        return entry

    subject_record = resolve_subject(manifest_subject)
    if subject_record is None:
        entry.update(
            {
                "parserStatus": "unmapped-subject",
                "canonicalSubject": "",
                "paperCode": "",
                "title": "",
                "questions": [],
                "counts": {"mcq": 0, "descriptive": 0, "total": 0},
                "flags": ["unmapped-subject"],
                "warnings": [f"No canonical subject for '{manifest_subject}'"],
            }
        )
        return entry

    canonical = subject_record["title"]
    part = _paper_part(manifest_subject)
    entry["canonicalSubject"] = canonical
    entry["paperCode"] = subject_record.get("code", "")
    entry["title"] = build_title(canonical, manifest_subject, year_text, part)

    if canonical in UNSUPPORTED_PARSER_SUBJECTS:
        entry.update(
            {
                "parserStatus": "unsupported-parser",
                "questions": [],
                "counts": {"mcq": 0, "descriptive": 0, "total": 0},
                "flags": ["unsupported-parser"],
                "warnings": ["Subject is not supported by the question parser yet."],
            }
        )
        return entry

    try:
        year_int = int(year_text)
    except ValueError:
        year_int = 0
    pages = pages_from_text(text_path.read_text(encoding="utf-8", errors="replace"))
    parsed = parse_paper(
        subject=manifest_subject,
        year=year_int,
        pages=pages,
        canonical_subject=canonical,
        filename_stem=stem,
    )
    questions = [q.to_dict() for q in parsed.questions]
    counts = {
        "mcq": sum(1 for q in questions if q.get("questionType") == "mcq"),
        "descriptive": sum(1 for q in questions if q.get("questionType") != "mcq"),
        "total": len(questions),
    }
    status = "ok" if questions else "no-questions"
    flags = count_flags(counts)
    if status == "no-questions":
        flags = ["no-questions"]
    warnings = list(parsed.warnings)
    if pages and (sum(len(p) for p in pages) / len(pages)) < POOR_EXTRACTION_CHARS_PER_PAGE:
        warnings.append("Extracted text looks thin; check the text file manually.")
    entry.update(
        {
            "parserStatus": status,
            "questions": questions,
            "counts": counts,
            "flags": flags,
            "warnings": warnings,
            "paperMarks": parsed.paper_marks,
            "mcqMarks": parsed.mcq_marks,
            "pageCount": len(pages),
        }
    )
    return entry


def run(args) -> dict:
    raw_dir = Path(args.raw_dir)
    parsed_dir = Path(args.parsed_dir)
    ensure_dirs()
    rows = manifest_by_file()
    pdfs = sorted(raw_dir.glob("*.pdf")) if raw_dir.is_dir() else []
    if args.limit:
        pdfs = pdfs[: args.limit]

    report = {
        "generatedAt": utcnow_iso(),
        "rawDir": str(raw_dir),
        "parsedDir": str(parsed_dir),
        "dryRun": bool(args.dry_run),
        "total": len(pdfs),
        "parsed": 0,
        "skippedExisting": 0,
        "statuses": {},
        "flagged": [],
        "entries": [],
    }

    for index, pdf_path in enumerate(pdfs, start=1):
        out_path = parsed_dir / f"{pdf_stem(pdf_path.name)}.json"
        row = rows.get(pdf_path.name, {})
        if out_path.is_file() and not args.force and not args.dry_run:
            try:
                cached = json.loads(out_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                cached = {}
            if cached.get("parserVersion") == PARSER_VERSION:
                report["skippedExisting"] += 1
                status = cached.get("parserStatus", "?")
                report["statuses"][status] = report["statuses"].get(status, 0) + 1
                if cached.get("flags"):
                    report["flagged"].append(
                        {
                            "file": pdf_path.name,
                            "flags": cached["flags"],
                            "counts": cached.get("counts", {}),
                        }
                    )
                report["entries"].append(
                    {
                        "file": cached.get("fileName") or pdf_path.name,
                        "subject": cached.get("canonicalSubject")
                        or cached.get("manifestSubject", ""),
                        "status": status,
                        "counts": cached.get("counts", {}),
                        "flags": cached.get("flags", []),
                    }
                )
                continue

        entry = parse_one(pdf_path, row, args)
        status = entry["parserStatus"]
        report["statuses"][status] = report["statuses"].get(status, 0) + 1
        if args.dry_run:
            report["parsed"] += 1
        else:
            out_path.write_text(
                json.dumps(entry, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            report["parsed"] += 1
        if entry.get("flags"):
            report["flagged"].append(
                {
                    "file": pdf_path.name,
                    "flags": entry["flags"],
                    "counts": entry.get("counts", {}),
                }
            )
        report["entries"].append(
            {
                "file": entry["fileName"],
                "subject": entry.get("canonicalSubject") or entry["manifestSubject"],
                "status": status,
                "counts": entry.get("counts", {}),
                "flags": entry.get("flags", []),
            }
        )
        if index % 25 == 0:
            record_progress(
                "parse-past-papers",
                status="running",
                progress=f"{index}/{len(pdfs)} PDFs",
            )

    if not args.dry_run:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        report_path = REPORTS_DIR / "parse_report.json"
        slim = {k: v for k, v in report.items() if k != "entries"}
        report_path.write_text(
            json.dumps(slim, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        REPORTS_DIR.joinpath("parse_counts.json").write_text(
            json.dumps(report["entries"], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        job_finished(
            "parse-past-papers",
            progress=(
                f"{report['parsed']} parsed, {report['skippedExisting']} skipped, "
                f"{len(report['flagged'])} flagged"
            ),
            statuses=report["statuses"],
            report=str(report_path),
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(RAW_DIR))
    parser.add_argument("--text-dir", default=str(TEXT_DIR))
    parser.add_argument("--parsed-dir", default=str(PARSED_DIR))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    report = run(args)
    print(
        json.dumps(
            {k: v for k, v in report.items() if k != "entries"},
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
