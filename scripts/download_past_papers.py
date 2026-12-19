"""Download official FPSC CSS past papers into ``data/past_papers/raw/``.

Two modes:

1. Manifest mode (default): reads ``data/past_papers/manifest.csv`` and
   downloads each ``source_url`` to ``raw/<file_name>``. Files that already
   exist and start with ``%PDF`` are skipped, so the script is idempotent
   and resumable.

2. Discovery mode (``--page URL``): fetches an FPSC page, extracts every
   ``.pdf`` link, downloads new files into ``raw/`` and appends rows to the
   manifest. Subject/year are only filled when they can be determined
   deterministically from the file name; otherwise the row is left blank
   for manual review (the import script skips unmapped subjects).

Downloads happen one file at a time with a pause (``--pause`` seconds,
default 2.0) to be polite to fpsc.gov.pk. Only fpsc.gov.pk URLs are
fetched unless ``--allow-other-hosts`` is passed.

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/download_past_papers.py
    backend/.venv/Scripts/python.exe backend/scripts/download_past_papers.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.pipeline_lib import (  # noqa: E402
    MANIFEST_PATH,
    RAW_DIR,
    ensure_dirs,
    job_finished,
    load_manifest,
    manifest_by_file,
    record_progress,
)

ALLOWED_HOSTS = {"fpsc.gov.pk", "www.fpsc.gov.pk"}
PDF_LINK_RE = re.compile(r'href=["\']([^"\']+\.pdf(?:\?[^"\']*)?)["\']', re.I)
YEAR_RE = re.compile(r"(20\d{2})")

USER_AGENT = "CSS-Rehbar-pipeline/1.0 (personal exam prep; contact: local)"


def _fetch(url: str, timeout: int = 60) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _is_allowed_url(url: str, allow_other_hosts: bool) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return allow_other_hosts or host in ALLOWED_HOSTS


def _looks_like_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(5).startswith(b"%PDF-")
    except OSError:
        return False


def _download(url: str, dest: Path, timeout: int = 120) -> str:
    """Download to a temp file then rename; returns 'downloaded'."""
    tmp = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, tmp.open(
            "wb"
        ) as out:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
    if not _looks_like_pdf(tmp):
        tmp.unlink(missing_ok=True)
        raise RuntimeError("downloaded file is not a PDF")
    tmp.replace(dest)
    return "downloaded"


def run_manifest_mode(args) -> dict:
    rows = load_manifest(Path(args.manifest))
    raw_dir = Path(args.raw_dir)
    ensure_dirs()
    summary = {
        "mode": "manifest",
        "total": len(rows),
        "skippedExisting": 0,
        "downloaded": 0,
        "failed": [],
        "dryRun": bool(args.dry_run),
    }
    done = 0
    for row in rows:
        if args.limit and done >= args.limit:
            break
        done += 1
        file_name = (row.get("file_name") or "").strip()
        url = (row.get("source_url") or "").strip()
        if not file_name or not url:
            summary["failed"].append({"file": file_name or "?", "error": "missing url"})
            continue
        dest = raw_dir / file_name
        if dest.is_file() and _looks_like_pdf(dest):
            summary["skippedExisting"] += 1
            continue
        if not _is_allowed_url(url, args.allow_other_hosts):
            summary["failed"].append({"file": file_name, "error": "host not allowed"})
            continue
        if args.dry_run:
            summary["downloaded"] += 1
            continue
        try:
            _download(url, dest)
            summary["downloaded"] += 1
        except Exception as exc:  # keep going; resumable on re-run
            summary["failed"].append({"file": file_name, "error": str(exc)[:300]})
        if args.pause > 0:
            time.sleep(args.pause)
        if done % 25 == 0:
            record_progress(
                "download-past-papers",
                status="running",
                progress=f"{done}/{len(rows)} rows",
            )
    if not args.dry_run:
        job_finished(
            "download-past-papers",
            progress=f"{summary['downloaded']} downloaded, "
            f"{summary['skippedExisting']} already present, "
            f"{len(summary['failed'])} failed",
            summary={k: v for k, v in summary.items() if k != "failed"},
            failures=len(summary["failed"]),
        )
    return summary


def _guess_subject_from_filename(stem: str) -> str:
    """Deterministic subject guess: longest canonical-subject keyword match.

    Returns "" when nothing matches — never invents a mapping.
    """
    from app.data.subjects import list_all_subjects

    normalized = re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()
    normalized = re.sub(r"\b(paper|subjective|objective|nm|i{1,3}v?|pdf)\b", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    best = ""
    for subject in list_all_subjects():
        title = subject["title"].lower()
        keywords = [title] + [
            part.strip() for part in re.split(r"[&/,()]", title) if len(part.strip()) > 3
        ]
        for keyword in keywords:
            kw = re.sub(r"[^a-z0-9]+", " ", keyword).strip()
            if kw and re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", normalized):
                if len(title) > len(best):
                    best = subject["title"]
    return best


def run_discovery_mode(args) -> dict:
    raw_dir = Path(args.raw_dir)
    ensure_dirs()
    existing = {p.name.lower() for p in raw_dir.glob("*.pdf")}
    known_files = {name.lower() for name in manifest_by_file(Path(args.manifest))}
    found: dict[str, str] = {}
    for page_url in args.page:
        if not _is_allowed_url(page_url, args.allow_other_hosts):
            raise SystemExit(f"Refusing non-FPSC page without --allow-other-hosts: {page_url}")
        html = _fetch(page_url).decode("utf-8", errors="replace")
        for match in PDF_LINK_RE.finditer(html):
            href = match.group(1).strip()
            absolute = urllib.parse.urljoin(page_url, href)
            name = Path(urllib.parse.urlparse(absolute).path).name
            if name.lower().endswith(".pdf"):
                found[name] = absolute
    summary = {
        "mode": "discover",
        "pages": args.page,
        "pdfLinksFound": len(found),
        "skippedExisting": 0,
        "downloaded": 0,
        "manifestAppended": 0,
        "unmatched": [],
        "failed": [],
        "dryRun": bool(args.dry_run),
    }
    new_rows = []
    for name, url in sorted(found.items()):
        if name.lower() in existing or name.lower() in known_files:
            summary["skippedExisting"] += 1
            continue
        stem = re.sub(r"\.pdf$", "", name, flags=re.I)
        year_match = YEAR_RE.search(stem)
        year = year_match.group(1) if year_match else ""
        subject = _guess_subject_from_filename(stem)
        if not subject:
            summary["unmatched"].append(name)
        if args.dry_run:
            summary["downloaded"] += 1
            continue
        dest = raw_dir / name
        try:
            _download(url, dest)
            summary["downloaded"] += 1
            existing.add(name.lower())
        except Exception as exc:
            summary["failed"].append({"file": name, "error": str(exc)[:300]})
            continue
        if subject:
            new_rows.append(
                {
                    "year": year,
                    "subject": subject,
                    "category": "",
                    "source_url": url,
                    "file_name": name,
                }
            )
        if args.pause > 0:
            time.sleep(args.pause)
    if new_rows and not args.dry_run:
        manifest_path = Path(args.manifest)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not manifest_path.is_file()
        with manifest_path.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["year", "subject", "category", "source_url", "file_name"],
            )
            if write_header:
                writer.writeheader()
            writer.writerows(new_rows)
        summary["manifestAppended"] = len(new_rows)
    if not args.dry_run:
        job_finished(
            "download-past-papers",
            progress=f"discover: {summary['downloaded']} new of {summary['pdfLinksFound']} links",
        )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(MANIFEST_PATH))
    parser.add_argument("--raw-dir", default=str(RAW_DIR))
    parser.add_argument(
        "--page",
        action="append",
        default=[],
        help="Discovery mode: FPSC page URL to scrape for PDF links (repeatable).",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=2.0,
        help="Seconds to pause between downloads (default 2.0).",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--allow-other-hosts", action="store_true")
    args = parser.parse_args()

    if args.page:
        summary = run_discovery_mode(args)
    else:
        summary = run_manifest_mode(args)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
