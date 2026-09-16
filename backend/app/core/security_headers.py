"""Security headers middleware.

Adds hardening headers to every response. The API returns JSON only, so the
default CSP is intentionally restrictive: it forbids loading anything at all.

THE ONE EXCEPTION: THE DOCS UI
------------------------------
Swagger UI is a real web page - it needs its own stylesheet and script, and it
bootstraps itself with an inline <script> block. The default `default-src 'none'`
blocks all of that, which is why the docs page renders blank rather than
erroring: the HTML arrives, every asset is refused, and nothing paints.

The fix is scoped as tightly as it can be:

  * The assets are SELF-HOSTED under /static/docs, so no external origin is
    permitted - not even a CDN. A CDN allowance would mean trusting a third
    party with script execution on the API's own origin, which is a bad trade
    for a developer convenience.
  * The relaxed policy applies ONLY to the docs paths, matched by exact prefix.
    Every other route keeps `default-src 'none'`.
  * The docs UI is not served in production at all (see main.py), so this
    relaxation cannot exist on a production deployment.

'unsafe-inline' for scripts is still required, because Swagger UI's initialiser
is an inline block that FastAPI generates. That is acceptable for a page which
exists only in development and serves only assets we host ourselves; it would
not be acceptable on a route handling employee data.
"""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import settings

# Applied to the API surface: this page may load nothing and be framed by nobody.
_DEFAULT_CSP = "default-src 'none'; frame-ancestors 'none'"

# Applied only to the documentation UI and its self-hosted assets.
_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    # Swagger UI's "Try it out" posts to this same API.
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

# Prefixes that get the relaxed policy. Kept explicit rather than pattern-based
# so a new route cannot accidentally inherit it.
_DOCS_PREFIXES = ("/docs", "/static/docs")

_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


def _hsts_value() -> str | None:
    """Strict-Transport-Security, in production only.

    Deliberately absent outside production. HSTS is remembered by the browser
    per host, and a policy received for localhost pins localhost to HTTPS for
    the full max-age - across every project on that machine, and awkward to
    clear. The one place it would be least useful is the one place it does the
    most damage.

    'preload' is not sent. It submits the domain to a list compiled into browser
    binaries, covers every subdomain, and is slow to reverse; that belongs to a
    deliberate decision, not to a default.
    """
    if not settings.is_production or settings.HSTS_MAX_AGE_SECONDS <= 0:
        return None
    value = f"max-age={settings.HSTS_MAX_AGE_SECONDS}"
    if settings.HSTS_INCLUDE_SUBDOMAINS:
        value += "; includeSubDomains"
    return value


def _is_docs_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in _DOCS_PREFIXES)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)

        for header, value in _HEADERS.items():
            response.headers.setdefault(header, value)

        # Computed per response rather than at import so a test (or a process
        # that reloads settings) sees the current environment.
        hsts = _hsts_value()
        if hsts:
            response.headers.setdefault("Strict-Transport-Security", hsts)

        docs = _is_docs_path(request.url.path)
        response.headers.setdefault(
            "Content-Security-Policy", _DOCS_CSP if docs else _DEFAULT_CSP
        )

        # API responses may carry consent and audit data, so they must never be
        # cached. The docs assets are static, public, and large - caching them
        # is what keeps the page from re-downloading 1.4 MB on every reload.
        if docs:
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            response.headers.setdefault("Cache-Control", "no-store")

        return response
