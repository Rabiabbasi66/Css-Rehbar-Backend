import logging

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth as firebase_auth

from app.auth.types import TokenIdentity
from app.db import get_database
from app.errors import AppError
from app.services.firebase_auth import verify_firebase_id_token
from app.services.user_service import ensure_user

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(message: str = "Authentication required. Please log in.") -> AppError:
    return AppError(401, "UNAUTHENTICATED", message)


def get_token_identity(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> TokenIdentity:
    if (
        credentials is None
        or (credentials.scheme or "").lower() != "bearer"
        or not (credentials.credentials or "").strip()
    ):
        raise _unauthorized()

    id_token = credentials.credentials.strip()
    try:
        claims = verify_firebase_id_token(id_token)
    except firebase_auth.RevokedIdTokenError:
        raise _unauthorized("Your session was revoked. Please log in again.")
    except firebase_auth.ExpiredIdTokenError:
        raise _unauthorized("Your session has expired. Please log in again.")
    except (firebase_auth.InvalidIdTokenError, firebase_auth.UserDisabledError):
        raise _unauthorized("Invalid authentication token. Please log in again.")
    except firebase_auth.UserNotFoundError:
        raise _unauthorized("This account no longer exists. Please log in again.")
    except firebase_auth.CertificateFetchError:
        logger.exception("Could not fetch Firebase signing certificates")
        raise AppError(
            503,
            "AUTH_UNAVAILABLE",
            "Authentication service is temporarily unavailable. Please try again.",
        )
    except Exception:
        logger.exception("Unexpected error while verifying Firebase ID token")
        raise AppError(
            503,
            "AUTH_UNAVAILABLE",
            "Authentication service is temporarily unavailable. Please try again.",
        )

    if not isinstance(claims, dict):
        raise _unauthorized("Invalid authentication token. Please log in again.")

    raw_uid = claims.get("uid") or claims.get("user_id")
    if not isinstance(raw_uid, str) or not raw_uid.strip():
        raise _unauthorized("Invalid authentication token. Please log in again.")

    email = str(claims.get("email") or "").strip().lower()
    provider = ""
    firebase_claim = claims.get("firebase")
    if isinstance(firebase_claim, dict):
        provider = str(firebase_claim.get("sign_in_provider") or "")

    email_verified = bool(claims.get("email_verified")) or provider == "google.com"

    name = str(claims.get("name") or "").strip()
    if not name and email:
        name = email.split("@")[0]

    identity = TokenIdentity(
        uid=raw_uid.strip(),
        email=email,
        name=name or "Candidate",
        email_verified=email_verified,
        provider=provider,
    )

    settings = request.app.state.settings
    if settings.app_mode == "personal" and not settings.is_email_allowed(identity.email):
        raise AppError(
            403,
            "EMAIL_NOT_ALLOWED",
            "This app is in personal mode. This email is not on the allowed list.",
        )
    return identity


def get_current_user(
    identity: TokenIdentity = Depends(get_token_identity),
    db=Depends(get_database),
) -> dict:
    return ensure_user(db, identity)


def get_verified_user(user: dict = Depends(get_current_user)) -> dict:
    if not user.get("emailVerified"):
        raise AppError(
            403,
            "EMAIL_NOT_VERIFIED",
            "Please verify your email address before using study features.",
        )
    return user


def require_admin(user: dict = Depends(get_verified_user)) -> dict:
    if user.get("role") != "admin":
        raise AppError(403, "FORBIDDEN", "Admin role required for this operation.")
    return user
