import logging
import math
import random
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pymongo import ReturnDocument

from app.config import Settings
from app.data.subjects import (
    COMPULSORY_SUBJECTS,
    find_optional_subject,
    find_subject_by_title,
    validate_optional_selection,
)
from app.errors import AppError
from app.services.content_service import list_approved_mcqs

logger = logging.getLogger(__name__)

EXAM_ATTEMPTS_COLLECTION = "exam_attempts"
WEAK_AREAS_COLLECTION = "weak_areas"

MPT_SECTIONS = (
    {"id": "general-abilities", "name": "General Abilities", "count": 60},
    {"id": "english", "name": "English", "count": 50},
    {"id": "general-knowledge", "name": "General Knowledge", "count": 50},
    {"id": "islamic-studies", "name": "Islamic Studies", "count": 20},
    {"id": "urdu", "name": "Urdu", "count": 20},
)
MPT_TOTAL_QUESTIONS = sum(section["count"] for section in MPT_SECTIONS)

SECTION_TO_SUBJECT_IDS = {
    "general-abilities": ("general-science-ability",),
    "english": ("english-precis", "english-essay"),
    "general-knowledge": ("pakistan-affairs", "current-affairs"),
    "islamic-studies": ("islamic-studies",),
    "urdu": ("urdu-literature",),
}

GENERAL_ABILITIES_SUBJECTS = {
    "General Science & Ability",
    "Physics",
    "Chemistry",
    "Applied Mathematics",
    "Pure Mathematics",
    "Statistics",
    "Geology",
    "Computer Science",
    "Environmental Science",
    "Botany",
    "Zoology",
    "Agriculture & Forestry",
    "Gender Studies",
}
ENGLISH_SUBJECTS = {
    "English Essay",
    "English Precis & Composition",
    "English Literature",
}
ISLAMIC_SUBJECTS = {
    "Islamic Studies / Ethics",
    "Islamic History & Culture",
    "Muslim Law & Jurisprudence",
    "Arabic",
    "Persian",
}
URDU_SUBJECTS = {
    "Urdu Literature",
    "Punjabi",
    "Sindhi",
    "Pashto",
    "Balochi",
}

DEV_OVERRIDE_MODES = ("auto", "force-locked", "force-unlocked")
ARABIC_SCRIPT_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso_timestamp(value: Any) -> str | None:
    parsed = _as_utc(value)
    if parsed is None:
        return str(value) if value else None
    return parsed.isoformat().replace("+00:00", "Z")


def _clean_number(value: Any) -> int | float:
    number = round(float(value), 2)
    return int(number) if number.is_integer() else number


def _db_error() -> AppError:
    return AppError(
        503,
        "DATABASE_UNAVAILABLE",
        "The database is temporarily unavailable. Please try again.",
    )


def _attempt_not_found() -> AppError:
    return AppError(
        404,
        "ATTEMPT_NOT_FOUND",
        "This test attempt was not found. It may have been removed.",
    )


def mpt_section_for_subject(subject_title: str) -> str:
    title = (subject_title or "").strip()
    if title in ENGLISH_SUBJECTS:
        return "english"
    if title in GENERAL_ABILITIES_SUBJECTS:
        return "general-abilities"
    if title in ISLAMIC_SUBJECTS:
        return "islamic-studies"
    if title in URDU_SUBJECTS:
        return "urdu"
    return "general-knowledge"


def _contains_urdu_script(text: str) -> bool:
    return bool(text and ARABIC_SCRIPT_RE.search(text))


def _question_is_urdu(section_id: str, prompt: str, options: list[str]) -> bool:
    if section_id == "urdu":
        return True
    if _contains_urdu_script(prompt):
        return True
    return any(_contains_urdu_script(option) for option in options)


def build_mpt_rules(settings: Settings) -> dict:
    marks_per_correct = float(settings.mpt_marks_per_correct)
    return {
        "id": "mpt-200",
        "examType": "mpt",
        "title": "CSS MPT Full-Length Simulator",
        "totalQuestions": MPT_TOTAL_QUESTIONS,
        "durationMinutes": int(settings.mpt_duration_minutes),
        "totalMarks": _clean_number(MPT_TOTAL_QUESTIONS * marks_per_correct),
        "passMark": int(settings.mpt_pass_mark),
        "marksPerCorrect": _clean_number(marks_per_correct),
        "negativeMarking": _clean_number(settings.mpt_negative_marking),
        "weakAreaThresholdPercent": int(settings.mpt_weak_area_threshold_percent),
        "sections": [dict(section) for section in MPT_SECTIONS],
    }


def build_grand_rules(settings: Settings) -> dict:
    return {
        "id": "grand-test",
        "examType": "grand",
        "title": "CSS Grand Test — Compulsory & Optional",
        "unlockAfterDays": int(settings.exam_grand_unlock_days),
        "totalQuestions": int(settings.grand_total_questions),
        "durationMinutes": int(settings.grand_duration_minutes),
        "totalMarks": int(settings.grand_total_marks),
        "passMark": int(settings.grand_pass_mark),
        "marksPerCorrect": _clean_number(settings.grand_marks_per_correct),
        "negativeMarking": _clean_number(settings.grand_negative_marking),
        "weakAreaThresholdPercent": int(settings.grand_weak_area_threshold_percent),
        "weakSubjectWeight": _clean_number(settings.grand_weak_subject_weight),
        "normalSubjectWeight": _clean_number(settings.grand_normal_subject_weight),
    }


