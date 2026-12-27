import logging
from datetime import date, datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator
from pymongo import ReturnDocument

from app.data.subjects import validate_optional_selection
from app.errors import AppError

logger = logging.getLogger(__name__)

DEFAULT_TARGET_EXAM_DATE = "2027-02-15"
TOTAL_PLANNED_UNITS = 12
NEXT_TEST_TITLE = "Compulsory Baseline Diagnostic (20 MCQs)"

LEVEL_TEST_SIZE = 4
ADMIN_MCQS_COLLECTION = "admin_mcqs"


def _level_test_pool(db) -> list[dict]:
    """Real reviewed MCQs for the baseline level check.

    Only admin-approved questions qualify: past-paper questions have no
    answer key yet, so they can never power a scored diagnostic. When fewer
    than four approved questions exist the check stays hidden.
    """
    try:
        documents = list(
            db[ADMIN_MCQS_COLLECTION]
            .find({"status": "approved"})
            .sort([("createdAt", 1), ("_id", 1)])
            .limit(200)
        )
    except Exception:
        logger.exception("Failed to load level test pool")
        return []
    pool = []
    for doc in documents:
        options = doc.get("options") or []
        correct = doc.get("correctIndex")
        prompt = (doc.get("prompt") or "").strip()
        if len(options) < 2 or not prompt:
            continue
        if (
            not isinstance(correct, int)
            or isinstance(correct, bool)
            or not (0 <= correct < len(options))
        ):
            continue
        pool.append(
            {
                "id": str(doc.get("_id") or doc.get("id") or ""),
                "area": doc.get("subject") or "General",
                "prompt": prompt,
                "options": [str(option) for option in options],
                "correctIndex": correct,
            }
        )
        if len(pool) >= LEVEL_TEST_SIZE:
            break
    return pool if len(pool) >= LEVEL_TEST_SIZE else []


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


class SubjectSelectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selectedOptionalIds: list[str] = Field(max_length=10)

    @field_validator("selectedOptionalIds")
    @classmethod
    def validate_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Each optional subject id must be a string.")
            item = item.strip()
            if not item or len(item) > 80:
                raise ValueError("Optional subject ids must be 1-80 characters.")
            cleaned.append(item)
        return cleaned


class LevelTestSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skipped: StrictBool = False
    answers: dict[str, StrictInt] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_answers(self):
        if self.skipped:
            self.answers = {}
            return self
        if len(self.answers) > 8:
            raise ValueError("Too many level test answers submitted.")
        for question_id, option_index in self.answers.items():
            if not isinstance(question_id, str) or not (1 <= len(question_id) <= 120):
                raise ValueError("Invalid level test question id.")
            if (
                isinstance(option_index, bool)
                or not isinstance(option_index, int)
                or option_index < 0
            ):
                raise ValueError("Level test answers must be option numbers.")
        return self


class DailyTaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    done: StrictBool


class TargetExamDateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targetExamDate: str

    @field_validator("targetExamDate")
    @classmethod
    def validate_date(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if len(cleaned) != 10:
            raise ValueError("targetExamDate must use YYYY-MM-DD format.")
        try:
            parsed = date.fromisoformat(cleaned)
        except ValueError:
            raise ValueError("targetExamDate must be a real calendar date in YYYY-MM-DD format.")
        if parsed.year < 2024 or parsed.year > 2100:
            raise ValueError("targetExamDate must be between 2024 and 2100.")
        return parsed.isoformat()


def default_plan_fields() -> dict:
    return {
        "selectedOptionalIds": [],
        "onboardingStep": "subjects",
        "levelTestResult": None,
        "targetExamDate": DEFAULT_TARGET_EXAM_DATE,
        "todayTaskDone": False,
        "streakDays": 0,
        "completedUnits": 0,
        "totalPlannedUnits": TOTAL_PLANNED_UNITS,
        "nextTestTitle": NEXT_TEST_TITLE,
    }


def serialize_plan(plan: dict) -> dict:
    selected = plan.get("selectedOptionalIds")
    if not isinstance(selected, list):
        selected = []
    result = plan.get("levelTestResult")
    serialized_result = None
    if isinstance(result, dict):
        serialized_result = {
            key: result[key]
            for key in ("skipped", "score", "total", "level")
            if key in result
        }

    return {
        "selectedOptionalIds": [str(item) for item in selected],
        "onboardingStep": plan.get("onboardingStep") or "subjects",
        "levelTestResult": serialized_result,
        "targetExamDate": plan.get("targetExamDate") or DEFAULT_TARGET_EXAM_DATE,
        "todayTaskDone": bool(plan.get("todayTaskDone")),
        "streakDays": int(plan.get("streakDays") or 0),
        "completedUnits": int(plan.get("completedUnits") or 0),
        "totalPlannedUnits": int(plan.get("totalPlannedUnits") or TOTAL_PLANNED_UNITS),
        "nextTestTitle": plan.get("nextTestTitle") or NEXT_TEST_TITLE,
    }


def _db_error() -> AppError:
    return AppError(
        503,
        "DATABASE_UNAVAILABLE",
        "The database is temporarily unavailable. Please try again.",
    )


def get_or_create_plan(db, uid: str) -> dict:
    now = utc_now()
    try:
        return db.study_plans.find_one_and_update(
            {"_id": uid},
            {
                "$setOnInsert": {
                    "uid": uid,
                    **default_plan_fields(),
                    "createdAt": now,
                },
                "$set": {"updatedAt": now},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to load or create study plan")
        raise _db_error()


def _update_plan(db, uid: str, updates: dict) -> dict:
    now = utc_now()
    try:
        plan = db.study_plans.find_one_and_update(
            {"_id": uid},
            {
                "$set": {**updates, "updatedAt": now},
                "$setOnInsert": {
                    "uid": uid,
                    **{
                        key: value
                        for key, value in default_plan_fields().items()
                        if key not in updates
                    },
                    "createdAt": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except Exception:
        logger.exception("Failed to update study plan")
        raise _db_error()
    if plan is None:
        raise _db_error()
    return plan


def update_subject_selection(db, uid: str, payload: SubjectSelectionUpdate) -> dict:
    validation = validate_optional_selection(payload.selectedOptionalIds)
    if not validation.valid:
        raise AppError(
            422,
            "INVALID_SUBJECT_SELECTION",
            validation.errors[0] or "Optional subjects must total exactly 600 marks.",
            details={
                "errors": list(validation.errors),
                "marks": validation.marks,
                "remainingMarks": validation.remaining_marks,
            },
        )

    current = get_or_create_plan(db, uid)
    next_step = (
        "dashboard"
        if current.get("levelTestResult") or not _level_test_pool(db)
        else "level-test"
    )
    updated = _update_plan(
        db,
        uid,
        {
            "selectedOptionalIds": list(payload.selectedOptionalIds),
            "onboardingStep": next_step,
        },
    )
    return serialize_plan(updated)


def public_level_test_questions(db) -> list[dict]:
    return [
        {
            "id": question["id"],
            "area": question["area"],
            "prompt": question["prompt"],
            "options": list(question["options"]),
        }
        for question in _level_test_pool(db)
    ]


def submit_level_test(db, uid: str, payload: LevelTestSubmission) -> dict:
    if payload.skipped:
        result = {"skipped": True, "level": "Not assessed yet"}
    else:
        pool = _level_test_pool(db)
        if not pool:
            result = {"skipped": True, "level": "Not assessed yet"}
        else:
            by_id = {question["id"]: question for question in pool}
            for question_id, option_index in payload.answers.items():
                question = by_id.get(question_id)
                if question is None:
                    raise AppError(
                        422,
                        "VALIDATION_ERROR",
                        "Unknown level test question.",
                    )
                if option_index >= len(question["options"]):
                    raise AppError(
                        422,
                        "VALIDATION_ERROR",
                        "Invalid option for level test question.",
                    )
            score = sum(
                1
                for question_id, option_index in payload.answers.items()
                if by_id[question_id]["correctIndex"] == option_index
            )
            total = len(pool)
            if score >= 3:
                level = "Strong Foundation"
            elif score == 2:
                level = "Developing"
            else:
                level = "Needs Core Review"
            result = {"skipped": False, "score": score, "total": total, "level": level}

    updated = _update_plan(
        db,
        uid,
        {"onboardingStep": "dashboard", "levelTestResult": result},
    )
    return serialize_plan(updated)


def update_daily_task(db, uid: str, payload: DailyTaskUpdate) -> dict:
    current = serialize_plan(get_or_create_plan(db, uid))
    was_done = current["todayTaskDone"]
    done = payload.done

    if done and not was_done:
        streak = current["streakDays"] + 1
        completed = min(current["totalPlannedUnits"], current["completedUnits"] + 1)
    elif not done and was_done:
        streak = max(0, current["streakDays"] - 1)
        completed = max(0, current["completedUnits"] - 1)
    else:
        streak = current["streakDays"]
        completed = current["completedUnits"]

    updated = _update_plan(
        db,
        uid,
        {
            "todayTaskDone": done,
            "streakDays": streak,
            "completedUnits": completed,
        },
    )
    return serialize_plan(updated)


def update_target_exam_date(db, uid: str, payload: TargetExamDateUpdate) -> dict:
    updated = _update_plan(db, uid, {"targetExamDate": payload.targetExamDate})
    return serialize_plan(updated)
