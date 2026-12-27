from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.curriculum_service import list_curriculum

router = APIRouter(tags=["curriculum"])


@router.get("/curriculum")
def get_curriculum(
    request: Request,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    settings = request.app.state.settings
    return {
        "subjects": list_curriculum(
            db, include_personal_only=settings.app_mode == "personal"
        )
    }
