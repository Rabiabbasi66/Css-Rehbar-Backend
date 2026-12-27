import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.admin import router as admin_router
from app.api.curriculum import router as curriculum_router
from app.api.current_affairs import router as current_affairs_router
from app.api.health import router as health_router
from app.api.me import router as me_router
from app.api.notebook import router as notebook_router
from app.api.past_papers import router as past_papers_router
from app.api.rag import router as rag_router
from app.api.study_plan import router as study_plan_router
from app.api.tests import router as tests_router
from app.config import Settings, get_settings
from app.errors import AppError, error_body
from app.services.rate_limit import enforce_rate_limit

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_BYTES = 64 * 1024


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = []
        for err in exc.errors():
            location = ".".join(
                str(part)
                for part in err.get("loc", ())
                if part not in ("body", "query", "path", "header", "cookie")
            )
            fields.append(
                {
                    "field": location or "request",
                    "message": err.get("msg", "Invalid value."),
                }
            )
        return JSONResponse(
            status_code=422,
            content=error_body(
                "VALIDATION_ERROR",
                "Please check the submitted fields.",
                {"fields": fields},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = {
            404: ("NOT_FOUND", "The requested resource was not found."),
            405: ("METHOD_NOT_ALLOWED", "That method is not allowed for this endpoint."),
        }.get(exc.status_code, ("HTTP_ERROR", "The request could not be completed."))
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(code, message),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server error")
        return JSONResponse(
            status_code=500,
            content=error_body(
                "INTERNAL_ERROR",
                "An unexpected error occurred. Please try again.",
            ),
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    docs_enabled = not settings.is_production
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    app.state.settings = settings

    @app.middleware("http")
    async def guard_request(request: Request, call_next):
        is_pdf_upload = (
            request.method == "POST"
            and request.url.path.rstrip("/") == "/api/admin/past-papers"
        )

        if settings.rate_limit_enabled and request.url.path.startswith("/api/"):
            forwarded = request.headers.get("x-forwarded-for", "")
            client_ip = forwarded.split(",")[0].strip()
            if not client_ip:
                client_ip = request.client.host if request.client else "unknown"
            if is_pdf_upload:
                bucket, spec = "admin-upload", settings.rate_limit_admin_upload
            elif request.method in ("POST", "PUT", "PATCH", "DELETE"):
                bucket, spec = "write", settings.rate_limit_write
            else:
                bucket, spec = "default", settings.rate_limit_default
            try:
                enforce_rate_limit(f"{bucket}:{client_ip}", spec)
            except AppError as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content=error_body(exc.code, exc.message, exc.details),
                    headers={"Retry-After": "60"},
                )

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            raw_length = request.headers.get("content-length")
            if raw_length:
                try:
                    content_length = int(raw_length)
                except ValueError:
                    content_length = 0
                max_body_bytes = MAX_REQUEST_BODY_BYTES
                if is_pdf_upload:
                    max_body_bytes = settings.max_pdf_bytes + 64 * 1024
                if content_length > max_body_bytes:
                    max_mb = settings.max_pdf_bytes / (1024 * 1024)
                    message = (
                        f"PDF is too large. Maximum allowed size is {max_mb:g} MB."
                        if is_pdf_upload
                        else "Request body is too large."
                    )
                    return JSONResponse(
                        status_code=413,
                        content=error_body("PAYLOAD_TOO_LARGE", message),
                    )
        return await call_next(request)

    # Added last so CORS headers are present on middleware error responses (401/413/429).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    _register_exception_handlers(app)
    app.include_router(health_router, prefix="/api")
    app.include_router(me_router, prefix="/api")
    app.include_router(admin_router, prefix="/api")
    app.include_router(study_plan_router, prefix="/api")
    app.include_router(curriculum_router, prefix="/api")
    app.include_router(current_affairs_router, prefix="/api")
    app.include_router(notebook_router, prefix="/api")
    app.include_router(past_papers_router, prefix="/api")
    app.include_router(tests_router, prefix="/api")
    app.include_router(rag_router, prefix="/api")
    return app


app = create_app()
