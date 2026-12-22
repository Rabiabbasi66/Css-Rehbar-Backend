import argparse
import json
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from bson.json_util import dumps

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.db import close_client, get_client  # noqa: E402
from app.services.network import (  # noqa: E402
    friendly_network_error,
    is_network_error,
    is_transient_error,
    transient_retry_delay,
)

ATLAS_FREE_LIMIT_BYTES = 512 * 1024 * 1024
DEFAULT_OUT_DIR = PROJECT_ROOT / "data" / "backups"
BACKUP_BATCH_SIZE = 100
BACKUP_MAX_ATTEMPTS = 4


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip("._") or "collection"
    return f"{cleaned}.jsonl"


def collect_db_stats(db) -> dict:
    try:
        raw = db.command("dbStats", scale=1)
    except Exception as exc:
        return {"available": False, "error": type(exc).__name__}

    def _as_int(key: str) -> int:
        try:
            return int(raw.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    data_size = _as_int("dataSize")
    storage_size = _as_int("storageSize")
    index_size = _as_int("indexSize")
    disk_used = (storage_size if storage_size > 0 else data_size) + index_size
    return {
        "available": True,
        "objects": _as_int("objects"),
        "collections": _as_int("collections"),
        "indexes": _as_int("indexes"),
        "dataSizeBytes": data_size,
        "storageSizeBytes": storage_size,
        "indexSizeBytes": index_size,
        "diskUsedBytes": disk_used,
    }


def storage_budget(stats: dict) -> dict:
    if not stats.get("available"):
        return {
            "atlasFreeLimitBytes": ATLAS_FREE_LIMIT_BYTES,
            "usedBytes": None,
            "usedMB": None,
            "percentUsed": None,
        }
    used = int(stats.get("diskUsedBytes") or 0)
    return {
        "atlasFreeLimitBytes": ATLAS_FREE_LIMIT_BYTES,
        "usedBytes": used,
        "usedMB": round(used / (1024 * 1024), 3),
        "percentUsed": round((used / ATLAS_FREE_LIMIT_BYTES) * 100, 3),
    }


def _unique_batch_dir(base_dir: Path, database: str, timestamp: datetime) -> Path:
    stem = f"{database}-{timestamp.strftime('%Y%m%d-%H%M%S')}"
    candidate = base_dir / stem
    suffix = 1
    while candidate.exists():
        candidate = base_dir / f"{stem}-{suffix}"
        suffix += 1
    return candidate


def _export_collection(collection, file_path: Path) -> int:
    """Write one collection as JSONL in small cursor batches.

    Transient Atlas/network failures restart that collection's file; a
    permanent failure raises immediately so the caller can remove the
    incomplete temporary backup directory.
    """
    last_error: Exception | None = None
    for attempt in range(BACKUP_MAX_ATTEMPTS):
        count = 0
        try:
            with file_path.open("w", encoding="utf-8", newline="\n") as handle:
                cursor = collection.find({}, batch_size=BACKUP_BATCH_SIZE)
                for document in cursor:
                    handle.write(dumps(document, ensure_ascii=False) + "\n")
                    count += 1
            return count
        except Exception as exc:
            last_error = exc
            try:
                file_path.unlink(missing_ok=True)
            except OSError:
                pass
            if not is_transient_error(exc) or attempt == BACKUP_MAX_ATTEMPTS - 1:
                raise
            time.sleep(transient_retry_delay(exc, attempt))
    if last_error is not None:
        raise last_error
    return 0


def backup_database(db, out_dir: Path, *, now: datetime | None = None) -> dict:
    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc)

    base_dir = Path(out_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    # Write to a hidden sibling first and rename only after every collection
    # and the manifest are complete, so a failed run never looks like a
    # finished backup folder.
    temp_dir = Path(tempfile.mkdtemp(prefix=".incomplete-backup-", dir=base_dir))
    try:
        stats = collect_db_stats(db)
        collections = {}
        used_filenames = set()
        total_bytes = 0
        total_documents = 0

        for collection_name in sorted(db.list_collection_names()):
            if collection_name.startswith("system."):
                continue
            filename = _safe_filename(collection_name)
            if filename in used_filenames:
                stem = filename[:-6]
                index = 1
                while f"{stem}-{index}.jsonl" in used_filenames:
                    index += 1
                filename = f"{stem}-{index}.jsonl"
            used_filenames.add(filename)

            file_path = temp_dir / filename
            count = _export_collection(db[collection_name], file_path)
            file_bytes = file_path.stat().st_size
            total_bytes += file_bytes
            total_documents += count
            collections[collection_name] = {
                "file": filename,
                "documents": count,
                "bytes": file_bytes,
            }

        manifest = {
            "formatVersion": 1,
            "exportedAt": timestamp.isoformat().replace("+00:00", "Z"),
            "database": db.name,
            "format": "MongoDB Extended JSON Lines (one document per line)",
            "collections": collections,
            "totalDocuments": total_documents,
            "backupBytes": total_bytes,
            "dbStats": stats,
            "storageBudget": storage_budget(stats),
        }
        (temp_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        batch_dir = _unique_batch_dir(base_dir, db.name, timestamp)
        temp_dir.rename(batch_dir)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    manifest_path = batch_dir / "manifest.json"
    return {
        "batchDir": str(batch_dir),
        "manifestPath": str(manifest_path),
        "manifest": manifest,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export the CSS Rehbar MongoDB database to data/backups/ and report 512 MB free-tier usage."
    )
    parser.add_argument(
        "--out-dir",
        default=str(DEFAULT_OUT_DIR),
        help=f"Backup output directory (default: {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--size-only",
        action="store_true",
        help="Only print database size against the 512 MB Atlas free limit.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()

    try:
        db = get_client()[settings.mongodb_db_name]
        if args.size_only:
            stats = collect_db_stats(db)
            payload = {
                "database": db.name,
                "dbStats": stats,
                "storageBudget": storage_budget(stats),
            }
        else:
            result = backup_database(db, Path(args.out_dir))
            payload = {
                "database": db.name,
                "batchDir": result["batchDir"],
                "manifest": result["manifest"],
            }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        if is_network_error(exc):
            print(friendly_network_error(exc), file=sys.stderr)
            return 1
        raise
    finally:
        close_client()


if __name__ == "__main__":
    raise SystemExit(main())
