import json
import logging

import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)


def ensure_firebase_app(settings: Settings | None = None):
    settings = settings or get_settings()
    try:
        return firebase_admin.get_app()
    except ValueError:
        pass

    cred_json = settings.firebase_service_account_json.get_secret_value().strip()
    cred_path = (settings.google_application_credentials or "").strip()
    options = {}
    if settings.firebase_project_id:
        options["projectId"] = settings.firebase_project_id
    if cred_json:
        try:
            cred = credentials.Certificate(json.loads(cred_json))
        except Exception:
            raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not valid service account JSON.") from None
        return firebase_admin.initialize_app(cred, options or None)
    if cred_path:
        cred = credentials.Certificate(cred_path)
        return firebase_admin.initialize_app(cred, options or None)
    return firebase_admin.initialize_app(options=options or None)


def verify_firebase_id_token(id_token: str) -> dict:
    app = ensure_firebase_app()
    return firebase_auth.verify_id_token(id_token, app=app, check_revoked=True)
