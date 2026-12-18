import logging
import re
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.auth.types import TokenIdentity
from app.errors import AppError

logger = logging.getLogger(__name__)

ALLOWED_ROLES = ("student", "admin")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    attemptYear: str | None = None
    dailyHours: str | None = None

    @field_validator("attemptYear")
    @classmethod
    def validate_attempt_year(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not re.fullmatch(r"\d{4}", cleaned):
            raise ValueError("attemptYear must be a 4-digit year.")
        year = int(cleaned)
        if year < 2024 or year > 2100:
            raise ValueError("attemptYear must be between 2024 and 2100.")
        return cleaned

    @field_validator("dailyHours")
    @classmethod
    def validate_daily_hours(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not re.fullmatch(r"\d{1,2}", cleaned):
            raise ValueError("dailyHours must be a whole number between 1 and 16.")
        hours = int(cleaned)
        if hours < 1 or hours > 16:
            raise ValueError("dailyHours must be between 1 and 16.")
        return str(hours)


def ensure_user(db, identity: TokenIdentity) -> dict:
    now = utc_now()
    update = {
        "$setOnInsert": {
            "_id": identity.uid,
            "uid": identity.uid,
            "role": "student",
            "createdAt": now,
            "settings": {},
        },
        "$set": {
            "email": identity.email,
            "name": identity.name,
            "emailVerified": bool(identity.email_verified),
            "updatedAt": now,
        },
    }
    try:
        user = db.users.find_one_and_update(
            {"_id": identity.uid},
            update,
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        raise AppError(
            409,
            "ACCOUNT_CONFLICT",
            "An account with this email already exists. Please contact support.",
        )
    except PyMongoError:
        logger.exception("Failed to load or create MongoDB user")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    if user is None:
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return user


def _iso_timestamp(value) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.isoformat().replace("+00:00", "Z")
    if value:
        return str(value)
    return None


def serialize_user(user: dict) -> dict:
    raw_settings = user.get("settings") if isinstance(user.get("settings"), dict) else {}
    settings = {}
    for key in ("attemptYear", "dailyHours"):
        value = raw_settings.get(key)
        if isinstance(value, str) and value:
            settings[key] = value

    role = user.get("role")
    if role not in ALLOWED_ROLES:
        role = "student"

    return {
        "uid": user.get("uid") or user.get("_id"),
        "name": user.get("name") or "",
        "email": user.get("email") or "",
        "role": role,
        "emailVerified": bool(user.get("emailVerified")),
        "createdAt": _iso_timestamp(user.get("createdAt")),
        "settings": settings,
    }


def update_user_settings(db, uid: str, payload: SettingsUpdate) -> dict:
    updates = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    try:
        if not updates:
            user = db.users.find_one({"_id": uid})
            if user is None:
                raise AppError(404, "PROFILE_NOT_FOUND", "Your profile could not be found.")
            return user

        set_fields = {f"settings.{key}": value for key, value in updates.items()}
        set_fields["updatedAt"] = utc_now()
        user = db.users.find_one_and_update(
            {"_id": uid},
            {"$set": set_fields},
            return_document=ReturnDocument.AFTER,
        )
    except AppError:
        raise
    except PyMongoError:
        logger.exception("Failed to update user settings")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    if user is None:
        raise AppError(404, "PROFILE_NOT_FOUND", "Your profile could not be found.")
    return user
