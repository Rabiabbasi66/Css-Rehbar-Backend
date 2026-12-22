"""Shared helpers for the Phase 3 past-paper pipeline scripts.

Layout under ``data/past_papers/`` (repo root, gitignored):

- ``raw/``            official FPSC PDFs (downloaded by download_past_papers.py)
- ``text/``           extracted text, ``<stem>.txt`` or ``<stem>.ocr.txt``
- ``parsed/``         parser output cache, ``<stem>.json``
- ``reports/``        sample question reports, frequency tables, coverage
- ``pipeline_state.json``  resumable job progress (machine-readable)

Long-running jobs call :func:`record_progress`, which updates
``pipeline_state.json`` and rewrites the managed section of
``docs/PIPELINE_STATUS.md`` between ``<!-- PIPELINE-STATUS:START -->`` and
``<!-- PIPELINE-STATUS:END -->`` markers.
"""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DATA_DIR = REPO_ROOT / "data" / "past_papers"
RAW_DIR = DATA_DIR / "raw"
TEXT_DIR = DATA_DIR / "text"
PARSED_DIR = DATA_DIR / "parsed"
REPORTS_DIR = DATA_DIR / "reports"
MANIFEST_PATH = DATA_DIR / "manifest.csv"
STATE_PATH = DATA_DIR / "pipeline_state.json"
STATUS_DOC = REPO_ROOT / "docs" / "PIPELINE_STATUS.md"

STATUS_START = "<!-- PIPELINE-STATUS:START -->"
STATUS_END = "<!-- PIPELINE-STATUS:END -->"

PARSER_VERSION = "phase3-v2"
TAXONOMY_VERSION = "phase3-v1"

# Canonical subjects whose papers the deterministic parser cannot split yet.
# Their PDFs are still downloaded, extracted and imported for reading; only
# question splitting / topic tagging is skipped until parser rules exist.
UNSUPPORTED_PARSER_SUBJECTS = frozenset(
    {
        "Arabic",
        "Balochi",
        "Pashto",
        "Persian",
        "Punjabi",
        "Sindhi",
        "Urdu Literature",
    }
)

# A paper is flagged for review when extracted text is this small on average
# per page, or when the parser finds zero questions outside unsupported
# subjects.
POOR_EXTRACTION_CHARS_PER_PAGE = 120
EXPECTED_MCQS = 20
EXPECTED_DESCRIPTIVE = 8


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_dirs() -> None:
    for directory in (RAW_DIR, TEXT_DIR, PARSED_DIR, REPORTS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def load_manifest(path: Path = MANIFEST_PATH) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def manifest_by_file(path: Path = MANIFEST_PATH) -> dict[str, dict]:
    return {
        (row.get("file_name") or "").strip(): row
        for row in load_manifest(path)
        if (row.get("file_name") or "").strip()
    }


def pdf_stem(file_name: str) -> str:
    return re.sub(r"\.pdf$", "", (file_name or "").strip(), flags=re.I)


def text_path_for(pdf_path: Path, text_dir: Path = TEXT_DIR) -> Path:
    stem = pdf_stem(pdf_path.name)
    ocr_candidate = text_dir / f"{stem}.ocr.txt"
    if ocr_candidate.is_file():
        return ocr_candidate
    return text_dir / f"{stem}.txt"


def parsed_path_for(pdf_path: Path, parsed_dir: Path = PARSED_DIR) -> Path:
    return parsed_dir / f"{pdf_stem(pdf_path.name)}.json"


def load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"version": 1, "jobs": {}}


def save_state(state: dict) -> None:
    ensure_dirs()
    STATE_PATH.write_text(
        json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    write_status_doc(state)


def record_progress(job: str, **fields) -> dict:
    """Merge ``fields`` into the job entry and refresh PIPELINE_STATUS.md."""
    state = load_state()
    entry = state.setdefault("jobs", {}).setdefault(job, {})
    entry.update(fields)
    entry["updatedAt"] = utcnow_iso()
    save_state(state)
    return entry


def job_finished(job: str, **fields) -> dict:
    return record_progress(job, status="done", finishedAt=utcnow_iso(), **fields)


def write_status_doc(state: dict | None = None) -> None:
    """Rewrite the managed block of docs/PIPELINE_STATUS.md from state."""
    state = state if state is not None else load_state()
    jobs = state.get("jobs", {})
    lines = [STATUS_START, "", "## Auto-updated job status", ""]
    if not jobs:
        lines.append("_No pipeline jobs have recorded progress yet._")
    else:
        lines.append("| Job | Status | Progress | Updated |")
        lines.append("| --- | --- | --- | --- |")
        for name in sorted(jobs):
            job = jobs[name]
            status = job.get("status", "unknown")
            progress = job.get("progress") or job.get("summary") or ""
            updated = (job.get("updatedAt") or job.get("finishedAt") or "")[:19]
            lines.append(f"| `{name}` | {status} | {progress} | {updated} |")
    lines += ["", STATUS_END, ""]
    block = "\n".join(lines)

    if STATUS_DOC.is_file():
        text = STATUS_DOC.read_text(encoding="utf-8")
        if STATUS_START in text and STATUS_END in text:
            text = re.sub(
                re.escape(STATUS_START) + r".*?" + re.escape(STATUS_END) + r"\n?",
                block,
                text,
                count=1,
                flags=re.S,
            )
        else:
            text = text.rstrip() + "\n\n" + block
    else:
        text = (
            "# Phase 3 Pipeline Status\n\n"
            "Tracks the past-paper content pipeline (download → extract → "
            "parse → import → tag → report). The block below is regenerated "
            "by `backend/scripts/pipeline_lib.py` whenever a job runs.\n\n"
            + block
        )
    STATUS_DOC.write_text(text, encoding="utf-8")
