import logging
import re

from app.data.curriculum_seed import CURRICULUM_SEED, CURRICULUM_SEED_KEY
from app.data.subjects import find_subject_by_title, list_all_subjects
from app.services.content_service import list_approved_mcqs
from app.services.syllabus_topics import SYLLABUS_TOPICS_COLLECTION

logger = logging.getLogger(__name__)

APPROVED_TOPIC_PREFIX = "approved-topic-"
SYLLABUS_TOPIC_PREFIX = "syllabus-"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug or "subject"


def _approved_topic(mcqs: list[dict]) -> dict:
    return {
        "id": "approved-topic-admin",
        "title": "Approved Practice MCQs",
        "lessons": [
            {
                "id": "approved-lesson-admin",
                "title": "Admin-Approved Practice MCQs",
                "duration": "5 min quiz",
                "summary": "Practice questions reviewed and approved by the CSS Rehbar admin team.",
                "keyPoints": [
                    "Every question in this lesson was reviewed and approved before appearing for students.",
                    "Questions cover the subject selected by the reviewing admin.",
                ],
                "quiz": [
                    {
                        "id": f"admin-{mcq['id']}",
                        "prompt": mcq["prompt"],
                        "options": mcq["options"],
                        "correctIndex": mcq["correctIndex"],
                        "explanation": (
                            f"Correct answer: {mcq['options'][mcq['correctIndex']]}"
                            if 0 <= mcq.get("correctIndex", -1) < len(mcq.get("options", []))
                            else ""
                        ),
                    }
                    for mcq in mcqs
                ],
            }
        ],
    }


def _merge_approved_mcqs(subjects: list[dict], approved_mcqs: list[dict]) -> None:
    grouped: dict[str, tuple[dict | None, list[dict]]] = {}
    for mcq in approved_mcqs:
        subject_title = mcq.get("subject") or ""
        if subject_title not in grouped:
            grouped[subject_title] = (find_subject_by_title(subject_title), [])
        grouped[subject_title][1].append(mcq)

    for subject_title, (subject_record, mcqs) in grouped.items():
        if not mcqs:
            continue
        slug = _slugify(subject_title)
        target_id = subject_record["id"] if subject_record else f"admin-subject-{slug}"
        target = next((subject for subject in subjects if subject["id"] == target_id), None)
        if target is None:
            target = {
                "id": f"admin-subject-{slug}",
                "code": (subject_record or {}).get("code") or "ADMIN",
                "title": subject_title,
                "topics": [],
            }
            subjects.append(target)
        topic_id = f"{APPROVED_TOPIC_PREFIX}{slug}"
        topic = next((item for item in target["topics"] if item.get("id") == topic_id), None)
        if topic is None:
            topic = {**_approved_topic([]), "id": topic_id}
            target["topics"].append(topic)
        lesson = topic["lessons"][0]
        existing_ids = {question.get("id") for question in lesson["quiz"]}
        for mcq in mcqs:
            question_id = f"admin-{mcq['id']}"
            if question_id not in existing_ids:
                lesson["quiz"].append(
                    _approved_topic([mcq])["lessons"][0]["quiz"][0]
                )
                existing_ids.add(question_id)


def _syllabus_draft_topic(doc: dict) -> dict:
    """Render one ``syllabus_topics`` doc as a draft curriculum topic."""
    topic_id = doc.get("_id") or doc.get("id")
    title = doc.get("title") or "Untitled syllabus topic"
    number = doc.get("topicNumber") or ""
    paper = doc.get("paper") or ""
    label = f"{number}. {title}" if number else title
    return {
        "id": f"{SYLLABUS_TOPIC_PREFIX}{topic_id}",
        "title": label,
        "status": "draft",
        "source": "syllabus",
        "paper": paper,
        "lessons": [
            {
                "id": f"{SYLLABUS_TOPIC_PREFIX}{topic_id}-outline",
                "title": f"Official syllabus outline — {paper or 'FPSC'}",
                "duration": "draft",
                "summary": doc.get("text") or "",
                "keyPoints": [],
                "quiz": [],
            }
        ],
    }