def build_unlock_config(settings: Settings) -> dict:
    return {
        "mockTestUnlockDays": int(settings.exam_mock_unlock_days),
        "mockTestIntervalDays": int(settings.exam_mock_interval_days),
        "grandTestUnlockDays": int(settings.exam_grand_unlock_days),
    }


class StartAttemptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    examType: Literal["mpt", "grand"]


class AttemptPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, StrictInt]
    flaggedIds: list[str]
    currentIndex: StrictInt


class AttemptSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: dict[str, StrictInt] | None = None
    flaggedIds: list[str] | None = None
    currentIndex: StrictInt | None = None


class DevOverrideUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "force-locked", "force-unlocked"]


def _user_uid(user: dict) -> str:
    return str(user.get("uid") or user.get("_id") or "")


def _stored_dev_override(user: dict) -> str:
    settings = user.get("settings")
    if not isinstance(settings, dict):
        return "auto"
    mode = settings.get("devLockOverride")
    return mode if mode in DEV_OVERRIDE_MODES else "auto"


def compute_days_since_joined(created_at: Any, now: datetime) -> int:
    joined = _as_utc(created_at) or now
    diff = now - joined
    return max(0, math.floor(diff.total_seconds() / 86400))


def _find_active_attempt(db, uid: str, exam_type: str) -> dict | None:
    try:
        return db[EXAM_ATTEMPTS_COLLECTION].find_one(
            {"uid": uid, "examType": exam_type, "status": "in_progress"},
            sort=[("startedAt", -1)],
        )
    except Exception:
        logger.exception("Failed to load active exam attempt")
        raise _db_error()


def _find_all_active_attempts(db, uid: str) -> list[dict]:
    try:
        return list(
            db[EXAM_ATTEMPTS_COLLECTION].find({"uid": uid, "status": "in_progress"}).sort(
                [("startedAt", -1)]
            )
        )
    except Exception:
        logger.exception("Failed to load active exam attempts")
        raise _db_error()


def _find_owned_attempt(db, uid: str, attempt_id: str) -> dict | None:
    if not isinstance(attempt_id, str) or not attempt_id or len(attempt_id) > 120:
        return None
    try:
        return db[EXAM_ATTEMPTS_COLLECTION].find_one({"_id": attempt_id, "uid": uid})
    except Exception:
        logger.exception("Failed to load exam attempt")
        raise _db_error()


def _latest_submitted_at(db, uid: str, exam_type: str) -> datetime | None:
    try:
        document = db[EXAM_ATTEMPTS_COLLECTION].find_one(
            {"uid": uid, "examType": exam_type, "status": "submitted"},
            sort=[("submittedAt", -1), ("startedAt", -1)],
        )
    except Exception:
        logger.exception("Failed to load latest submitted exam attempt")
        raise _db_error()
    if not document:
        return None
    return _as_utc(document.get("submittedAt")) or _as_utc(document.get("startedAt"))


def _read_weak_areas(db, uid: str) -> dict:
    try:
        document = db[WEAK_AREAS_COLLECTION].find_one({"_id": uid})
    except Exception:
        logger.exception("Failed to load weak areas")
        raise _db_error()
    if not document:
        document = {}
    section_ids = [
        str(item)
        for item in (document.get("weakSectionIds") or [])
        if isinstance(item, str) and item
    ]
    subject_ids = [
        str(item)
        for item in (document.get("weakSubjectIds") or [])
        if isinstance(item, str) and item
    ]
    effective: list[str] = []
    for section_id in section_ids:
        for subject_id in SECTION_TO_SUBJECT_IDS.get(section_id, ()):
            if subject_id not in effective:
                effective.append(subject_id)
    for subject_id in subject_ids:
        if subject_id not in effective:
            effective.append(subject_id)
    return {
        "sectionIds": list(dict.fromkeys(section_ids)),
        "subjectIds": list(dict.fromkeys(subject_ids)),
        "effectiveWeakSubjectIds": effective,
    }


def _record_weak_areas(
    db,
    uid: str,
    *,
    section_ids: list[str] | None = None,
    subject_ids: list[str] | None = None,
) -> None:
    now = utc_now()
    set_fields: dict[str, Any] = {"updatedAt": now}
    if section_ids is not None:
        set_fields["weakSectionIds"] = list(dict.fromkeys(section_ids))
    if subject_ids is not None:
        set_fields["weakSubjectIds"] = list(dict.fromkeys(subject_ids))
    insert_fields: dict[str, Any] = {
        "uid": uid,
        "createdAt": now,
    }
    if "weakSectionIds" not in set_fields:
        insert_fields["weakSectionIds"] = []
    if "weakSubjectIds" not in set_fields:
        insert_fields["weakSubjectIds"] = []
    try:
        db[WEAK_AREAS_COLLECTION].update_one(
            {"_id": uid},
            {"$set": set_fields, "$setOnInsert": insert_fields},
            upsert=True,
        )
    except Exception:
        logger.exception("Failed to save weak areas")
        raise _db_error()


