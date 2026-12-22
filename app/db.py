import logging
import os
from datetime import timezone

from pymongo import MongoClient

from app.config import get_settings

E2E_TEST_DATABASE = "css_rehbar_test"

logger = logging.getLogger(__name__)

_client: MongoClient | None = None
_indexes_initialized = False


def _split_dns_servers(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        parts = value.replace(";", ",").split(",")
    else:
        parts = value
    return [str(part).strip() for part in parts if str(part).strip()]


def _system_dns_nameservers() -> list[str]:
    try:
        from dns.resolver import Resolver

        return _split_dns_servers(Resolver().nameservers)
    except Exception:
        return []


def _ordered_dns_nameservers(settings) -> list[str]:
    ordered: list[str] = []
    for group in (
        _split_dns_servers(getattr(settings, "mongodb_dns_servers", "")),
        _system_dns_nameservers(),
        _split_dns_servers(getattr(settings, "mongodb_dns_fallback_servers", "")),
    ):
        for server in group:
            if server not in ordered:
                ordered.append(server)
    return ordered


def _mongodb_dns_resolver(settings, uri: str):
    if not uri.lower().startswith("mongodb+srv://"):
        return None
    nameservers = _ordered_dns_nameservers(settings)
    if not nameservers:
        return None
    try:
        import dns.resolver
    except ImportError:
        logger.warning("dnspython is unavailable; MongoDB SRV DNS fallback is disabled.")
        return None
    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = nameservers
    return resolver


def get_client() -> MongoClient:
    global _client
    if _client is None:
        settings = get_settings()
        uri = settings.mongodb_uri.get_secret_value().strip()
        if not uri or "<" in uri or ">" in uri:
            raise RuntimeError("MongoDB is not configured.")
        dns_resolver = _mongodb_dns_resolver(settings, uri)
        if dns_resolver is not None:
            import dns.resolver as dns_resolver_module

            dns_resolver_module.default_resolver = dns_resolver
        _client = MongoClient(
            uri,
            serverSelectionTimeoutMS=settings.mongodb_server_selection_timeout_ms,
            connectTimeoutMS=settings.mongodb_connect_timeout_ms,
            socketTimeoutMS=settings.mongodb_socket_timeout_ms,
            maxPoolSize=20,
            tz_aware=True,
            tzinfo=timezone.utc,
            appname="css-rehbar-api",
        )
    return _client


def ensure_indexes(db) -> None:
    global _indexes_initialized
    if _indexes_initialized:
        return
    db.users.create_index("email", unique=True, name="unique_user_email")
    db.study_plans.create_index("uid", name="study_plan_uid")
    db.mistakes.create_index("uid", name="mistake_uid")
    db.mistakes.create_index(
        [("uid", 1), ("questionId", 1)], unique=True, name="unique_user_mistake"
    )
    db.bookmarks.create_index("uid", name="bookmark_uid")
    db.bookmarks.create_index(
        [("uid", 1), ("itemId", 1)], unique=True, name="unique_user_bookmark"
    )
    db.curriculum_subjects.create_index("order", name="curriculum_order")
    db.past_papers.create_index(
        [("subject", 1), ("year", 1), ("uploadedAt", -1)], name="past_paper_filters"
    )
    db.admin_mcqs.create_index(
        [("status", 1), ("createdAt", 1)], name="mcq_status_created"
    )
    db.exam_attempts.create_index("uid", name="exam_attempt_uid")
    db.exam_attempts.create_index(
        [("uid", 1), ("examType", 1), ("status", 1)], name="exam_attempt_user_type_status"
    )
    db.weak_areas.create_index("uid", unique=True, name="unique_weak_areas_uid")
    _indexes_initialized = True


def get_database():
    settings = get_settings()
    if os.environ.get("CSS_REHBAR_E2E") == "1" and settings.mongodb_db_name != E2E_TEST_DATABASE:
        raise RuntimeError(
            f"E2E runs must use the {E2E_TEST_DATABASE} database, not {settings.mongodb_db_name}."
        )
    db = get_client()[settings.mongodb_db_name]
    ensure_indexes(db)
    return db


def close_client() -> None:
    global _client, _indexes_initialized
    if _client is not None:
        _client.close()
    _client = None
    _indexes_initialized = False
