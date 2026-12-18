import hashlib
import logging
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ReturnDocument

from app.errors import AppError

logger = logging.getLogger(__name__)

MAX_MISTAKES_PER_USER = 500
MAX_BOOKMARKS_PER_USER = 500


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_timestamp(value) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.isoformat().replace("+00:00", "Z")
    if value:
        return str(value)
    return None


def _doc_id(uid: str, key: str) -> str:
    return hashlib.sha256(f"{uid}\x00{key}".encode("utf-8")).hexdigest()


def _clean_text(value: str, field_name: str, max_length: int) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters.")
    return cleaned


def _clean_id(value: str, field_name: str) -> str:
    cleaned = _clean_text(value, field_name, 100)
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must not contain spaces.")
    return cleaned


class MistakeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questionId: str
    sourceLabel: str
    prompt: str
    chosenOption: str
    correctOption: str
    explanation: str

    @field_validator("questionId")
    @classmethod
    def validate_question_id(cls, value: str) -> str:
        return _clean_id(value, "questionId")

    @field_validator("sourceLabel")
    @classmethod
    def validate_source_label(cls, value: str) -> str:
        return _clean_text(value, "sourceLabel", 200)

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        return _clean_text(value, "prompt", 1000)

    @field_validator("chosenOption")
    @classmethod
    def validate_chosen_option(cls, value: str) -> str:
        return _clean_text(value, "chosenOption", 300)

    @field_validator("correctOption")
    @classmethod
    def validate_correct_option(cls, value: str) -> str:
        return _clean_text(value, "correctOption", 300)

    @field_validator("explanation")
    @classmethod
    def validate_explanation(cls, value: str) -> str:
        return _clean_text(value, "explanation", 1200)


BookmarkType = Literal["Lesson", "Past Paper", "Current Affairs"]


class BookmarkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    itemId: str
    type: BookmarkType
    title: str
    subtitle: str = Field(default="")

    @field_validator("itemId")
    @classmethod
    def validate_item_id(cls, value: str) -> str:
        return _clean_id(value, "itemId")

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_text(value, "title", 200)

    @field_validator("subtitle")
    @classmethod
    def validate_subtitle(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if len(cleaned) > 300:
            raise ValueError("subtitle must be at most 300 characters.")
        return cleaned


def _db_error() -> AppError:
    return AppError(
        503,
        "DATABASE_UNAVAILABLE",
        "The database is temporarily unavailable. Please try again.",
    )


def serialize_mistake(doc: dict) -> dict:
    return {
        "id": str(doc.get("_id") or ""),
        "questionId": doc.get("questionId") or "",
        "sourceLabel": doc.get("sourceLabel") or "",
        "prompt": doc.get("prompt") or "",
        "chosenOption": doc.get("chosenOption") or "",
        "correctOption": doc.get("correctOption") or "",
        "explanation": doc.get("explanation") or "",
        "recordedAt": iso_timestamp(doc.get("recordedAt")),
    }


def serialize_bookmark(doc: dict) -> dict:
    item_id = doc.get("itemId") or ""
    return {
        "id": item_id,
        "itemId": item_id,
        "type": doc.get("type") or "",
        "title": doc.get("title") or "",
        "subtitle": doc.get("subtitle") or "",
        "savedAt": iso_timestamp(doc.get("savedAt")),
    }


def _prune(db, collection, uid: str, keep_ids: list[str]) -> None:
    collection.delete_many({"uid": uid, "_id": {"$nin": keep_ids}})


def list_mistakes(db, uid: str) -> list[dict]:
    try:
        documents = (
            db.mistakes.find({"uid": uid})
            .sort([("recordedAt", -1), ("_id", 1)])
            .limit(MAX_MISTAKES_PER_USER)
        )
        return [serialize_mistake(doc) for doc in documents]
    except Exception:
        logger.exception("Failed to list mistakes")
        raise _db_error()


def upsert_mistake(db, uid: str, payload: MistakeCreate) -> list[dict]:
    doc_id = _doc_id(uid, payload.questionId)
    now = utc_now()
    data = payload.model_dump()
    try:
        db.mistakes.find_one_and_update(
            {"_id": doc_id},
            {
                "$set": {
                    "uid": uid,
                    **data,
                    "recordedAt": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        keep = [
            doc["_id"]
            for doc in db.mistakes.find({"uid": uid})
            .sort([("recordedAt", -1), ("_id", 1)])
            .limit(MAX_MISTAKES_PER_USER)
        ]
        _prune(db, db.mistakes, uid, keep)
    except Exception:
        logger.exception("Failed to save mistake")
        raise _db_error()
    return list_mistakes(db, uid)


def delete_mistake(db, uid: str, mistake_id: str) -> list[dict]:
    if not isinstance(mistake_id, str) or not mistake_id or len(mistake_id) > 128:
        raise AppError(404, "MISTAKE_NOT_FOUND", "That mistake entry could not be found.")
    try:
        result = db.mistakes.delete_one({"_id": mistake_id, "uid": uid})
    except Exception:
        logger.exception("Failed to delete mistake")
        raise _db_error()
    if result.deleted_count == 0:
        raise AppError(404, "MISTAKE_NOT_FOUND", "That mistake entry could not be found.")
    return list_mistakes(db, uid)


def list_bookmarks(db, uid: str) -> list[dict]:
    try:
        documents = (
            db.bookmarks.find({"uid": uid})
            .sort([("savedAt", -1), ("_id", 1)])
            .limit(MAX_BOOKMARKS_PER_USER)
        )
        return [serialize_bookmark(doc) for doc in documents]
    except Exception:
        logger.exception("Failed to list bookmarks")
        raise _db_error()


def toggle_bookmark(db, uid: str, payload: BookmarkCreate) -> tuple[bool, list[dict]]:
    doc_id = _doc_id(uid, payload.itemId)
    try:
        existing = db.bookmarks.find_one({"_id": doc_id, "uid": uid})
        if existing is not None:
            db.bookmarks.delete_one({"_id": doc_id, "uid": uid})
            return False, list_bookmarks(db, uid)

        db.bookmarks.find_one_and_update(
            {"_id": doc_id},
            {
                "$set": {
                    "uid": uid,
                    "itemId": payload.itemId,
                    "type": payload.type,
                    "title": payload.title,
                    "subtitle": payload.subtitle,
                    "savedAt": utc_now(),
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        keep = [
            doc["_id"]
            for doc in db.bookmarks.find({"uid": uid})
            .sort([("savedAt", -1), ("_id", 1)])
            .limit(MAX_BOOKMARKS_PER_USER)
        ]
        _prune(db, db.bookmarks, uid, keep)
    except Exception:
        logger.exception("Failed to toggle bookmark")
        raise _db_error()
    return True, list_bookmarks(db, uid)


def delete_bookmark(db, uid: str, item_id: str) -> list[dict]:
    if not isinstance(item_id, str) or not item_id or len(item_id) > 100:
        raise AppError(404, "BOOKMARK_NOT_FOUND", "That bookmark could not be found.")
    doc_id = _doc_id(uid, item_id)
    try:
        result = db.bookmarks.delete_one({"_id": doc_id, "uid": uid})
    except Exception:
        logger.exception("Failed to delete bookmark")
        raise _db_error()
    if result.deleted_count == 0:
        raise AppError(404, "BOOKMARK_NOT_FOUND", "That bookmark could not be found.")
    return list_bookmarks(db, uid)