def _get_plan_selection(db, uid: str) -> list[str]:
    try:
        plan = db.study_plans.find_one({"_id": uid})
    except Exception:
        logger.exception("Failed to load study plan for Grand Test")
        raise _db_error()
    selected = (plan or {}).get("selectedOptionalIds")
    if not isinstance(selected, list):
        return []
    return [item.strip() for item in selected if isinstance(item, str) and item.strip()]


def compute_eligibility(
    db,
    user: dict,
    settings: Settings,
    now: datetime | None = None,
) -> dict:
    now = now or utc_now()
    uid = _user_uid(user)
    created_at = _as_utc(user.get("createdAt")) or now
    days_since_joined = compute_days_since_joined(created_at, now)
    override_enabled = settings.app_mode == "personal"
    override = _stored_dev_override(user) if override_enabled else "auto"

    mock_unlock_days = int(settings.exam_mock_unlock_days)
    mock_interval_days = int(settings.exam_mock_interval_days)
    grand_unlock_days = int(settings.exam_grand_unlock_days)

    signup_mock_unlock = created_at + timedelta(days=mock_unlock_days)
    grand_unlock_at = created_at + timedelta(days=grand_unlock_days)

    latest_mpt_submitted = _latest_submitted_at(db, uid, "mpt")
    cooldown_until = (
        latest_mpt_submitted + timedelta(days=mock_interval_days)
        if latest_mpt_submitted and mock_interval_days > 0
        else None
    )
    mock_available_at = signup_mock_unlock
    if cooldown_until and cooldown_until > mock_available_at:
        mock_available_at = cooldown_until

    if override == "force-unlocked":
        mock_unlocked = True
        mock_reason = None
        grand_unlocked = True
        grand_reason = None
    elif override == "force-locked":
        mock_unlocked = False
        mock_reason = "dev-locked"
        grand_unlocked = False
        grand_reason = "dev-locked"
    else:
        if now < signup_mock_unlock:
            mock_unlocked = False
            mock_reason = "signup"
        elif cooldown_until and now < cooldown_until:
            mock_unlocked = False
            mock_reason = "cooldown"
        else:
            mock_unlocked = True
            mock_reason = None

        if now < grand_unlock_at:
            grand_unlocked = False
            grand_reason = "signup"
        else:
            grand_unlocked = True
            grand_reason = None

    next_mock_unlock = mock_available_at if not mock_unlocked else None
    if mock_reason == "signup":
        mock_days_remaining = max(0, mock_unlock_days - days_since_joined)
    elif mock_reason == "cooldown" and cooldown_until:
        mock_days_remaining = max(
            0, math.ceil((cooldown_until - now).total_seconds() / 86400)
        )
    elif mock_reason == "dev-locked":
        mock_days_remaining = None
    else:
        mock_days_remaining = 0

    if grand_reason == "signup":
        grand_days_remaining = max(0, grand_unlock_days - days_since_joined)
    elif grand_reason == "dev-locked":
        grand_days_remaining = None
    else:
        grand_days_remaining = 0

    return {
        "daysSinceJoined": days_since_joined,
        "mockTestUnlocked": mock_unlocked,
        "grandTestUnlocked": grand_unlocked,
        "mockLockReason": mock_reason,
        "grandLockReason": grand_reason,
        "mockDaysRemaining": mock_days_remaining,
        "grandDaysRemaining": grand_days_remaining,
        "nextMockUnlockDate": iso_timestamp(next_mock_unlock) if next_mock_unlock else None,
        "mockCooldownUntil": iso_timestamp(cooldown_until) if cooldown_until else None,
        "grandTestUnlockDate": iso_timestamp(grand_unlock_at),
        "devOverrideEnabled": override_enabled,
        "devOverride": override,
    }


def _usable_mcq(mcq: dict) -> bool:
    if not isinstance(mcq, dict):
        return False
    prompt = mcq.get("prompt")
    options = mcq.get("options")
    correct_index = mcq.get("correctIndex")
    if not isinstance(prompt, str) or not prompt.strip():
        return False
    if not isinstance(options, list) or len(options) < 2:
        return False
    if not all(isinstance(option, str) and option.strip() for option in options):
        return False
    if isinstance(correct_index, bool) or not isinstance(correct_index, int):
        return False
    return 0 <= correct_index < len(options)


def _shortage_error(exam_type: str, exam_label: str, shortages: list[dict]) -> AppError:
    parts = [
        f"{item['sectionName']} needs {item['required']} approved MCQs but only "
        f"{item['available']} available"
        for item in shortages
    ]
    message = (
        f"Not enough approved questions to build the {exam_label}. "
        f"{'; '.join(parts)}. Add and approve more MCQs in the Admin Console. "
        "Questions are never repeated to fill a paper."
    )
    return AppError(
        409,
        "INSUFFICIENT_APPROVED_QUESTIONS",
        message,
        details={"examType": exam_type, "shortages": shortages},
    )


def _questions_from_pool(
    mcq_list: list[dict],
    count: int,
    section_id: str,
    section_name: str,
    start_number: int,
    subject_kind: str | None = None,
) -> list[dict]:
    picked = random.sample(mcq_list, count)
    questions: list[dict] = []
    number = start_number
    for mcq in picked:
        prompt = str(mcq["prompt"])
        options = [str(option) for option in mcq["options"]]
        question = {
            "id": f"q-{number}",
            "mcqId": str(mcq.get("id") or ""),
            "number": number,
            "sectionId": section_id,
            "sectionName": section_name,
            "isUrdu": _question_is_urdu(section_id, prompt, options),
            "prompt": prompt,
            "options": options,
            "correctIndex": int(mcq["correctIndex"]),
        }
        if subject_kind:
            question["subjectKind"] = subject_kind
        questions.append(question)
        number += 1
    return questions


