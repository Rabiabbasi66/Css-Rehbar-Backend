"""Download the official FPSC CSS syllabus PDF(s) — politely.

The CE-2016-and-onwards CSS syllabus is published by FPSC as ONE combined
PDF covering every compulsory and optional subject, so the default list
contains a single entry. The script is still written for a list so extra
syllabus PDFs can be added later; every file is fetched one at a time
with a pause in between, existing files are skipped, and the run stops
immediately if FPSC blocks or rate-limits us.

Files land in ``data/syllabus/raw/`` (gitignored).

Run from the project root:
    backend/.venv/Scripts/python.exe backend/scripts/download_syllabus.py
    backend/.venv/Scripts/python.exe backend/scripts/download_syllabus.py --pause 10
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.syllabus_topics import SYLLABUS_SOURCE_URL  # noqa: E402
from scripts.pipeline_lib import ensure_dirs, record_progress, job_finished  # noqa: E402

RAW_DIR = REPO_ROOT / "data" / "syllabus" / "raw"
USER_AGENT = "CSS-Rehbar personal study tool (one file at a time)"

# (url, local file name). Extend this list if FPSC splits the syllabus.
SYLLABUS_FILES = [
    (SYLLABUS_SOURCE_URL, "Syllabus-for-CE-2016-and-onwards.pdf"),
]

BLOCK_CODES = {401, 403, 429}


def download_one(url: str, dest: Path, timeout: int = 120) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}", "blocked": exc.code in BLOCK_CODES}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200], "blocked": False}
    if status and status >= 400:
        return {"ok": False, "error": f"HTTP {status}", "blocked": status in BLOCK_CODES}
    if not data.startswith(b"%PDF"):
        return {"ok": False, "error": "response is not a PDF", "blocked": False}
    dest.write_bytes(data)
    return {"ok": True, "bytes": len(data)}


def run(args) -> dict:
    ensure_dirs()
    raw_dir = Path(args.raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    pause = max(0.0, float(args.pause))
    entries = SYLLABUS_FILES if not args.url else [(args.url, args.name or "syllabus.pdf")]

    results = []
    stopped = False
    for index, (url, name) in enumerate(entries):
        dest = raw_dir / name
        if dest.is_file() and dest.stat().st_size > 0:
            results.append({"file": name, "status": "skipped-existing", "bytes": dest.stat().st_size})
            continue
        if index > 0 and pause:
            time.sleep(pause)
        record_progress("download-syllabus", status="running", progress=f"fetching {name}")
        outcome = download_one(url, dest, timeout=args.timeout)
        outcome["file"] = name
        outcome["url"] = url
        results.append(outcome)
        if not outcome.get("ok"):
            if outcome.get("blocked"):
                stopped = True
            break
    summary = {
        "rawDir": str(raw_dir),
        "results": results,
        "downloaded": sum(1 for r in results if r.get("ok")),
        "skipped": sum(1 for r in results if r.get("status") == "skipped-existing"),
        "failed": [r["file"] for r in results if not r.get("ok") and not r.get("blocked")],
        "blocked": stopped,
        "status": "blocked" if stopped else ("done" if not summary_failed(results) else "partial"),
    }
    job_finished(
        "download-syllabus",
        progress=(
            f"{summary['downloaded']} downloaded, {summary['skipped']} existing, "
            f"{len(summary['failed'])} failed"
            + (" — BLOCKED, stopped" if stopped else "")
        ),
    )
    return summary


def summary_failed(results: list[dict]) -> bool:
    return any(not r.get("ok") and r.get("status") != "skipped-existing" for r in results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", default=str(RAW_DIR))
    parser.add_argument("--pause", type=float, default=5.0, help="Seconds between downloads.")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--url", default="", help="Override: single URL to fetch.")
    parser.add_argument("--name", default="", help="Local file name for --url.")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
