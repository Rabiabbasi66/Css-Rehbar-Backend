from fastapi import APIRouter, Depends

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.study_plan_service import (
    DailyTaskUpdate,
    LevelTestSubmission,
    SubjectSelectionUpdate,
    TargetExamDateUpdate,
    get_or_create_plan,
    public_level_test_questions,
    serialize_plan,
    submit_level_test,
    update_daily_task,
    update_subject_selection,
    update_target_exam_date,
)

router = APIRouter(tags=["study-plan"])


def _uid(user: dict) -> str:
    return user.get("uid") or user.get("_id")


@router.get("/study-plan")
def get_study_plan(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return serialize_plan(get_or_create_plan(db, _uid(user)))


@router.put("/study-plan/subjects")
def put_study_plan_subjects(
    payload: SubjectSelectionUpdate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return update_subject_selection(db, _uid(user), payload)


@router.get("/study-plan/level-test")
def get_level_test(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"questions": public_level_test_questions(db)}


@router.post("/study-plan/level-test")
def post_level_test(
    payload: LevelTestSubmission,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return submit_level_test(db, _uid(user), payload)


@router.patch("/study-plan/daily-task")
def patch_daily_task(
    payload: DailyTaskUpdate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return update_daily_task(db, _uid(user), payload)


@router.patch("/study-plan/target-exam-date")
def patch_target_exam_date(
    payload: TargetExamDateUpdate,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return update_target_exam_date(db, _uid(user), payload)
