import json
from datetime import datetime, timezone

import mongomock
import pytest

from scripts import admin_role


def seed_user(db, email="candidate@example.com", role="student"):
    created = datetime(2026, 1, 10, 8, 0, tzinfo=timezone.utc)
    db.users.insert_one(
        {
            "_id": "uid-role",
            "uid": "uid-role",
            "email": email,
            "name": "Role User",
            "role": role,
            "emailVerified": True,
            "createdAt": created,
            "settings": {},
        }
    )
    return created


def test_promote_by_email_updates_role_and_writes_audit_log() -> None:
    db = mongomock.MongoClient().css_rehbar_test
    original_created = seed_user(db)
    changed_at = datetime(2026, 12, 18, 12, 30, tzinfo=timezone.utc)

    result = admin_role.change_user_role(
        db,
        "  Candidate@Example.com ",
        "admin",
        actor="server-admin",
        reason="content team",
        now=changed_at,
    )

    assert result["changed"] is True
    assert result["action"] == "promote"
    assert result["email"] == "candidate@example.com"
    assert result["previousRole"] == "student"
    assert result["role"] == "admin"
    assert result["actor"] == "server-admin"
    assert result["auditId"]

    stored = db.users.find_one({"_id": "uid-role"})
    assert stored["role"] == "admin"
    assert stored["createdAt"].replace(tzinfo=timezone.utc) == original_created
    assert stored["roleUpdatedAt"].replace(tzinfo=timezone.utc) == changed_at

    logs = list(db[admin_role.AUDIT_COLLECTION].find({}))
    assert len(logs) == 1
    assert str(logs[0]["_id"]) == result["auditId"]
    assert logs[0]["action"] == "promote"
    assert logs[0]["email"] == "candidate@example.com"
    assert logs[0]["uid"] == "uid-role"
    assert logs[0]["previousRole"] == "student"
    assert logs[0]["newRole"] == "admin"
    assert logs[0]["actor"] == "server-admin"
    assert logs[0]["reason"] == "content team"
    assert logs[0]["createdAt"].replace(tzinfo=timezone.utc) == changed_at


def test_demote_by_email_updates_role_and_writes_audit_log() -> None:
    db = mongomock.MongoClient().css_rehbar_test
    seed_user(db, role="admin")
    changed_at = datetime(2026, 12, 18, 13, 0, tzinfo=timezone.utc)

    result = admin_role.change_user_role(
        db, "candidate@example.com", "student", actor="server-admin", reason="left team", now=changed_at
    )

    assert result["changed"] is True
    assert result["action"] == "demote"
    assert result["previousRole"] == "admin"
    assert result["role"] == "student"
    assert db.users.find_one({"_id": "uid-role"})["role"] == "student"

    logs = list(db[admin_role.AUDIT_COLLECTION].find({}))
    assert len(logs) == 1
    assert logs[0]["action"] == "demote"
    assert logs[0]["previousRole"] == "admin"
    assert logs[0]["newRole"] == "student"
    assert logs[0]["reason"] == "left team"


def test_noop_role_change_does_not_write_audit_log() -> None:
    db = mongomock.MongoClient().css_rehbar_test
    seed_user(db, role="admin")

    result = admin_role.change_user_role(db, "candidate@example.com", "admin")

    assert result["changed"] is False
    assert result["auditId"] is None
    assert db[admin_role.AUDIT_COLLECTION].count_documents({}) == 0


def test_unknown_email_is_rejected() -> None:
    db = mongomock.MongoClient().css_rehbar_test
    with pytest.raises(LookupError, match="must sign in"):
        admin_role.change_user_role(db, "missing@example.com", "admin")
    assert db[admin_role.AUDIT_COLLECTION].count_documents({}) == 0


def test_invalid_email_and_role_are_rejected() -> None:
    db = mongomock.MongoClient().css_rehbar_test
    seed_user(db)
    with pytest.raises(ValueError, match="valid email"):
        admin_role.change_user_role(db, "not-an-email", "admin")
    with pytest.raises(ValueError, match="either 'student' or 'admin'"):
        admin_role.change_user_role(db, "candidate@example.com", "superadmin")


def test_cli_promote_prints_change_and_errors_exit_cleanly(monkeypatch, capsys) -> None:
    db = mongomock.MongoClient().css_rehbar_test
    seed_user(db)
    monkeypatch.setattr(admin_role, "get_database", lambda: db)

    exit_code = admin_role.main(["promote", "--email", "candidate@example.com", "--reason", "cli test"])
    assert exit_code == 0
    printed = json.loads(capsys.readouterr().out.strip())
    assert printed["email"] == "candidate@example.com"
    assert printed["previousRole"] == "student"
    assert printed["role"] == "admin"
    assert db.users.find_one({"_id": "uid-role"})["role"] == "admin"

    exit_code = admin_role.main(["promote", "--email", "candidate@example.com"])
    assert exit_code == 0
    assert "No change" in capsys.readouterr().out

    exit_code = admin_role.main(["demote", "--email", "missing@example.com"])
    assert exit_code == 2
    captured = capsys.readouterr()
    assert "No user found" in captured.err