def _merge_syllabus_drafts(db, subjects: list[dict]) -> None:
    """Append official syllabus topics as draft topics, read-time only.

    Nothing is written to ``curriculum_subjects`` — the merge happens on
    every read so reseeding the curriculum can never wipe the drafts.
    """
    try:
        docs = list(
            db[SYLLABUS_TOPICS_COLLECTION]
            .find({"kind": "topic"})
            .sort("_id", 1)
        )
    except Exception:
        logger.exception("Failed to load syllabus topics")
        return
    if not docs:
        return

    canonical = {s["title"]: s for s in list_all_subjects()}
    by_subject: dict[str, list[dict]] = {}
    for doc in docs:
        by_subject.setdefault(doc.get("subject") or "", []).append(doc)

    for subject_title, topic_docs in by_subject.items():
        if not subject_title:
            continue
        target = next(
            (s for s in subjects if (s.get("title") or "").lower() == subject_title.lower()),
            None,
        )
        if target is None:
            record = canonical.get(subject_title) or {}
            target = {
                "id": record.get("id") or f"subject-{_slugify(subject_title)}",
                "code": record.get("code") or "",
                "title": subject_title,
                "topics": [],
            }
            subjects.append(target)
        existing_ids = {t.get("id") for t in target.get("topics", [])}
        for doc in topic_docs:
            draft = _syllabus_draft_topic(doc)
            if draft["id"] in existing_ids:
                continue
            target.setdefault("topics", []).append(draft)
            existing_ids.add(draft["id"])


STUDY_NOTES_COLLECTION = "study_notes"


def _merge_study_notes(
    db, subjects: list[dict], *, include_personal_only: bool = True
) -> None:
    """Append AI-drafted study notes to their syllabus draft topics.

    Read-time merge only — ``curriculum_subjects`` is never written, so
    reseeding cannot wipe drafts. Notes with ``status: "not_found"`` are
    shown as honest gaps; ``ai_draft`` notes carry citations.
    ``personal_only``-scoped notes are excluded in production mode.
    """
    query: dict = {}
    if not include_personal_only:
        query["sourceScope"] = {"$ne": "personal_only"}
    try:
        notes = list(db[STUDY_NOTES_COLLECTION].find(query).sort("_id", 1))
    except Exception:
        logger.exception("Failed to load study notes")
        notes = []
    by_topic = {note.get("topicId"): note for note in notes}
    for subject in subjects:
        for topic in subject.get("topics", []):
            topic_id = (topic.get("id") or "").removeprefix(SYLLABUS_TOPIC_PREFIX)
            is_syllabus_topic = (topic.get("id") or "").startswith(SYLLABUS_TOPIC_PREFIX)
            note = by_topic.get(topic_id) if is_syllabus_topic else None
            if is_syllabus_topic:
                topic["lessonState"] = (
                    note.get("status") if note else "none"
                ) or "none"
            if note is None:
                continue
            lesson_id = f"note-{topic_id}"
            lessons = topic.setdefault("lessons", [])
            if any(l.get("id") == lesson_id for l in lessons):
                continue
            if note.get("status") == "ai_draft":
                citations = [
                    {
                        "title": c.get("title") or c.get("url") or "",
                        "year": c.get("year"),
                    }
                    for c in (note.get("citations") or [])[:6]
                ]
                citation_text = ", ".join(
                    f"{c['title']} ({c['year']})" if c.get("year") else c["title"]
                    for c in citations
                    if c["title"]
                )
                suffix = f" — sources: {citation_text}" if citation_text else ""
                lessons.append(
                    {
                        "id": lesson_id,
                        "title": f"AI draft notes — {note.get('topicTitle') or topic.get('title')}",
                        "duration": "ai_draft",
                        "summary": (note.get("body") or "")[:2000] + suffix,
                        "keyPoints": list(note.get("keyPoints") or []),
                        "quiz": [],
                        "noteStatus": "ai_draft",
                        "needsScholarReview": bool(note.get("needsScholarReview")),
                        "needsHumanReview": bool(note.get("needsHumanReview")),
                        "mayBeOutdated": bool(note.get("mayBeOutdated")),
                        "freshnessNote": note.get("freshnessNote") or "",
                        "sources": citations,
                    }
                )
            else:
                lessons.append(
                    {
                        "id": lesson_id,
                        "title": f"Study notes — {note.get('topicTitle') or topic.get('title')}",
                        "duration": "not found",
                        "summary": "No allowed free source covers this topic yet — marked 'not found' rather than guessed.",
                        "keyPoints": [],
                        "quiz": [],
                        "noteStatus": "not_found",
                    }
                )


