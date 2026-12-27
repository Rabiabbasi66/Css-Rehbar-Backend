import re

from fastapi import APIRouter, Depends, Query, Response

from app.auth.dependencies import get_verified_user
from app.db import get_database
from app.services.content_service import (
    get_past_paper_document,
    list_past_papers,
    read_past_paper_file,
    serialize_past_paper,
)
from app.services.file_storage import FileStorage, get_file_storage
from app.services.past_questions import list_questions_for_paper

router = APIRouter(tags=["past-papers"])


def _safe_header_filename(value: str, fallback: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._ -]', "_", (value or "").strip())
    return cleaned[:180] or fallback


@router.get("/past-papers")
def get_past_papers(
    subject: str = Query(default="All"),
    year: str = Query(default="All"),
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    return {"papers": list_past_papers(db, subject=subject, year=year)}


@router.get("/past-papers/{paper_id}/questions")
def get_past_paper_questions(
    paper_id: str,
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    document = get_past_paper_document(db, paper_id)
    return {
        "paper": serialize_past_paper(document),
        "questions": list_questions_for_paper(db, paper_id),
    }


@router.get("/past-papers/{paper_id}/file")
def get_past_paper_file(
    paper_id: str,
    download: bool = Query(default=False),
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
    storage: FileStorage = Depends(get_file_storage),
) -> Response:
    data, document = read_past_paper_file(db, storage, paper_id)
    filename = _safe_header_filename(
        document.get("fileName") or "", f"{paper_id}.pdf"
    )
    disposition = "attachment" if download else "inline"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
