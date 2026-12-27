"""RAG search endpoint — verified users only.

``GET /api/rag/search`` runs a vector search over ``rag_chunks``.
``kind="lesson"`` chunks (AI drafts) are excluded unless
``include_lessons=true``; ``APP_MODE=production`` never returns
``personal_only`` chunks; OCR chunks are excluded unless
``include_ocr=true``.
"""

from fastapi import APIRouter, Depends, Query

from app.auth.dependencies import get_verified_user
from app.config import get_settings
from app.db import get_database
from app.errors import AppError
from app.services import gemini_client, rag_search

router = APIRouter(tags=["rag"])


@router.get("/rag/search")
def rag_search_endpoint(
    q: str = Query(..., min_length=2, max_length=2000),
    subject: str | None = Query(default=None, max_length=200),
    year: int | None = Query(default=None, ge=1900, le=2100),
    kind: str | None = Query(default=None),
    k: int = Query(default=5, ge=1, le=20),
    include_lessons: bool = Query(default=False),
    include_ocr: bool = Query(default=False),
    user: dict = Depends(get_verified_user),
    db=Depends(get_database),
) -> dict:
    settings = get_settings()
    if kind and kind not in rag_search.ALLOWED_KINDS:
        raise AppError(
            400, "INVALID_KIND",
            f"kind must be one of {sorted(rag_search.ALLOWED_KINDS)}",
        )
    api_key = settings.gemini_api_key.get_secret_value()
    if not api_key:
        raise AppError(
            503, "EMBEDDINGS_UNAVAILABLE",
            "Search embeddings are not configured on this server.",
        )
    try:
        vector = rag_search.embed_query(
            api_key=api_key,
            model=settings.gemini_embedding_model,
            query=q,
            output_dimensionality=settings.rag_vector_dims,
        )
    except gemini_client.GeminiError as exc:
        raise AppError(
            503, "EMBEDDINGS_UNAVAILABLE",
            "Embedding service is temporarily unavailable. Please try again.",
        ) from exc
    results = rag_search.search_rag(
        db,
        query=q,
        query_vector=vector,
        k=k,
        subject=subject,
        year=year,
        kind=kind,
        include_lessons=include_lessons,
        include_ocr=include_ocr,
        app_mode=settings.app_mode,
    )
    return {"query": q, "results": results, "count": len(results)}
