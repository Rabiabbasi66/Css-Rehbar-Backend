import hashlib
import logging
import os
import re
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, StrictInt, field_validator

from app.data.subjects import find_subject_by_title
from app.errors import AppError
from app.services.file_storage import FileStorage, FileStorageError

logger = logging.getLogger(__name__)

PAST_PAPERS_COLLECTION = "past_papers"
MCQS_COLLECTION = "admin_mcqs"
YEAR_PATTERN = re.compile(r"^\d{4}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value) -> str | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return None


def _validation_error(message: str, field: str) -> AppError:
    return AppError(
        422,
        "VALIDATION_ERROR",
        message,
        {"fields": [{"field": field, "message": message}]},
    )


def _canonical_subject(value: str, field: str = "subject") -> dict:
    subject = find_subject_by_title(value)
    if subject is None:
        raise _validation_error("Choose a valid FPSC subject.", field)
    return subject


def _canonical_year(value) -> int:
    text = str(value).strip() if value is not None else ""
    if not YEAR_PATTERN.match(text):
        raise _validation_error("Year must be a 4-digit year.", "year")
    year = int(text)
    if year < 2000 or year > 2100:
        raise _validation_error("Year must be between 2000 and 2100.", "year")
    return year


def _clean_text(value, field: str, label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise _validation_error(f"{label} is required.", field)
    cleaned = value.strip()
    if not cleaned:
        raise _validation_error(f"{label} is required.", field)
    if len(cleaned) > max_length:
        raise _validation_error(f"{label} must be at most {max_length} characters.", field)
    return cleaned


class McqCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str
    year: str | int
    prompt: str
    options: list[str]
    correctIndex: StrictInt

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        return _canonical_subject(value)["title"]

    @field_validator("year", mode="before")
    @classmethod
    def validate_year(cls, value) -> str:
        return str(_canonical_year(value))

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        return _clean_text(value, "prompt", "Question prompt", 1000)

    @field_validator("options")
    @classmethod
    def validate_options(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list) or len(value) != 4:
            raise _validation_error("Exactly four options are required.", "options")
        cleaned = []
        for index, option in enumerate(value):
            if not isinstance(option, str) or not option.strip():
                raise _validation_error(f"Option {index + 1} must not be empty.", "options")
            if len(option.strip()) > 500:
                raise _validation_error(
                    f"Option {index + 1} must be at most 500 characters.", "options"
                )
            cleaned.append(option.strip())
        if len({option.lower() for option in cleaned}) != 4:
            raise _validation_error("Options must be unique.", "options")
        return cleaned

    @field_validator("correctIndex")
    @classmethod
    def validate_correct_index(cls, value: int) -> int:
        if value < 0 or value > 3:
            raise _validation_error("Correct option index must be between 0 and 3.", "correctIndex")
        return value


class McqDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str

    @field_validator("decision")
    @classmethod
    def validate_decision(cls, value: str) -> str:
        cleaned = (value or "").strip().lower()
        if cleaned not in ("approved", "rejected"):
            raise _validation_error("Decision must be 'approved' or 'rejected'.", "decision")
        return cleaned


def serialize_past_paper(document: dict) -> dict:
    paper_id = str(document.get("_id") or document.get("id") or "")
    return {
        "id": paper_id,
        "subject": document.get("subject") or "",
        "year": document.get("year"),
        "paperCode": document.get("paperCode") or "",
        "title": document.get("title") or "",
        "fileName": document.get("fileName") or "",
        "fileSize": document.get("fileSize") or 0,
        "source": document.get("source") or "upload",
        "uploadedAt": _iso(document.get("uploadedAt")),
        "pdfUrl": f"/api/past-papers/{paper_id}/file",
    }


def serialize_mcq(document: dict) -> dict:
    return {
        "id": str(document.get("_id") or ""),
        "subject": document.get("subject") or "",
        "year": str(document.get("year")),
        "prompt": document.get("prompt") or "",
        "options": list(document.get("options") or []),
        "correctIndex": document.get("correctIndex"),
        "status": document.get("status") or "pending",
        "createdAt": _iso(document.get("createdAt")),
        "reviewedAt": _iso(document.get("reviewedAt")),
    }


def _validate_pdf_upload(
    *,
    file_name: str,
    content_type: str,
    data: bytes,
    title: str,
    subject: str,
    year: str,
    max_pdf_bytes: int,
) -> tuple[str, str, int, dict]:
    safe_name = os.path.basename((file_name or "").replace("\\", "/")).strip()
    if not safe_name or len(safe_name) > 255 or not safe_name.lower().endswith(".pdf"):
        raise AppError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Only PDF files are accepted. Please upload a .pdf file.",
        )
    mime = (content_type or "").split(";")[0].strip().lower()
    if mime not in ("application/pdf", "application/octet-stream", ""):
        raise AppError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Only PDF files are accepted. Please upload a .pdf file.",
        )

    clean_title = _clean_text(title, "title", "Paper title", 200)
    subject_record = _canonical_subject(subject)
    clean_year = _canonical_year(year)

    if len(data) == 0:
        raise AppError(400, "EMPTY_FILE", "The selected PDF file is empty.")
    if len(data) > max_pdf_bytes:
        max_mb = max_pdf_bytes / (1024 * 1024)
        label = f"{max_mb:g} MB"
        raise AppError(
            413,
            "PAYLOAD_TOO_LARGE",
            f"PDF is too large. Maximum allowed size is {label}.",
        )
    if not data.startswith(b"%PDF"):
        raise AppError(
            400,
            "INVALID_PDF",
            "The selected file is not a valid PDF.",
        )
    return safe_name, clean_title, clean_year, subject_record


