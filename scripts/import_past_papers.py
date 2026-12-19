"""Import official FPSC CSS past papers into the past_papers collection.

Reads ``data/past_papers/manifest.csv`` and the PDFs in ``data/past_papers/raw/``
(repo root, gitignored). Idempotent and resumable: a paper is skipped when a
document with the same SHA-256 already exists, so the script can be re-run
after interruptions. Uses the same validation and storage backend as the
admin upload endpoint; records are tagged ``source="fpsc.gov.pk"`` and
``provenance="official"``.

Run from the project root (Git Bash):
    backend/.venv/Scripts/python.exe backend/scripts/import_past_papers.py

Dry run (mapping report only, nothing written):
    backend/.venv/Scripts/python.exe backend/scripts/import_past_papers.py --dry-run
"""

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.data.subjects import find_subject_by_title  # noqa: E402
from app.db import close_client, get_database  # noqa: E402
from app.services.content_service import (  # noqa: E402
    PAST_PAPERS_COLLECTION,
    find_past_paper_by_sha256,
    import_past_paper,
)
from app.services.file_storage import create_file_storage  # noqa: E402

REPO_ROOT = BACKEND_DIR.parent
DEFAULT_MANIFEST = REPO_ROOT / "data" / "past_papers" / "manifest.csv"
DEFAULT_RAW_DIR = REPO_ROOT / "data" / "past_papers" / "raw"

PAPER_PART_RE = re.compile(r"\s*Paper[-\s]?([IVX]+)\s*$", re.I)
NM_MARKER_RE = re.compile(r"\s*\(NM\)\s*$", re.I)

# Manifest names that do not match a canonical subject title 1:1.
# Comparative Study of Major Religions is the non-Muslim alternative to
# Islamic Studies, so its papers live under the compulsory Islamic Studies
# subject (CE-06) — it is NOT an optional subject.
SUBJECT_ALIASES = {
    "comparative studies": "Islamic Studies / Ethics",
    "islamic studies": "Islamic Studies / Ethics",
}


def _paper_part(manifest_subject: str) -> str | None:
    match = PAPER_PART_RE.search(manifest_subject.strip())
    if not match:
        return None
    return match.group(1).upper()


def _base_subject_name(manifest_subject: str) -> str:
    name = PAPER_PART_RE.sub("", manifest_subject.strip())
    name = NM_MARKER_RE.sub("", name).strip()
    return name


def resolve_subject(manifest_subject: str) -> dict | None:
    """Map a manifest subject string to a canonical subject record."""
    base = _base_subject_name(manifest_subject)
    alias_title = SUBJECT_ALIASES.get(base.lower())
    if alias_title:
        return find_subject_by_title(alias_title)
    return find_subject_by_title(base) or find_subject_by_title(manifest_subject.strip())


def build_title(
    canonical_title: str, manifest_subject: str, year: str, part: str | None
) -> str:
    base_key = _base_subject_name(manifest_subject).lower()
    if "comparative" in base_key:
        # Comparative Study of Major Religions = non-Muslim alternative to
        # Islamic Studies; keep the distinction visible in the title.
        title = f"{canonical_title} - Comparative Study of Major Religions {year}"
    else:
        title = f"{canonical_title} {year}"
    if part:
        title += f" - Paper {part}"
    return title


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_manifest_rows(manifest_path: Path):
    with manifest_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            yield row


def run_import(args) -> dict:
    manifest_path = Path(args.manifest)
    raw_dir = Path(args.raw_dir)
    if not manifest_path.is_file():
        raise SystemExit(f"Manifest not found: {manifest_path}")
    if not raw_dir.is_dir():
        raise SystemExit(f"Raw PDF directory not found: {raw_dir}")

    settings = get_settings()
    db = None
    storage = None
    max_pdf_bytes = settings.max_pdf_bytes
    if not args.dry_run or args.check_db:
        db = get_database()
        storage = create_file_storage(settings, db)

    summary = {
        "manifest": str(manifest_path),
        "rawDir": str(raw_dir),
        "dryRun": bool(args.dry_run),
        "total": 0,
        "imported": 0,
        "skippedExisting": 0,
        "missingFile": [],
        "unmappedSubject": [],
        "failed": [],
    }

    for index, row in enumerate(iter_manifest_rows(manifest_path), start=1):
        if args.limit and index > args.limit:
            break
        summary["total"] += 1
        file_name = (row.get("file_name") or "").strip()
        manifest_subject = (row.get("subject") or "").strip()
        year = (row.get("year") or "").strip()
        source_url = (row.get("source_url") or "").strip()
        pdf_path = raw_dir / file_name

        if not file_name or not pdf_path.is_file():
            summary["missingFile"].append(file_name or f"row-{index}")
            continue

        subject_record = resolve_subject(manifest_subject)
        if subject_record is None:
            summary["unmappedSubject"].append(manifest_subject)
            continue

        part = _paper_part(manifest_subject)
        title = build_title(subject_record["title"], manifest_subject, year, part)

        if args.dry_run:
            if db is not None:
                digest = sha256_file(pdf_path)
                existing = find_past_paper_by_sha256(db, digest)
            else:
                existing = None
            status = "skip-existing" if existing else "would-import"
            print(
                json.dumps(
                    {
                        "file": file_name,
                        "subject": manifest_subject,
                        "canonicalSubject": subject_record["title"],
                        "paperCode": subject_record["code"],
                        "year": year,
                        "title": title,
                        "status": status,
                    },
                    ensure_ascii=False,
                )
            )
            if existing:
                summary["skippedExisting"] += 1
            else:
                summary["imported"] += 1
            continue

        try:
            data = pdf_path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if find_past_paper_by_sha256(db, digest):
                summary["skippedExisting"] += 1
                continue
            import_past_paper(
                db,
                storage,
                file_name=file_name,
                data=data,
                title=title,
                subject=subject_record["title"],
                year=year,
                source_url=source_url,
                provenance="official",
                max_pdf_bytes=max_pdf_bytes,
            )
            summary["imported"] += 1
        except Exception as exc:  # keep going; report at the end
            summary["failed"].append({"file": file_name, "error": str(exc)[:300]})

    if db is not None:
        try:
            papers = list(
                db[PAST_PAPERS_COLLECTION].find(
                    {}, {"fileSize": 1, "subject": 1, "year": 1}
                )
            )
            summary["collection"] = {
                "pastPapers": len(papers),
                "pdfBytes": sum(int(doc.get("fileSize") or 0) for doc in papers),
                "bySubject": {},
                "byYear": {},
            }
            for doc in papers:
                subject = doc.get("subject") or "?"
                year = str(doc.get("year") or "?")
                summary["collection"]["bySubject"][subject] = (
                    summary["collection"]["bySubject"].get(subject, 0) + 1
                )
                summary["collection"]["byYear"][year] = (
                    summary["collection"]["byYear"].get(year, 0) + 1
                )
        except Exception:
            pass
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--raw-dir", default=str(DEFAULT_RAW_DIR))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--check-db",
        action="store_true",
        help="With --dry-run, also query MongoDB to detect already-imported files.",
    )
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    summary = run_import(args)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    close_client()


if __name__ == "__main__":
    main()
