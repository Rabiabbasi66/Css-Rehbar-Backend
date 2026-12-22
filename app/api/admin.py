from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status

from app.auth.dependencies import require_admin
from app.db import get_database
from app.services.content_service import (
    McqCreate,
    McqDecision,
    admin_content,
    create_mcq,
    create_past_paper,
    list_pending_mcqs,
    review_mcq,
)
from app.services.file_storage import FileStorage, get_file_storage

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/ping")
def admin_ping(admin: dict = Depends(require_admin)) -> dict:
    return {"status": "ok", "role": admin.get("role")}


@router.get("/content")
def get_admin_content(
    admin: dict = Depends(require_admin),
    db=Depends(get_database),
) -> dict:
    return admin_content(db)


@router.post("/past-papers", status_code=status.HTTP_201_CREATED)
async def upload_past_paper(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(...),
    subject: str = Form(...),
    year: str = Form(...),
    admin: dict = Depends(require_admin),
    db=Depends(get_database),
    storage: FileStorage = Depends(get_file_storage),
) -> dict:
    settings = request.app.state.settings
    max_pdf_bytes = settings.max_pdf_bytes
    data = await file.read(max_pdf_bytes + 1)
    await file.close()
    return create_past_paper(
        db,
        storage,
        file_name=file.filename or "",
        content_type=file.content_type or "",
        data=data,
        title=title,
        subject=subject,
        year=year,
        uploaded_by=str(admin.get("uid") or admin.get("_id") or ""),
        max_pdf_bytes=max_pdf_bytes,
    )


@router.get("/mcqs/pending")
def get_pending_mcqs(
    admin: dict = Depends(require_admin),
    db=Depends(get_database),
) -> dict:
    return {"mcqs": list_pending_mcqs(db)}


@router.post("/mcqs", status_code=status.HTTP_201_CREATED)
def create_admin_mcq(
    payload: McqCreate,
    admin: dict = Depends(require_admin),
    db=Depends(get_database),
) -> dict:
    return create_mcq(
        db,
        payload,
        created_by=str(admin.get("uid") or admin.get("_id") or ""),
    )


@router.patch("/mcqs/{mcq_id}")
def review_admin_mcq(
    mcq_id: str,
    payload: McqDecision,
    admin: dict = Depends(require_admin),
    db=Depends(get_database),
) -> dict:
    return review_mcq(
        db,
        mcq_id,
        payload.decision,
        reviewed_by=str(admin.get("uid") or admin.get("_id") or ""),
    )