def _build_mpt_paper(approved: list[dict], settings: Settings) -> tuple[dict, list[dict], dict]:
    rules = build_mpt_rules(settings)
    grouped: dict[str, list[dict]] = {section["id"]: [] for section in MPT_SECTIONS}
    for mcq in approved:
        if not _usable_mcq(mcq):
            continue
        section_id = mpt_section_for_subject(str(mcq.get("subject") or ""))
        if section_id in grouped:
            grouped[section_id].append(mcq)

    shortages = []
    for section in MPT_SECTIONS:
        available = len(grouped[section["id"]])
        if available < section["count"]:
            shortages.append(
                {
                    "sectionId": section["id"],
                    "sectionName": section["name"],
                    "required": section["count"],
                    "available": available,
                }
            )
    if shortages:
        raise _shortage_error("mpt", "MPT", shortages)

    questions: list[dict] = []
    number = 1
    for section in MPT_SECTIONS:
        questions.extend(
            _questions_from_pool(
                grouped[section["id"]],
                section["count"],
                section["id"],
                section["name"],
                number,
            )
        )
        number += section["count"]
    return rules, questions, {}


def build_grand_subjects(selected_optional_ids: list[str]) -> list[dict]:
    subjects = [
        {"id": subject["id"], "title": subject["title"], "kind": "compulsory"}
        for subject in COMPULSORY_SUBJECTS
    ]
    for subject_id in selected_optional_ids:
        optional = find_optional_subject(subject_id)
        if optional:
            subjects.append({"id": optional.id, "title": optional.title, "kind": "optional"})
    return subjects


def allocate_grand_counts(
    subjects: list[dict],
    rules: dict,
    weak_subject_ids: list[str],
) -> dict[str, int]:
    total = int(rules.get("totalQuestions") or 0)
    if not subjects:
        return {}
    if total < len(subjects):
        raise AppError(
            409,
            "GRAND_TEST_CONFIG_INVALID",
            "The Grand Test question count is too low for the selected subjects. "
            "Please contact support.",
        )

    weak_set = set(weak_subject_ids or [])
    weak_weight = max(0.0, float(rules.get("weakSubjectWeight") or 0))
    normal_weight = max(0.0, float(rules.get("normalSubjectWeight") or 0))
    weights = [
        weak_weight if subject["id"] in weak_set else normal_weight for subject in subjects
    ]
    weight_sum = sum(weights)
    remaining = total - len(subjects)
    if weight_sum > 0:
        exact_shares = [(remaining * weight) / weight_sum for weight in weights]
    else:
        exact_shares = [remaining / len(subjects) for _ in subjects]
    extra = [math.floor(share) for share in exact_shares]
    leftover = remaining - sum(extra)
    order = sorted(
        range(len(subjects)),
        key=lambda index: (-(exact_shares[index] - math.floor(exact_shares[index])), index),
    )
    for step in range(leftover):
        extra[order[step % len(order)]] += 1

    return {
        subject["id"]: 1 + extra[index] for index, subject in enumerate(subjects)
    }


def _build_grand_paper(
    approved: list[dict],
    selected_optional_ids: list[str],
    weak_subject_ids: list[str],
    settings: Settings,
) -> tuple[dict, list[dict], dict]:
    rules = build_grand_rules(settings)
    subjects = build_grand_subjects(selected_optional_ids)
    counts = allocate_grand_counts(subjects, rules, weak_subject_ids)
    sections = [
        {
            "id": subject["id"],
            "name": subject["title"],
            "count": counts.get(subject["id"], 0),
            "kind": subject["kind"],
        }
        for subject in subjects
    ]
    rules = {**rules, "sections": sections}

    by_subject: dict[str, list[dict]] = {}
    for mcq in approved:
        if not _usable_mcq(mcq):
            continue
        subject = find_subject_by_title(str(mcq.get("subject") or ""))
        if subject is None:
            continue
        by_subject.setdefault(subject["id"], []).append(mcq)

    shortages = []
    for subject in subjects:
        required = counts.get(subject["id"], 0)
        available = len(by_subject.get(subject["id"], []))
        if available < required:
            shortages.append(
                {
                    "sectionId": subject["id"],
                    "sectionName": subject["title"],
                    "required": required,
                    "available": available,
                }
            )
    if shortages:
        raise _shortage_error("grand", "Grand Test", shortages)

    questions: list[dict] = []
    number = 1
    for subject in subjects:
        count = counts.get(subject["id"], 0)
        questions.extend(
            _questions_from_pool(
                by_subject.get(subject["id"], []),
                count,
                subject["id"],
                subject["title"],
                number,
                subject["kind"],
            )
        )
        number += count

    weak_set = set(weak_subject_ids or [])
    meta = {
        "compulsorySubjects": len(COMPULSORY_SUBJECTS),
        "optionalSubjects": len(selected_optional_ids),
        "weakSubjectIds": [s["id"] for s in subjects if s["id"] in weak_set],
    }
    return rules, questions, meta


