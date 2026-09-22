"""Domain exceptions and global exception handlers.

Handlers return generic, non-leaking messages: internal details (stack traces,
SQL errors, provider responses) must never reach an API client.
"""

import logging
import uuid

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class DocFlowError(Exception):
    """Base class for expected, domain-level failures."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    message: str = "Request could not be processed."

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class NotFoundError(DocFlowError):
    status_code = status.HTTP_404_NOT_FOUND
    message = "Resource not found."


class PermissionDeniedError(DocFlowError):
    status_code = status.HTTP_403_FORBIDDEN
    message = "You do not have access to this resource."


class ConsentRequiredError(DocFlowError):
    status_code = status.HTTP_403_FORBIDDEN
    message = "Valid employee consent is required for this action."


def _error_response(status_code: int, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "request_id": request_id}},
    )


def register_exception_handlers(app: FastAPI) -> None:
    # Imported here to avoid a circular import at module load.
    from app.api.deps import AuthenticationError, CsrfError
    from app.core.rate_limit import RateLimitExceeded, rate_limit_exception_handler

    app.add_exception_handler(RateLimitExceeded, rate_limit_exception_handler)

    @app.exception_handler(AuthenticationError)
    async def _auth_error(request: Request, exc: AuthenticationError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        response = _error_response(exc.status_code, exc.message, request_id)
        # RFC 6750: a 401 must say how to authenticate.
        response.headers["WWW-Authenticate"] = 'Bearer realm="DocFlow API"'
        return response

    @app.exception_handler(DocFlowError)
    async def _domain_error(request: Request, exc: DocFlowError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        return _error_response(exc.status_code, exc.message, request_id)

    @app.exception_handler(CsrfError)
    def _csrf_error(request: Request, exc: CsrfError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        return _error_response(exc.status_code, exc.message, request_id)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return _error_response(exc.status_code, detail, request_id)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        # Field names and reasons are safe to return; raw input values are not.
        details = [
            {"field": ".".join(str(p) for p in err["loc"][1:]), "reason": err["msg"]}
            for err in exc.errors()
        ]
        # Logged because a 422 previously left NO server-side trace at all:
        # asking "what did the logs say" about a rejected request had no
        # answer, and the interface only showed "Invalid request payload."
        #
        # Fields and reasons only. The submitted values are not logged and
        # must not be - this is a path that carries employee names, emails and
        # phone numbers, and a rejected request is no less personal than an
        # accepted one.
        logger.info(
            "Rejected %s %s: %s",
            request.method,
            request.url.path,
            "; ".join(f"{d['field']}: {d['reason']}" for d in details) or "no detail",
            extra={"request_id": request_id},
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "message": "Invalid request payload.",
                    "request_id": request_id,
                    "details": details,
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
        # Log the full error server-side, return nothing revealing to the client.
        logger.exception("Unhandled error", extra={"request_id": request_id})
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "An internal error occurred.",
            request_id,
        )