def list_past_papers(db, subject: str = "All", year: str = "All") -> list[dict]:
    query: dict = {}
    if subject and subject.strip() and subject.strip().lower() != "all":
        record = find_subject_by_title(subject)
        if record is None:
            return []
        query["subject"] = record["title"]
    if year and str(year).strip() and str(year).strip().lower() != "all":
        raw_year = str(year).strip()
        if not YEAR_PATTERN.match(raw_year):
            return []
        query["year"] = int(raw_year)
    try:
        documents = list(
            db[PAST_PAPERS_COLLECTION].find(query).sort([("uploadedAt", -1), ("_id", 1)])
        )
    except Exception:
        logger.exception("Failed to load past papers")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    from app.services.past_questions import question_counts_by_paper

    counts = question_counts_by_paper(db)
    papers = []
    for document in documents:
        serialized = serialize_past_paper(document)
        serialized["questionCount"] = counts.get(serialized["id"], 0)
        papers.append(serialized)
    return papers


def get_past_paper_document(db, paper_id: str) -> dict:
    paper_id = (paper_id or "").strip()
    if not paper_id or len(paper_id) > 128:
        raise AppError(404, "PAST_PAPER_NOT_FOUND", "The requested past paper was not found.")
    try:
        document = db[PAST_PAPERS_COLLECTION].find_one({"_id": paper_id})
    except Exception:
        logger.exception("Failed to load past paper metadata")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    if not document:
        raise AppError(404, "PAST_PAPER_NOT_FOUND", "The requested past paper was not found.")
    return document


def read_past_paper_file(db, storage: FileStorage, paper_id: str) -> tuple[bytes, dict]:
    document = get_past_paper_document(db, paper_id)
    storage_key = document.get("storageKey")
    if not storage_key:
        raise AppError(404, "PAST_PAPER_FILE_NOT_FOUND", "The past paper PDF file was not found.")
    try:
        data = storage.read(storage_key)
    except FileStorageError:
        logger.exception("Failed to read stored past paper file")
        raise AppError(
            503,
            "STORAGE_UNAVAILABLE",
            "File storage is temporarily unavailable. Please try again.",
        )
    if data is None:
        raise AppError(404, "PAST_PAPER_FILE_NOT_FOUND", "The past paper PDF file was not found.")
    return data, document


def create_past_paper(
    db,
    storage: FileStorage,
    *,
    file_name: str,
    content_type: str,
    data: bytes,
    title: str,
    subject: str,
    year: str,
    uploaded_by: str,
    max_pdf_bytes: int,
) -> dict:
    safe_name, clean_title, clean_year, subject_record = _validate_pdf_upload(
        file_name=file_name,
        content_type=content_type,
        data=data,
        title=title,
        subject=subject,
        year=year,
        max_pdf_bytes=max_pdf_bytes,
    )
    paper_id = f"pp-{uuid4().hex}"
    storage_key = f"{paper_id}.pdf"
    now = _utcnow()
    document = {
        "_id": paper_id,
        "id": paper_id,
        "fileName": safe_name,
        "title": clean_title,
        "subject": subject_record["title"],
        "year": clean_year,
        "paperCode": subject_record["code"],
        "fileSize": len(data),
        "mimeType": "application/pdf",
        "source": "upload",
        "sha256": hashlib.sha256(data).hexdigest(),
        "storageKey": storage_key,
        "uploadedAt": now,
        "uploadedBy": uploaded_by,
    }

    try:
        storage.save(storage_key, data)
    except FileStorageError:
        logger.exception("Failed to store past paper PDF")
        raise AppError(
            503,
            "STORAGE_UNAVAILABLE",
            "File storage is temporarily unavailable. Please try again.",
        )

    try:
        db[PAST_PAPERS_COLLECTION].insert_one(document)
    except Exception:
        logger.exception("Failed to save past paper metadata; cleaning up stored PDF")
        try:
            storage.delete(storage_key)
        except FileStorageError:
            logger.exception("Could not clean up stored PDF after metadata failure")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )

    return serialize_past_paper(document)


def find_past_paper_by_sha256(db, sha256: str) -> dict | None:
    digest = (sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    try:
        return db[PAST_PAPERS_COLLECTION].find_one({"sha256": digest})
    except Exception:
        logger.exception("Failed to look up past paper by sha256")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )


