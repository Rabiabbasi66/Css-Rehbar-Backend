"""Extract text from every PDF in ``data/past_papers/raw/``.

Output per paper in ``data/past_papers/text/``:

- ``<stem>.txt``      normal text-layer extraction
- ``<stem>.ocr.txt``  OCR fallback (only when the PDF has no usable text
                      layer and OCR tools are installed); marked in the
                      report with ``usedOcr: true``

A machine report is written to ``data/past_papers/reports/
extraction_report.json`` listing method, page/char counts, warnings and
poor extractions. Resumable: existing text files are skipped unless
``--force`` is passed.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/extract_past_paper_text.py
    backend/.venv/Scripts/python.exe backend/scripts/extract_past_paper_text.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.past_paper_extraction import (  # noqa: E402
    ExtractionError,
    extract_pdf_document,
    render_text_file,
)
from scripts.pipeline_lib import (  # noqa: E402
    PARSED_DIR,
    POOR_EXTRACTION_CHARS_PER_PAGE,
    RAW_DIR,
    REPORTS_DIR,
    TEXT_DIR,
    ensure_dirs,
    job_finished,
    manifest_by_file,
    pdf_stem,
    record_progress,
    text_path_for,
    utcnow_iso,
)


def _existing_text(pdf_path: Path, text_dir: Path) -> Path | None:
    for candidate in (
        text_dir / f"{pdf_stem(pdf_path.name)}.ocr.txt",
        text_dir / f"{pdf_stem(pdf_path.name)}.txt",
    ):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def run(args) -> dict:
    raw_dir = Path(args.raw_dir)
    text_dir = Path(args.text_dir)
    ensure_dirs()
    meta = manifest_by_file()
    pdfs = sorted(raw_dir.glob("*.pdf")) if raw_dir.is_dir() else []
    if args.limit:
        pdfs = pdfs[: args.limit]

    report = {
        "generatedAt": utcnow_iso(),
        "rawDir": str(raw_dir),
        "textDir": str(text_dir),
        "dryRun": bool(args.dry_run),
        "total": len(pdfs),
        "extracted": 0,
        "skippedExisting": 0,
        "usedOcr": 0,
        "ocrRequired": 0,
        "failed": [],
        "poorExtractions": [],
        "files": [],
    }

    for index, pdf_path in enumerate(pdfs, start=1):
        row = meta.get(pdf_path.name, {})
        entry = {
            "file": pdf_path.name,
            "subject": row.get("subject", ""),
            "year": row.get("year", ""),
        }
        existing = _existing_text(pdf_path, text_dir)
        if existing and not args.force:
            report["skippedExisting"] += 1
            entry["status"] = "skipped-existing"
            entry["textFile"] = existing.name
            report["files"].append(entry)
            continue

        if args.dry_run:
            report["extracted"] += 1
            entry["status"] = "would-extract"
            report["files"].append(entry)
            continue

        try:
            doc = extract_pdf_document(pdf_path, allow_ocr=not args.no_ocr)
        except ExtractionError as exc:
            report["failed"].append({"file": pdf_path.name, "error": str(exc)[:300]})
            entry["status"] = "failed"
            report["files"].append(entry)
            continue

        stem = pdf_stem(pdf_path.name)
        suffix = ".ocr.txt" if doc.used_ocr else ".txt"
        out_path = text_dir / f"{stem}{suffix}"
        out_path.write_text(render_text_file(doc.pages), encoding="utf-8")

        chars_per_page = doc.char_count / max(doc.page_count, 1)
        poor = chars_per_page < POOR_EXTRACTION_CHARS_PER_PAGE
        if doc.ocr_required and not doc.used_ocr:
            poor = True
        entry.update(
            {
                "status": "extracted",
                "textFile": out_path.name,
                "method": doc.method,
                "pages": doc.page_count,
                "chars": doc.char_count,
                "charsPerPage": round(chars_per_page, 1),
                "usedOcr": doc.used_ocr,
                "ocrRequired": doc.ocr_required,
                "poor": poor,
                "warnings": doc.warnings[:5],
            }
        )
        report["extracted"] += 1
        if doc.used_ocr:
            report["usedOcr"] += 1
        if doc.ocr_required:
            report["ocrRequired"] += 1
        if poor:
            report["poorExtractions"].append(pdf_path.name)
        report["files"].append(entry)

        if index % 20 == 0:
            record_progress(
                "extract-past-paper-text",
                status="running",
                progress=f"{index}/{len(pdfs)} PDFs",
            )

    if not args.dry_run:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        report_path = REPORTS_DIR / "extraction_report.json"
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        job_finished(
            "extract-past-paper-text",
            progress=(
                f"{report['extracted']} extracted, {report['skippedExisting']} "
                f"skipped, {report['usedOcr']} OCR, {len(report['failed'])} failed, "
                f"{len(report['poorExtractions'])} poor"
            ),
            report=str(report_path),
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(RAW_DIR))
    parser.add_argument("--text-dir", default=str(TEXT_DIR))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-ocr", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    report = run(args)
    print(
        json.dumps(
            {k: v for k, v in report.items() if k != "files"},
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
