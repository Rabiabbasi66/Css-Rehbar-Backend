import logging

from fastapi import APIRouter, Request, Response, status

from app.services.health_checks import run_readiness_checks

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


@router.get("/health")
def health(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
    }


@router.get("/health/ready")
def health_ready(request: Request, response: Response) -> dict:
    settings = request.app.state.settings
    checks = run_readiness_checks(settings)
    ready = all(result == "ok" for result in checks.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    payload = {
        "status": "ok" if ready else "degraded",
        "service": settings.app_name,
        "environment": settings.environment,
    }
    if settings.is_production:
        if not ready:
            logger.warning("Readiness degraded: %s", checks)
    else:
        payload["checks"] = checks
    return payload