def seed_curriculum(db) -> dict:
    """Upsert the default curriculum into MongoDB without touching other subjects."""
    upserted = 0
    seed_ids = []
    for order, subject in enumerate(CURRICULUM_SEED):
        seed_ids.append(subject["id"])
        db.curriculum_subjects.replace_one(
            {"_id": subject["id"]},
            {
                "_id": subject["id"],
                "seedKey": CURRICULUM_SEED_KEY,
                "order": order,
                **{key: value for key, value in subject.items() if key != "id"},
            },
            upsert=True,
        )
        upserted += 1

    removed = db.curriculum_subjects.delete_many(
        {"seedKey": CURRICULUM_SEED_KEY, "_id": {"$nin": seed_ids}}
    ).deleted_count
    return {"subjects": upserted, "removed": removed}


CURRENT_AFFAIRS_SUBJECT = "Current Affairs"


def list_current_affairs(db, *, include_personal_only: bool = True) -> list[dict]:
    """Current-affairs items built only from real dated official sources.

    Each item is an AI-drafted ``study_notes`` document for the Current
    Affairs subject that cites at least one source with a publication year.
    ``personal_only``-scoped notes are included only in personal mode.
    No MCQs are invented — ``mcqs`` stays empty until a verified question
    pipeline exists.
    """
    query = {"subject": CURRENT_AFFAIRS_SUBJECT, "status": "ai_draft"}
    if not include_personal_only:
        query["sourceScope"] = {"$ne": "personal_only"}
    try:
        notes = list(
            db[STUDY_NOTES_COLLECTION]
            .find(query)
            .sort([("updatedAt", -1), ("_id", 1)])
            .limit(20)
        )
    except Exception:
        logger.exception("Failed to load current affairs notes")
        from app.errors import AppError

        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )
    articles = []
    for note in notes:
        dated = [c for c in (note.get("citations") or []) if c.get("year")]
        if not dated:
            continue
        first = dated[0]
        articles.append(
            {
                "id": str(note.get("_id") or ""),
                "title": note.get("title") or note.get("topicTitle") or "Current affairs note",
                "source": first.get("title") or first.get("url") or "Official source",
                "date": str(first.get("year")),
                "category": note.get("paper") or CURRENT_AFFAIRS_SUBJECT,
                "summary": (note.get("body") or "")[:600],
                "keyAngles": [str(p) for p in (note.get("keyPoints") or [])[:5]],
                "mcqs": [],
            }
        )
    return articles


def list_curriculum(db, *, include_personal_only: bool = True) -> list[dict]:
    try:
        documents = list(db.curriculum_subjects.find({}).sort("order", 1))
    except Exception:
        logger.exception("Failed to load curriculum")
        from app.errors import AppError

        raise AppError(
            503,
            "DATABASE_UNAVAILABLE",
            "The database is temporarily unavailable. Please try again.",
        )

    subjects = []
    for document in documents:
        subject = {
            "id": document.get("id") or document.get("_id"),
            "code": document.get("code") or "",
            "title": document.get("title") or "",
            "topics": document.get("topics") if isinstance(document.get("topics"), list) else [],
        }
        subjects.append(subject)
    _merge_approved_mcqs(subjects, list_approved_mcqs(db))
    _merge_syllabus_drafts(db, subjects)
    _merge_study_notes(db, subjects, include_personal_only=include_personal_only)
    return subjects
