import json
from datetime import datetime, timezone
from pathlib import Path

import mongomock
from bson import Binary
from bson.json_util import loads

from scripts.backup_data import backup_database


def test_backup_exports_extended_json_lines_and_manifest(tmp_path) -> None:
    db = mongomock.MongoClient().css_rehbar_backup_test
    created_at = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
    pdf_bytes = b"%PDF-1.4\nbackup-test\n%%EOF\n"
    db.users.insert_one(
        {
            "_id": "uid-1",
            "email": "owner@example.com",
            "createdAt": created_at,
            "avatar": Binary(pdf_bytes),
        }
    )
    db.past_papers.insert_many(
        [
            {"_id": "pp-1", "subject": "Pakistan Affairs", "year": 2024},
            {"_id": "pp-2", "subject": "Current Affairs", "year": 2025},
        ]
    )

    result = backup_database(
        db,
        tmp_path,
        now=datetime(2026, 12, 19, 10, 30, 0, tzinfo=timezone.utc),
    )

    batch_dir = Path(result["batchDir"])
    assert batch_dir.name == "css_rehbar_backup_test-20261219-103000"
    assert batch_dir.is_dir()
    manifest_path = batch_dir / "manifest.json"
    assert manifest_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["database"] == "css_rehbar_backup_test"
    assert manifest["totalDocuments"] == 3
    assert manifest["collections"]["users"]["documents"] == 1
    assert manifest["collections"]["past_papers"]["documents"] == 2
    assert manifest["storageBudget"]["atlasFreeLimitBytes"] == 512 * 1024 * 1024

    user_lines = (batch_dir / manifest["collections"]["users"]["file"]).read_text(
        encoding="utf-8"
    ).splitlines()
    assert len(user_lines) == 1
    restored_user = loads(user_lines[0])
    assert restored_user["_id"] == "uid-1"
    assert restored_user["email"] == "owner@example.com"
    assert restored_user["createdAt"].replace(tzinfo=timezone.utc) == created_at
    assert bytes(restored_user["avatar"]) == pdf_bytes

    paper_lines = (batch_dir / manifest["collections"]["past_papers"]["file"]).read_text(
        encoding="utf-8"
    ).splitlines()
    assert sorted(loads(line)["_id"] for line in paper_lines) == ["pp-1", "pp-2"]


def test_backup_uses_unique_directory_for_same_timestamp(tmp_path) -> None:
    db = mongomock.MongoClient().css_rehbar_backup_test
    db.users.insert_one({"_id": "uid-1", "email": "owner@example.com"})
    now = datetime(2026, 12, 19, 10, 30, 0, tzinfo=timezone.utc)

    first = backup_database(db, tmp_path, now=now)
    second = backup_database(db, tmp_path, now=now)

    assert Path(first["batchDir"]).name == "css_rehbar_backup_test-20261219-103000"
    assert Path(second["batchDir"]).name == "css_rehbar_backup_test-20261219-103000-1"
    assert Path(first["batchDir"]) != Path(second["batchDir"])
