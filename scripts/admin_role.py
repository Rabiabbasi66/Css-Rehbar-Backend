import argparse
import getpass
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import get_database  # noqa: E402

VALID_ROLES = ("student", "admin")
AUDIT_COLLECTION = "role_audit_log"


def normalize_email(value: str) -> str:
    email = (value or "").strip().lower()
    if not email or "@" not in email or " " in email or email.startswith("@") or email.endswith("@"):
        raise ValueError("Enter a valid email address.")
    return email


def change_user_role(
    db,
    email: str,
    role: str,
    *,
    actor: str | None = None,
    reason: str = "",
    now: datetime | None = None,
) -> dict:
    if role not in VALID_ROLES:
        raise ValueError("Role must be either 'student' or 'admin'.")

    normalized_email = normalize_email(email)
    timestamp = now or datetime.now(timezone.utc)
    actor_name = (actor or getpass.getuser() or "cli").strip()

    user = db.users.find_one({"email": normalized_email})
    if user is None:
        raise LookupError(
            f"No user found with email {normalized_email}. "
            "The user must sign in to the app once before their role can be changed."
        )

    previous_role = user.get("role") or "student"
    uid = user.get("_id") or user.get("uid")
    action = "promote" if role == "admin" else "demote"

    if previous_role == role:
        return {
            "changed": False,
            "action": action,
            "uid": uid,
            "email": normalized_email,
            "previousRole": previous_role,
            "role": role,
            "auditId": None,
        }

    result = db.users.update_one(
        {"_id": uid, "role": previous_role},
        {"$set": {"role": role, "roleUpdatedAt": timestamp, "updatedAt": timestamp}},
    )
    if result.modified_count != 1:
        raise RuntimeError("The user's role changed while updating. Please try again.")

    audit_entry = {
        "action": action,
        "uid": uid,
        "email": normalized_email,
        "previousRole": previous_role,
        "newRole": role,
        "actor": actor_name,
        "reason": (reason or "").strip(),
        "createdAt": timestamp,
    }
    inserted = db[AUDIT_COLLECTION].insert_one(audit_entry)

    return {
        "changed": True,
        "action": action,
        "uid": uid,
        "email": normalized_email,
        "previousRole": previous_role,
        "role": role,
        "actor": actor_name,
        "reason": audit_entry["reason"],
        "auditId": str(inserted.inserted_id),
        "changedAt": timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Promote or demote a CSS Rehbar user by email. Server-side CLI only."
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    for action in ("promote", "demote"):
        command = subparsers.add_parser(action, help=f"{action.capitalize()} a user by email")
        command.add_argument("--email", required=True, help="User email address")
        command.add_argument("--reason", default="", help="Optional reason for the audit log")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    role = "admin" if args.action == "promote" else "student"
    try:
        db = get_database()
        result = change_user_role(db, args.email, role, reason=args.reason)
    except (ValueError, LookupError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception:
        print(
            "Error: could not update the role. Check the backend environment and database connection.",
            file=sys.stderr,
        )
        return 1

    if not result["changed"]:
        print(f"No change: {result['email']} already has role {result['role']}.")
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
