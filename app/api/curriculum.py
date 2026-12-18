from fastapi import APIRouter, Depends

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.curriculum_service import list_curriculum

router = APIRouter(tags=["curriculum"])


@router.get("/curriculum")
def get_curriculum(
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"subjects": list_curriculum(db)}