def score_questions(questions: list[dict], answers: dict, rules: dict) -> dict:
    marks_per_correct = float(rules.get("marksPerCorrect") or 0)
    negative_marking = float(rules.get("negativeMarking") or 0)
    pass_mark = rules.get("passMark") or 0
    threshold = rules.get("weakAreaThresholdPercent") or 0

    section_stats: dict[str, dict] = {}
    for section in rules.get("sections") or []:
        section_id = str(section.get("id") or "")
        if not section_id:
            continue
        section_stats[section_id] = {
            "id": section_id,
            "name": str(section.get("name") or section_id),
            "total": int(section.get("count") or 0),
            "attempted": 0,
            "correct": 0,
            "wrong": 0,
            "score": 0,
            "percent": 0,
        }

    total_correct = 0
    total_wrong = 0
    total_attempted = 0

    for question in questions:
        stats = section_stats.get(question.get("sectionId"))
        if stats is None:
            continue
        question_id = question.get("id")
        picked = answers.get(question_id) if isinstance(answers, dict) else None
        if picked is None:
            continue
        if isinstance(picked, bool) or not isinstance(picked, int):
            continue
        options = question.get("options") or []
        if picked < 0 or picked >= len(options):
            continue
        total_attempted += 1
        stats["attempted"] += 1
        if picked == question.get("correctIndex"):
            total_correct += 1
            stats["correct"] += 1
        else:
            total_wrong += 1
            stats["wrong"] += 1

    total_raw = total_correct * marks_per_correct - total_wrong * negative_marking
    total_score = max(0, _clean_number(total_raw))
    total_possible = _clean_number(rules.get("totalMarks") or 0)

    sections_list = []
    weak_areas = []
    for stats in section_stats.values():
        section_raw = (
            stats["correct"] * marks_per_correct - stats["wrong"] * negative_marking
        )
        section_score = max(0, _clean_number(section_raw))
        max_section_score = stats["total"] * marks_per_correct
        percent = (
            round((section_score / max_section_score) * 100)
            if max_section_score > 0
            else 0
        )
        percent = max(0, min(100, int(percent)))
        serialized = {**stats, "score": section_score, "percent": percent}
        sections_list.append(serialized)
        if percent < threshold:
            weak_areas.append(serialized)

    return {
        "totalScore": total_score,
        "totalPossible": total_possible,
        "passMark": pass_mark,
        "passed": total_score >= pass_mark,
        "totalAttempted": total_attempted,
        "totalCorrect": total_correct,
        "totalWrong": total_wrong,
        "sections": sections_list,
        "weakAreas": weak_areas,
    }


def _attempt_expiry(attempt: dict) -> datetime | None:
    expires_at = _as_utc(attempt.get("expiresAt"))
    if expires_at is not None:
        return expires_at
    started_at = _as_utc(attempt.get("startedAt"))
    duration = attempt.get("durationMinutes")
    if started_at is not None and isinstance(duration, (int, float)):
        return started_at + timedelta(minutes=float(duration))
    return None


def _is_expired(attempt: dict, now: datetime) -> bool:
    expires_at = _attempt_expiry(attempt)
    return expires_at is not None and now >= expires_at


