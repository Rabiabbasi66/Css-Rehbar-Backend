from fastapi import APIRouter, Depends

from app.auth.dependencies import require_admin

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/ping")
def admin_ping(admin: dict = Depends(require_admin)) -> dict:
    return {"status": "ok", "role": admin.get("role")}
