"""Internal operational endpoints.

These are not part of the customer API. They are triggered by the scheduler and
authenticate with a dedicated shared secret rather than a company API key -
sweeps act on every tenant, so no company credential should be able to run them.
"""

from __future__ import annotations

import hmac
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from app.api.deps import AuthenticationError, get_audit_service, get_db_client
from app.core.config import settings
from app.core.rate_limit import RateLimit
from app.jobs.sweeps import SweepService
from app.services.audit_service import AuditService

logger = logging.getLogger(__name__)

# NOTE ON `def` RATHER THAN `async def`
# ------------------------------------
# These handlers call the Supabase client and (for consent) an HTTP mailer, both
# of which are synchronous and block. Declared `async def`, that blocking work
# runs ON the event loop, so one slow database or email call stalls every other
# request in the process - acutely bad on a single free-tier worker.
# Declared `def`, FastAPI runs them in a threadpool and the loop stays free.
# The same applies to dependencies that authenticate, which hash with Argon2.

router = APIRouter()

# The trigger is unauthenticated in the API-key sense, so it gets its own tight
# budget. A scheduler needs a handful of calls a day, not a handful a second.
limit_sweep_trigger = RateLimit(limit=10, window_seconds=3600, bucket="sweep_trigger")


def require_sweep_token(
    request: Request,
    x_sweep_token: Annotated[str | None, Header()] = None,
) -> None:
    """Authenticate the scheduler.

    Constant-time comparison: a byte-by-byte check would let the token be
    reconstructed one character at a time from response timing.
    """
    if not x_sweep_token or not hmac.compare_digest(
        x_sweep_token, settings.SWEEP_TRIGGER_TOKEN
    ):
        logger.warning(
            "Rejected sweep trigger with an invalid token from %s",
            request.client.host if request.client else "unknown",
        )
        # The same generic error the rest of the API uses. Nothing here should
        # confirm that the endpoint exists or what it expects.
        raise AuthenticationError


@router.post(
    "/sweeps/run",
    summary="Run the background sweeps",
    dependencies=[Depends(limit_sweep_trigger), Depends(require_sweep_token)],
)
def run_sweeps(
    db: Annotated[object, Depends(get_db_client)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> dict:
    """Run every sweep in order and report what changed.

    Intended for a scheduled caller (GitHub Actions, Render Cron, an external
    cron service). Safe to call repeatedly: every sweep is idempotent.
    """
    service = SweepService(db, audit)
    results = service.run_all()

    return {
        "sweeps": [result.as_dict() for result in results],
        "changed": sum(r.changed for r in results),
        "failed": sum(r.failed for r in results),
    }
