from pymongo import MongoClient

from app.config import Settings
from app.services.firebase_auth import ensure_firebase_app


def check_mongodb(settings: Settings) -> str:
    uri = settings.mongodb_uri.get_secret_value().strip()
    if not uri or "<" in uri or ">" in uri:
        return "not_configured"

    client = MongoClient(
        uri,
        serverSelectionTimeoutMS=3000,
        connectTimeoutMS=3000,
        socketTimeoutMS=3000,
        appname="css-rehbar-api",
    )
    try:
        client.admin.command("ping")
        return "ok"
    except Exception as exc:
        return f"error: {type(exc).__name__}"
    finally:
        client.close()


def check_firebase(settings: Settings) -> str:
    try:
        app = ensure_firebase_app(settings)
        if settings.firebase_project_id and app.project_id != settings.firebase_project_id:
            return "error: project_mismatch"
        return "ok"
    except Exception as exc:
        return f"error: {type(exc).__name__}"


def run_readiness_checks(settings: Settings) -> dict[str, str]:
    return {
        "mongodb": check_mongodb(settings),
        "firebase": check_firebase(settings),
    }