def import_past_paper(
    db,
    storage: FileStorage,
    *,
    file_name: str,
    data: bytes,
    title: str,
    subject: str,
    year: str,
    source_url: str,
    provenance: str = "official",
    max_pdf_bytes: int,
) -> dict:
    """Idempotent FPSC import path: same validation/storage as admin upload,
    but tagged with official provenance instead of an uploader."""
    safe_name, clean_title, clean_year, subject_record = _validate_pdf_upload(
        file_name=file_name,
        content_type="application/pdf",
        data=data,
        title=title,
        subject=subject,
        year=year,
        max_pdf_bytes=max_pdf_bytes,
    )
    sha256 = hashlib.sha256(data).hexdigest()
    existing = find_past_paper_by_sha256(db, sha256)
    if existing:
        return serialize_past_paper(existing)

    paper_id = f"pp-{uuid4().hex}"
    storage_key = f"{paper_id}.pdf"
    now = _utcnow()
    document = {
        "_id": paper_id,
        "id": paper_id,
        "fileName": safe_name,
        "title": clean_title,
        "subject": subject_record["title"],
        "year": clean_year,
        "paperCode": subject_record["code"],
        "fileSize": len(data),
        "mimeType": "application/pdf",
        "source": "fpsc.gov.pk",
        "provenance": provenance,
        "sourceUrl": (source_url or "").strip()[:1000],
        "sha256": sha256,
        "storageKey": storage_key,
        "uploadedAt": now,
        "uploadedBy": "fpsc-import",
    }

    try:
        storage.save(storage_key, data)
    except FileStorageError:
        logger.exception("Failed to store imported past paper PDF")
        raise AppError(
            503,
            "STORAGE_UNAVAILABLE",
            "File storage is temporarily unavailable. Please try again.",
        )

    try:
        db[PAST_PAPERS_COLLECTION].insert_one(document)
    except Exception:
        logger.exception("Failed to save imported past paper metadata; cleaning up stored PDF")
        try:
            storage.delete(storage_key)
        except FileStorageError:
            logger.exception("Could not clean up stored PDF after metadata failure")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )

    return serialize_past_paper(document)


def list_all_mcqs(db) -> list[dict]:
    try:
        documents = list(
            db[MCQS_COLLECTION].find({}).sort([("createdAt", -1), ("_id", 1)])
        )
    except Exception:
        logger.exception("Failed to load MCQs")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return [serialize_mcq(document) for document in documents]


def list_pending_mcqs(db) -> list[dict]:
    try:
        documents = list(
            db[MCQS_COLLECTION].find({"status": "pending"}).sort(
                [("createdAt", -1), ("_id", 1)]
            )
        )
    except Exception:
        logger.exception("Failed to load pending MCQs")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return [serialize_mcq(document) for document in documents]


def list_approved_mcqs(db) -> list[dict]:
    try:
        documents = list(
            db[MCQS_COLLECTION].find(
                # Defence in depth: questions explicitly marked as having no
                # answer (e.g. unkeyed past-paper MCQs) must never enter a
                # mock or Grand test, even if their status is "approved".
                {"status": "approved", "answerStatus": {"$ne": "no_answer"}}
            ).sort(
                [("createdAt", 1), ("_id", 1)]
            )
        )
    except Exception:
        logger.exception("Failed to load approved MCQs")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return [serialize_mcq(document) for document in documents]


def admin_content(db) -> dict:
    try:
        pdfs = list(
            db[PAST_PAPERS_COLLECTION].find({}).sort([("uploadedAt", -1), ("_id", 1)])
        )
    except Exception:
        logger.exception("Failed to load admin past papers")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return {
        "pdfs": [serialize_past_paper(document) for document in pdfs],
        "mcqs": list_all_mcqs(db),
    }


def create_mcq(db, payload: McqCreate, created_by: str) -> dict:
    mcq_id = f"mcq-{uuid4().hex}"
    now = _utcnow()
    document = {
        "_id": mcq_id,
        "id": mcq_id,
        "subject": payload.subject,
        "year": int(payload.year),
        "prompt": payload.prompt,
        "options": payload.options,
        "correctIndex": payload.correctIndex,
        "status": "pending",
        "createdAt": now,
        "updatedAt": now,
        "createdBy": created_by,
    }
    try:
        db[MCQS_COLLECTION].insert_one(document)
    except Exception:
        logger.exception("Failed to create MCQ")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    return serialize_mcq(document)


def review_mcq(db, mcq_id: str, decision: str, reviewed_by: str) -> dict:
    mcq_id = (mcq_id or "").strip()
    if not mcq_id or len(mcq_id) > 128:
        raise AppError(404, "MCQ_NOT_FOUND", "The requested MCQ was not found.")
    now = _utcnow()
    try:
        result = db[MCQS_COLLECTION].find_one_and_update(
            {"_id": mcq_id},
            {
                "$set": {
                    "status": decision,
                    "reviewedAt": now,
                    "updatedAt": now,
                    "reviewedBy": reviewed_by,
                }
            },
            return_document=True,
        )
    except Exception:
        logger.exception("Failed to review MCQ")
        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    if not result:
        raise AppError(404, "MCQ_NOT_FOUND", "The requested MCQ was not found.")
    return serialize_mcq(result)
