from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.test_service import (
    AttemptPatch,
    AttemptSubmit,
    DevOverrideUpdate,
    StartAttemptRequest,
    autosave_attempt,
    get_attempt,
    get_overview,
    list_history,
    set_dev_override,
    start_or_resume_attempt,
    submit_attempt,
)

router = APIRouter(prefix="/tests", tags=["tests"])


def _uid(user: dict) -> str:
    return str(user.get("uid") or user.get("_id") or "")


@router.get("/overview")
def tests_overview(
    request: Request,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return get_overview(db, user, request.app.state.settings)


@router.put("/dev-override")
def put_dev_override(
    payload: DevOverrideUpdate,
    request: Request,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return set_dev_override(db, user, payload.mode, request.app.state.settings)


@router.post("/attempts")
def post_attempt(
    payload: StartAttemptRequest,
    request: Request,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return start_or_resume_attempt(db, user, payload, request.app.state.settings)


@router.get("/attempts/{attempt_id}")
def get_test_attempt(
    attempt_id: str,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return get_attempt(db, _uid(user), attempt_id)


@router.patch("/attempts/{attempt_id}")
def patch_test_attempt(
    attempt_id: str,
    payload: AttemptPatch,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return autosave_attempt(db, _uid(user), attempt_id, payload)


@router.post("/attempts/{attempt_id}/submit")
def post_submit_attempt(
    attempt_id: str,
    payload: AttemptSubmit | None = None,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return submit_attempt(db, _uid(user), attempt_id, payload)


@router.get("/history")
def get_test_history(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return list_history(db, _uid(user))
