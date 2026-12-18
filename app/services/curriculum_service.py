import logging

from app.data.curriculum_seed import CURRICULUM_SEED, CURRICULUM_SEED_KEY

logger = logging.getLogger(__name__)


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


def list_curriculum(db) -> list[dict]:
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
    return subjects
