"""Verify the 229 imported past-paper PDFs are really stored and readable.

Reports, depending on ``STORAGE_BACKEND``:

- ``mongodb``: ``past_paper_files`` collection size (document count +
  total bytes) vs the sum of ``fileSize`` on ``past_papers`` docs;
- ``local``: files on disk under the storage root — count, bytes and any
  missing files (``past_paper_files`` stays empty by design).

Both backends then run a download test for ``--sample N`` papers: reads
each file back through the same ``FileStorage`` interface the API uses
and checks the bytes are a valid PDF of the expected size.

Run from the project root (uses ``backend/.env`` credentials):
    backend/.venv/Scripts/python.exe backend/scripts/verify_past_paper_storage.py
    backend/.venv/Scripts/python.exe backend/scripts/verify_past_paper_storage.py --sample 3
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import BACKEND_DIR, get_settings  # noqa: E402
from app.services.content_service import (  # noqa: E402
    PAST_PAPERS_COLLECTION,
    read_past_paper_file,
)
from app.services.file_storage import (  # noqa: E402
    _safe_local_path,
    create_file_storage,
)

FILES_COLLECTION = "past_paper_files"


def run(args) -> dict:
    from app.db import close_client, get_database

    db = get_database()
    settings = get_settings()
    storage = create_file_storage(settings, db)

    papers = list(
        db[PAST_PAPERS_COLLECTION].find(
            {}, {"fileName": 1, "fileSize": 1, "storageKey": 1, "title": 1}
        )
    )
    declared_bytes = sum(int(p.get("fileSize") or 0) for p in papers)

    storage_info: dict = {}
    if settings.storage_backend == "local":
        root = Path(settings.storage_local_path)
        if not root.is_absolute():
            root = BACKEND_DIR / root
        local_files = 0
        local_bytes = 0
        missing = []
        for paper in papers:
            key = paper.get("storageKey") or f"{paper.get('_id')}.pdf"
            try:
                path = _safe_local_path(root, key)
            except Exception:
                missing.append(paper.get("fileName"))
                continue
            if path.is_file():
                local_files += 1
                try:
                    local_bytes += path.stat().st_size
                except OSError:
                    pass
            else:
                missing.append(paper.get("fileName"))
        storage_info = {
            "storageRoot": str(root),
            "localFiles": local_files,
            "localBytes": local_bytes,
            "missingFiles": missing,
            "bytesMatch": local_bytes == declared_bytes and not missing,
        }
    else:
        files_collection = db[FILES_COLLECTION]
        file_count = files_collection.count_documents({})
        total_bytes = 0
        for doc in files_collection.find({}, {"data": 1}):
            data = doc.get("data")
            total_bytes += len(bytes(data)) if data is not None else 0
        storage_info = {
            "fileDocs": file_count,
            "storedBytes": total_bytes,
            "bytesMatch": total_bytes == declared_bytes,
        }

    sample = papers[: args.sample] if args.sample else []
    downloads = []
    for paper in sample:
        paper_id = str(paper.get("_id"))
        entry = {
            "fileName": paper.get("fileName"),
            "title": paper.get("title"),
            "paperId": paper_id,
        }
        try:
            # Same code path the GET /api/past-papers/{id}/file endpoint uses.
            data, _doc = read_past_paper_file(db, storage, paper_id)
        except Exception as exc:
            entry["error"] = str(exc)[:200]
            downloads.append(entry)
            continue
        if data is None:
            entry["error"] = "storage returned None"
        else:
            entry["bytes"] = len(data)
            entry["isPdf"] = data[:5] == b"%PDF-"
            entry["sizeMatches"] = len(data) == int(paper.get("fileSize") or -1)
        downloads.append(entry)

    summary = {
        "storageBackend": settings.storage_backend,
        "papers": len(papers),
        "declaredBytes": declared_bytes,
        **storage_info,
        "sampleDownloads": downloads,
    }
    close_client()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=3, help="Papers to download-test (0 = skip).")
    args = parser.parse_args()
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