def _finalize_attempt(
    db,
    attempt: dict,
    now: datetime,
    auto_submitted: bool,
) -> dict:
    answers = attempt.get("answers") if isinstance(attempt.get("answers"), dict) else {}
    result = score_questions(attempt.get("questions") or [], answers, attempt.get("rules") or {})
    result = {**result, "autoSubmitted": bool(auto_submitted)}
    updates = {
        "status": "submitted",
        "submittedAt": now,
        "autoSubmitted": bool(auto_submitted),
        "result": result,
        "lastSavedAt": attempt.get("lastSavedAt") or now,
        "updatedAt": now,
    }
    try:
        updated = db[EXAM_ATTEMPTS_COLLECTION].find_one_and_update(
            {"_id": attempt["_id"], "uid": attempt["uid"], "status": "in_progress"},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to finalize exam attempt")
        raise _db_error()

    if updated is None:
        try:
            current = db[EXAM_ATTEMPTS_COLLECTION].find_one(
                {"_id": attempt["_id"], "uid": attempt["uid"]}
            )
        except Exception:
            logger.exception("Failed to load finalized exam attempt")
            raise _db_error()
        if current is None:
            raise _attempt_not_found()
        return current

    weak_ids = [section["id"] for section in result.get("weakAreas") or []]
    if attempt.get("examType") == "grand":
        _record_weak_areas(db, attempt["uid"], subject_ids=weak_ids)
    else:
        _record_weak_areas(db, attempt["uid"], section_ids=weak_ids)
    return updated


def _finalize_expired_attempts(
    db,
    uid: str,
    now: datetime,
) -> None:
    for attempt in _find_all_active_attempts(db, uid):
        if _is_expired(attempt, now):
            _finalize_attempt(db, attempt, now, auto_submitted=True)


def get_overview(db, user: dict, settings: Settings) -> dict:
    uid = _user_uid(user)
    now = utc_now()
    _finalize_expired_attempts(db, uid, now)
    eligibility = compute_eligibility(db, user, settings, now)
    active_mpt = _find_active_attempt(db, uid, "mpt")
    active_grand = _find_active_attempt(db, uid, "grand")
    selected = _get_plan_selection(db, uid)
    selection = validate_optional_selection(selected)
    weak_areas = _read_weak_areas(db, uid)

    def active_summary(attempt: dict | None) -> dict | None:
        if not attempt:
            return None
        answers = attempt.get("answers") if isinstance(attempt.get("answers"), dict) else {}
        return {
            "id": attempt.get("_id"),
            "examType": attempt.get("examType"),
            "startedAt": iso_timestamp(attempt.get("startedAt")),
            "expiresAt": iso_timestamp(_attempt_expiry(attempt)),
            "lastSavedAt": iso_timestamp(
                attempt.get("lastSavedAt") or attempt.get("startedAt")
            ),
            "answeredCount": len(answers),
            "currentIndex": int(attempt.get("currentIndex") or 0),
        }

    return {
        "serverTime": iso_timestamp(now),
        "config": {
            "mpt": build_mpt_rules(settings),
            "grand": build_grand_rules(settings),
        },
        "unlock": build_unlock_config(settings),
        "eligibility": eligibility,
        "activeAttempts": {
            "mpt": active_summary(active_mpt),
            "grand": active_summary(active_grand),
        },
        "weakAreas": weak_areas,
        "grandSelection": {
            "selectedOptionalIds": selected,
            "valid": selection.valid,
            "marks": selection.marks,
            "errors": list(selection.errors),
        },
    }


def set_dev_override(db, user: dict, mode: str, settings: Settings) -> dict:
    if settings.app_mode != "personal":
        raise AppError(
            403,
            "DEV_OVERRIDE_DISABLED",
            "Developer lock override is only available in personal mode.",
        )
    uid = _user_uid(user)
    now = utc_now()
    try:
        updated = db.users.find_one_and_update(
            {"_id": uid},
            {"$set": {"settings.devLockOverride": mode, "updatedAt": now}},
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to save developer lock override")
        raise _db_error()
    if updated is None:
        raise AppError(404, "PROFILE_NOT_FOUND", "Your profile could not be found.")
    return get_overview(db, updated, settings)


def _lock_error(eligibility: dict, exam_type: str, settings: Settings) -> AppError:
    if exam_type == "mpt":
        reason = eligibility.get("mockLockReason")
        unlock_date = eligibility.get("nextMockUnlockDate") or ""
        if reason == "dev-locked":
            message = (
                "Tests are locked by the developer override. "
                "Switch the override to Auto or Unlock All in personal mode."
            )
        elif reason == "cooldown":
            message = (
                "Your next weekly mock test is not available yet. "
                f"You can attempt again on {unlock_date[:10]} "
                f"({settings.exam_mock_interval_days} days after your last MPT)."
            )
        else:
            message = (
                f"Weekly mock tests unlock {settings.exam_mock_unlock_days} days after you joined. "
                f"This test unlocks on {unlock_date[:10]}."
            )
        return AppError(
            403,
            "EXAM_LOCKED",
            message,
            details={
                "examType": "mpt",
                "reason": reason,
                "unlockDate": unlock_date,
                "daysRemaining": eligibility.get("mockDaysRemaining"),
            },
        )
    reason = eligibility.get("grandLockReason")
    unlock_date = eligibility.get("grandTestUnlockDate") or ""
    if reason == "dev-locked":
        message = (
            "Tests are locked by the developer override. "
            "Switch the override to Auto or Unlock All in personal mode."
        )
    else:
        message = (
            f"The Grand Test unlocks {settings.exam_grand_unlock_days} days after you joined. "
            f"It unlocks on {unlock_date[:10]}."
        )
    return AppError(
        403,
        "EXAM_LOCKED",
        message,
        details={
            "examType": "grand",
            "reason": reason,
            "unlockDate": unlock_date,
            "daysRemaining": eligibility.get("grandDaysRemaining"),
        },
    )


def start_or_resume_attempt(
    db,
    user: dict,
    payload: StartAttemptRequest,
    settings: Settings,
) -> dict:
    uid = _user_uid(user)
    exam_type = payload.examType
    now = utc_now()

    active = _find_active_attempt(db, uid, exam_type)
    if active is not None:
        if _is_expired(active, now):
            finalized = _finalize_attempt(db, active, now, auto_submitted=True)
            return {"attempt": serialize_submitted_attempt(finalized), "resumed": False}
        return {"attempt": serialize_active_attempt(active, now), "resumed": True}

    _finalize_expired_attempts(db, uid, now)
    eligibility = compute_eligibility(db, user, settings, now)
    if exam_type == "mpt" and not eligibility["mockTestUnlocked"]:
        raise _lock_error(eligibility, exam_type, settings)
    if exam_type == "grand" and not eligibility["grandTestUnlocked"]:
        raise _lock_error(eligibility, exam_type, settings)

    meta: dict = {}
    if exam_type == "grand":
        selected = _get_plan_selection(db, uid)
        selection = validate_optional_selection(selected)
        if not selection.valid:
            raise AppError(
                409,
                "GRAND_TEST_SUBJECTS_REQUIRED",
                selection.errors[0]
                or "Choose optional subjects totaling exactly 600 marks before starting the Grand Test.",
                details={
                    "selectedOptionalIds": selected,
                    "marks": selection.marks,
                    "errors": list(selection.errors),
                },
            )
        weak_areas = _read_weak_areas(db, uid)
        approved = list_approved_mcqs(db)
        rules, questions, meta = _build_grand_paper(
            approved,
            selected,
            weak_areas["effectiveWeakSubjectIds"],
            settings,
        )
    else:
        approved = list_approved_mcqs(db)
        rules, questions, meta = _build_mpt_paper(approved, settings)

    attempt_id = f"att-{uuid.uuid4().hex}"
    document = {
        "_id": attempt_id,
        "uid": uid,
        "examType": exam_type,
        "status": "in_progress",
        "startedAt": now,
        "expiresAt": now + timedelta(minutes=int(rules["durationMinutes"])),
        "durationMinutes": int(rules["durationMinutes"]),
        "questions": questions,
        "answers": {},
        "flaggedIds": [],
        "currentIndex": 0,
        "lastSavedAt": now,
        "rules": rules,
        "meta": meta,
        "createdAt": now,
        "updatedAt": now,
        "submittedAt": None,
        "autoSubmitted": False,
        "result": None,
    }
    try:
        db[EXAM_ATTEMPTS_COLLECTION].insert_one(document)
    except Exception:
        logger.exception("Failed to create exam attempt")
        raise _db_error()
    return {"attempt": serialize_active_attempt(document, now), "resumed": False}


def _invalid_progress(message: str = "Saved test progress is invalid.") -> AppError:
    return AppError(
        422,
        "INVALID_ATTEMPT_PROGRESS",
        f"{message} Please refresh the test and try again.",
    )


def _validate_progress(
    attempt: dict,
    answers: Any,
    flagged_ids: Any,
    current_index: Any,
) -> dict:
    questions = attempt.get("questions") or []
    by_id = {
        question.get("id"): question
        for question in questions
        if isinstance(question, dict) and isinstance(question.get("id"), str)
    }
    if not isinstance(answers, dict):
        raise _invalid_progress("Answers must be an object.")
    if len(answers) > len(by_id):
        raise _invalid_progress("Too many answers were submitted.")

    cleaned_answers: dict[str, int] = {}
    for question_id, value in answers.items():
        if not isinstance(question_id, str) or question_id not in by_id:
            raise _invalid_progress("An answer references an unknown question.")
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid_progress("Answer values must be option numbers.")
        options = by_id[question_id].get("options") or []
        if value < 0 or value >= len(options):
            raise _invalid_progress("An answer has an invalid option.")
        cleaned_answers[question_id] = value

    if not isinstance(flagged_ids, list):
        raise _invalid_progress("Flagged questions must be a list.")
    if len(flagged_ids) > len(by_id):
        raise _invalid_progress("Too many flagged questions were sent.")
    cleaned_flagged: list[str] = []
    seen_flags: set[str] = set()
    for question_id in flagged_ids:
        if not isinstance(question_id, str) or question_id not in by_id:
            raise _invalid_progress("A flagged question is unknown.")
        if question_id not in seen_flags:
            seen_flags.add(question_id)
            cleaned_flagged.append(question_id)

    if isinstance(current_index, bool) or not isinstance(current_index, int):
        raise _invalid_progress("Current question index must be a number.")
    if current_index < 0 or (by_id and current_index >= len(by_id)):
        raise _invalid_progress("Current question index is out of range.")

    return {
        "answers": cleaned_answers,
        "flaggedIds": cleaned_flagged,
        "currentIndex": current_index,
    }


def get_attempt(db, uid: str, attempt_id: str) -> dict:
    now = utc_now()
    attempt = _find_owned_attempt(db, uid, attempt_id)
    if attempt is None:
        raise _attempt_not_found()
    if attempt.get("status") == "submitted":
        return {"attempt": serialize_submitted_attempt(attempt)}
    if _is_expired(attempt, now):
        finalized = _finalize_attempt(db, attempt, now, auto_submitted=True)
        return {"attempt": serialize_submitted_attempt(finalized)}
    return {"attempt": serialize_active_attempt(attempt, now)}


def autosave_attempt(
    db,
    uid: str,
    attempt_id: str,
    payload: AttemptPatch,
) -> dict:
    attempt = _find_owned_attempt(db, uid, attempt_id)
    if attempt is None:
        raise _attempt_not_found()
    if attempt.get("status") == "submitted":
        return {"attempt": serialize_submitted_attempt(attempt)}

    now = utc_now()
    if _is_expired(attempt, now):
        finalized = _finalize_attempt(db, attempt, now, auto_submitted=True)
        return {"attempt": serialize_submitted_attempt(finalized)}

    progress = _validate_progress(
        attempt, payload.answers, payload.flaggedIds, payload.currentIndex
    )
    updates = {**progress, "lastSavedAt": now, "updatedAt": now}
    try:
        updated = db[EXAM_ATTEMPTS_COLLECTION].find_one_and_update(
            {"_id": attempt_id, "uid": uid, "status": "in_progress"},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to autosave exam attempt")
        raise _db_error()

    if updated is None:
        try:
            current = db[EXAM_ATTEMPTS_COLLECTION].find_one({"_id": attempt_id, "uid": uid})
        except Exception:
            logger.exception("Failed to reload exam attempt after autosave")
            raise _db_error()
        if current is None:
            raise _attempt_not_found()
        if current.get("status") == "submitted":
            return {"attempt": serialize_submitted_attempt(current)}
        return {"attempt": serialize_progress(current, now)}

    return {"attempt": serialize_progress(updated, now)}


def submit_attempt(
    db,
    uid: str,
    attempt_id: str,
    payload: AttemptSubmit | None,
) -> dict:
    attempt = _find_owned_attempt(db, uid, attempt_id)
    if attempt is None:
        raise _attempt_not_found()
    if attempt.get("status") == "submitted":
        return {"attempt": serialize_submitted_attempt(attempt)}

    now = utc_now()
    if _is_expired(attempt, now):
        finalized = _finalize_attempt(db, attempt, now, auto_submitted=True)
        return {"attempt": serialize_submitted_attempt(finalized)}

    saved_answers = attempt.get("answers") if isinstance(attempt.get("answers"), dict) else {}
    saved_flags = attempt.get("flaggedIds") if isinstance(attempt.get("flaggedIds"), list) else []
    saved_index = int(attempt.get("currentIndex") or 0)

    answers = payload.answers if payload and payload.answers is not None else saved_answers
    flagged = payload.flaggedIds if payload and payload.flaggedIds is not None else saved_flags
    current_index = (
        payload.currentIndex
        if payload and payload.currentIndex is not None
        else saved_index
    )
    progress = _validate_progress(attempt, answers, flagged, current_index)

    try:
        updated_document = db[EXAM_ATTEMPTS_COLLECTION].find_one_and_update(
            {"_id": attempt_id, "uid": uid, "status": "in_progress"},
            {"$set": {**progress, "lastSavedAt": now, "updatedAt": now}},
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to save final exam answers")
        raise _db_error()

    if updated_document is None:
        try:
            current = db[EXAM_ATTEMPTS_COLLECTION].find_one({"_id": attempt_id, "uid": uid})
        except Exception:
            logger.exception("Failed to reload exam attempt at submit")
            raise _db_error()
        if current is None:
            raise _attempt_not_found()
        return {"attempt": serialize_submitted_attempt(current)}

    finalized = _finalize_attempt(db, updated_document, now, auto_submitted=False)
    return {"attempt": serialize_submitted_attempt(finalized)}


def list_history(db, uid: str, limit: int = 30) -> dict:
    try:
        documents = list(
            db[EXAM_ATTEMPTS_COLLECTION]
            .find({"uid": uid, "status": "submitted"})
            .sort([("submittedAt", -1), ("startedAt", -1)])
            .limit(limit)
        )
    except Exception:
        logger.exception("Failed to load exam history")
        raise _db_error()
    return {"attempts": [serialize_submitted_attempt(document) for document in documents]}


def _public_question(question: dict) -> dict:
    public = {
        "id": question.get("id"),
        "number": question.get("number"),
        "sectionId": question.get("sectionId"),
        "sectionName": question.get("sectionName"),
        "isUrdu": bool(question.get("isUrdu")),
        "prompt": question.get("prompt") or "",
        "options": list(question.get("options") or []),
    }
    if question.get("subjectKind"):
        public["subjectKind"] = question["subjectKind"]
    return public


def _public_answers(attempt: dict) -> dict[str, int]:
    answers = attempt.get("answers")
    if not isinstance(answers, dict):
        return {}
    cleaned = {}
    for key, value in answers.items():
        if isinstance(key, str) and not isinstance(value, bool) and isinstance(value, int):
            cleaned[key] = value
    return cleaned


def _public_flagged(attempt: dict) -> list[str]:
    flagged = attempt.get("flaggedIds")
    if not isinstance(flagged, list):
        return []
    return [item for item in flagged if isinstance(item, str)]


def serialize_progress(attempt: dict, now: datetime | None = None) -> dict:
    return {
        "id": attempt.get("_id"),
        "examType": attempt.get("examType"),
        "status": "in_progress",
        "startedAt": iso_timestamp(attempt.get("startedAt")),
        "expiresAt": iso_timestamp(_attempt_expiry(attempt)),
        "serverTime": iso_timestamp(now or utc_now()),
        "durationMinutes": int(attempt.get("durationMinutes") or 0),
        "lastSavedAt": iso_timestamp(attempt.get("lastSavedAt") or attempt.get("startedAt")),
        "answers": _public_answers(attempt),
        "flaggedIds": _public_flagged(attempt),
        "currentIndex": int(attempt.get("currentIndex") or 0),
    }


def serialize_active_attempt(attempt: dict, now: datetime | None = None) -> dict:
    serialized = serialize_progress(attempt, now)
    serialized["rules"] = attempt.get("rules") or {}
    serialized["meta"] = attempt.get("meta") or {}
    serialized["questions"] = [
        _public_question(question)
        for question in attempt.get("questions") or []
        if isinstance(question, dict)
    ]
    return serialized


def serialize_submitted_attempt(attempt: dict) -> dict:
    questions = attempt.get("questions") or []
    return {
        "id": attempt.get("_id"),
        "examType": attempt.get("examType"),
        "status": "submitted",
        "startedAt": iso_timestamp(attempt.get("startedAt")),
        "submittedAt": iso_timestamp(attempt.get("submittedAt")),
        "autoSubmitted": bool(attempt.get("autoSubmitted")),
        "totalQuestions": len(questions) if isinstance(questions, list) else 0,
        "durationMinutes": int(attempt.get("durationMinutes") or 0),
        "rules": attempt.get("rules") or {},
        "meta": attempt.get("meta") or {},
        "result": attempt.get("result") or {},
    }
