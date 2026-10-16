"""FastAPI application factory for the DocFlow API."""

import logging

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.deps import CSRF_HEADER
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import RequestIDMiddleware, configure_logging
from app.core.security_headers import SecurityHeadersMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(debug=settings.DEBUG)
    _warn_about_degraded_email()
    yield


def _warn_about_degraded_email() -> None:
    """Say so, on every start, when mail is restricted to one address.

    Logged here rather than in Settings because validators run at import,
    before logging is configured - a warning raised there would go nowhere.

    Every start, not once: a deployment that has been running for a month is
    exactly the one whose operator has forgotten, and the startup log is
    where somebody looks when email "stops working" for a colleague who was
    never going to receive anything.

    The address is masked. It is still somebody's address, and the rule
    against personal data in logs does not have an exception for the
    operator's own.
    """
    allowed = settings.UNSAFE_STAGING_EMAIL_RECIPIENT.strip()
    if not allowed:
        return

    from app.core.hashing import normalize_email
    from app.services.notifications import mask_email

    logging.getLogger(__name__).warning(
        "EMAIL IS RESTRICTED: this deployment will deliver mail ONLY to %s "
        "and will refuse every other recipient. Consent requests, invitations "
        "and password resets to anybody else will fail. This is "
        "UNSAFE_STAGING_EMAIL_RECIPIENT; clear it and verify a sending domain "
        "before anyone else uses this deployment.",
        mask_email(normalize_email(allowed)),
    )


def create_app() -> FastAPI:
    app = FastAPI(
        title=f"{settings.APP_NAME} API",
        version="0.1.0",
        # The built-in docs route is always disabled: it loads Swagger UI from a
        # public CDN, which the Content-Security-Policy refuses (correctly). A
        # self-hosted equivalent is registered below for non-production.
        docs_url=None,
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
        lifespan=lifespan,
    )

    # Middleware order matters: the last added runs first on the request.
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.BACKEND_CORS_ORIGINS,  # explicit origins, never "*"
        allow_credentials=True,
        # Every verb the API actually serves must be listed. PUT was missing
        # while two routes used it, and Starlette answers such a preflight
        # with 400 "Disallowed method" - which a browser reports only as a
        # generic network failure, so the portal said "we couldn't reach the
        # service" about an endpoint that was running and correct. Kept
        # explicit rather than derived from the routes, because widening what
        # a browser may call should be a decision; a conformance test pins the
        # list against the app's own routes (see test_auth.py).
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        # CSRF_HEADER is imported rather than spelled out: the portal sends it
        # on every request, and a preflight naming a header that is not in
        # this list is refused with "Disallowed CORS headers" - a 400 the
        # browser reports only as a generic CORS failure.
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", CSRF_HEADER],
        # Content-Disposition is not a CORS-safelisted response header, so
        # without this the portal reads null and has to invent a filename.
        # The server names the download deliberately - from the document type,
        # never from the name the releasing company uploaded, because those
        # routinely contain the employee's own name. Exposing the header keeps
        # that decision in one place instead of copying the rule into the
        # browser, where it would drift.
        expose_headers=["Content-Disposition"],
        max_age=600,
    )
    if settings.ALLOWED_HOSTS:
        # Blocks Host-header spoofing. Driven by configuration rather than a
        # literal: the previous value, "*.onrender.com", accepted every other
        # Render customer's hostname, which is most of the point of Host
        # validation given away. Production cannot start without this set
        # (see Settings._validate_production_origins), and it is applied
        # outside production too when configured, so the setting can be
        # rehearsed in staging rather than first exercised on deploy day.
        app.add_middleware(
            TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS
        )
    app.add_middleware(RequestIDMiddleware)

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.API_V1_PREFIX)

    if not settings.is_production:
        _mount_self_hosted_docs(app)

    return app


# A minimal inline favicon, so the docs page makes no external request at all.
_FAVICON_DATA_URI = (
    "data:image/svg+xml,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
    "%3Crect width='32' height='32' rx='6' fill='%231a4fa0'/%3E"
    "%3Ctext x='16' y='23' font-family='sans-serif' font-size='20' "
    "font-weight='bold' fill='white' text-anchor='middle'%3ED%3C/text%3E%3C/svg%3E"
)


def _mount_self_hosted_docs(app: FastAPI) -> None:
    """Serve Swagger UI from local assets, never from a CDN.

    Two reasons this is self-hosted rather than CDN-allowlisted:

      * A CDN entry in the CSP grants a third party script execution on this
        API's own origin. That is a poor trade for a developer convenience, and
        it would be one more supply chain to trust.
      * It works offline and cannot break because someone else changed a URL.

    Not mounted in production at all, so neither the assets nor the relaxed CSP
    that permits them exist on a production deployment.
    """
    static_dir = Path(__file__).parent / "static"
    assets = static_dir / "docs"

    if not (assets / "swagger-ui-bundle.js").exists():
        # Missing assets should be a visible warning, not a blank page.
        logging.getLogger(__name__).warning(
            "Swagger UI assets are missing from %s; the docs page is disabled. "
            "See app/static/docs/README.md for how to restore them.",
            assets,
        )
        return

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url=app.openapi_url or "/openapi.json",
            title=f"{settings.APP_NAME} API - documentation",
            swagger_js_url="/static/docs/swagger-ui-bundle.js",
            swagger_css_url="/static/docs/swagger-ui.css",
            # FastAPI defaults this to an icon on its own website. That is one
            # more external request the CSP would refuse, so it is replaced with
            # an inline mark - the page then loads nothing from anywhere else.
            swagger_favicon_url=_FAVICON_DATA_URI,
        )


app = create_app()
