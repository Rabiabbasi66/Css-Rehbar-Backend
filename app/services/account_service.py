import logging

from firebase_admin import auth as firebase_auth

from app.errors import AppError
from app.services.firebase_auth import ensure_firebase_app

logger = logging.getLogger(__name__)

# Every collection that stores per-user data. Add new user-owned collections here.
USER_OWNED_COLLECTIONS = (
    ("users", "_id"),
    ("study_plans", "uid"),
    ("mistakes", "uid"),
    ("bookmarks", "uid"),
    ("exam_attempts", "uid"),
    ("ai_messages", "uid"),
    ("weak_areas", "uid"),
)


def delete_mongo_user_data(db, uid: str) -> None:
    for collection_name, key in USER_OWNED_COLLECTIONS:
        db[collection_name].delete_many({key: uid})


def delete_firebase_user(uid: str) -> str:
    ensure_firebase_app()
    try:
        firebase_auth.delete_user(uid)
        return "deleted"
    except firebase_auth.UserNotFoundError:
        return "already_deleted"


def delete_account(db, uid: str) -> dict:
    try:
        delete_mongo_user_data(db, uid)
    except Exception:
        logger.exception("MongoDB account deletion failed for uid=%s", uid)
        raise AppError(
            503,
            "ACCOUNT_DELETION_INCOMPLETE",
            "We could not remove your saved data, so your sign-in account is still active. "
            "Please try again.",
            details={
                "retryable": True,
                "steps": {"mongodb": "failed", "firebase": "not_attempted"},
            },
        )

    try:
        firebase_status = delete_firebase_user(uid)
    except Exception:
        logger.exception("Firebase account deletion failed for uid=%s", uid)
        raise AppError(
            503,
            "ACCOUNT_DELETION_INCOMPLETE",
            "Your saved data was removed, but your sign-in account could not be deleted. "
            "Please retry to finish deleting your account.",
            details={
                "retryable": True,
                "steps": {"mongodb": "deleted", "firebase": "failed"},
            },
        )

    return {"firebase": firebase_status}
