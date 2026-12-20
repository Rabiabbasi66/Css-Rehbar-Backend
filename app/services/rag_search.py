"""RAG retrieval over the ``rag_chunks`` Atlas vector index.

Rules enforced here (not optional):

- ``kind="lesson"`` chunks are excluded unless ``include_lessons=True``
  — AI-draft lessons are never retrieval evidence by default and must
  never feed MCQ generation/verification.
- ``kind="past_question"`` chunks are exam-style examples only; callers
  must not treat them as answer sources (documented contract).
- ``APP_MODE=production`` never returns ``use_scope="personal_only"``.
- ``textKind="ocr"`` chunks are excluded unless ``include_ocr=True``.
"""

from __future__ import annotations

from app.services import gemini_client

RAG_CHUNKS_COLLECTION = "rag_chunks"
RAG_INDEX_NAME = "rag_chunks_vector"

ALLOWED_KINDS = {"syllabus", "mpt", "past_question", "source", "lesson"}


def build_vector_search_pipeline(
    *,
    query_vector: list[float],
    index_name: str = RAG_INDEX_NAME,
    k: int = 5,
    subject: str | None = None,
    year: int | None = None,
    kind: str | None = None,
    include_lessons: bool = False,
    app_mode: str = "personal",
    source_id: str | None = None,
) -> list[dict]:
    """Build the ``$vectorSearch`` aggregation for ``rag_chunks``.

    ``textKind="ocr"`` cannot be a pre-filter (not an index filter
    field), so OCR chunks are removed in Python after over-fetching —
    see :func:`search_rag`.
    """
    flt: dict = {}
    if subject:
        flt["subject"] = subject
    if year is not None:
        flt["year"] = int(year)
    if source_id:
        flt["sourceId"] = source_id
    if kind:
        flt["kind"] = kind
    clauses: list[dict] = []
    if not include_lessons and kind != "lesson":
        clauses.append({"kind": {"$ne": "lesson"}})
    if app_mode == "production":
        clauses.append({"use_scope": {"$ne": "personal_only"}})
    if clauses:
        flt["$and"] = clauses

    num_candidates = max(k * 10, 50)
    return [
        {
            "$vectorSearch": {
                "index": index_name,
                "path": "embedding",
                "queryVector": query_vector,
                "numCandidates": num_candidates,
                "limit": max(k * 5, 25),
                **({"filter": flt} if flt else {}),
            }
        },
        {
            "$project": {
                "text": 1,
                "kind": 1,
                "subject": 1,
                "year": 1,
                "sourceId": 1,
                "sourceTitle": 1,
                "url": 1,
                "page": 1,
                "use_scope": 1,
                "dated": 1,
                "textKind": 1,
                "language": 1,
                "topicId": 1,
                "noteId": 1,
                "score": {"$meta": "vectorSearchScore"},
            }
        },
    ]


def _result(doc: dict) -> dict:
    return {
        "text": doc.get("text") or "",
        "kind": doc.get("kind"),
        "subject": doc.get("subject"),
        "year": doc.get("year"),
        "sourceId": doc.get("sourceId"),
        "sourceTitle": doc.get("sourceTitle"),
        "url": doc.get("url"),
        "page": doc.get("page"),
        "use_scope": doc.get("use_scope"),
        "dated": bool(doc.get("dated")),
        "textKind": doc.get("textKind"),
        "language": doc.get("language"),
        "topicId": doc.get("topicId"),
        "noteId": doc.get("noteId"),
        "score": doc.get("score"),
    }


def search_rag(
    db,
    *,
    query: str,
    query_vector: list[float],
    k: int = 5,
    subject: str | None = None,
    year: int | None = None,
    kind: str | None = None,
    include_lessons: bool = False,
    include_ocr: bool = False,
    app_mode: str = "personal",
    source_id: str | None = None,
    index_name: str = RAG_INDEX_NAME,
) -> list[dict]:
    """Run vector search and return cleaned, policy-filtered results."""
    effective_lessons = include_lessons or kind == "lesson"
    pipeline = build_vector_search_pipeline(
        query_vector=query_vector,
        index_name=index_name,
        k=k,
        subject=subject,
        year=year,
        kind=kind,
        include_lessons=effective_lessons,
        app_mode=app_mode,
        source_id=source_id,
    )
    docs = list(db[RAG_CHUNKS_COLLECTION].aggregate(pipeline))
    out = []
    for doc in docs:
        # post-filters for fields that are not index filter fields
        if not include_ocr and doc.get("textKind") == "ocr":
            continue
        if not effective_lessons and doc.get("kind") == "lesson":
            continue
        if app_mode == "production" and doc.get("use_scope") == "personal_only":
            continue
        out.append(_result(doc))
        if len(out) >= k:
            break
    return out


def embed_query(
    *,
    api_key: str,
    model: str,
    query: str,
    output_dimensionality: int,
) -> list[float]:
    """Embed a search query with the RETRIEVAL_QUERY task type."""
    vectors = gemini_client.embed_texts_batch(
        api_key=api_key,
        model=model,
        texts=[query],
        task_type="RETRIEVAL_QUERY",
        output_dimensionality=output_dimensionality,
    )
    return vectors[0]
