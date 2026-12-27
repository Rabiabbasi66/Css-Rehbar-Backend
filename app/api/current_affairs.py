from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.curriculum_service import list_current_affairs

router = APIRouter(tags=["current-affairs"])


@router.get("/current-affairs")
def get_current_affairs(
    request: Request,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    settings = request.app.state.settings
    return {
        "articles": list_current_affairs(
            db, include_personal_only=settings.app_mode == "personal"
        )
    }
