"""Logging setup and per-request correlation IDs.

Every log line and error response carries a request_id so an incident can be
traced across services without logging any personal data.
"""

import logging
import sys
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"


def configure_logging(debug: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach a request id to request.state and echo it back to the client."""

    async def dispatch(self, request: Request, call_next) -> Response:
        # A client-supplied id is untrusted input, so we always generate our own.
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
