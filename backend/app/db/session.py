"""Supabase client access.

Every table in this database has RLS enabled with no policies, so the anon key
can read nothing. All server-side data access therefore goes through the
service-role client below, which bypasses RLS entirely.

THE CONSEQUENCE, STATED PLAINLY: this client can read and write every tenant's
data. Tenant isolation is enforced in application code, not by the database.
Never pass a company_id that came from a client request into a query - take it
from the authenticated context (see app/api/deps.py).
"""

from __future__ import annotations

from functools import lru_cache

from supabase import Client, create_client

from app.core.config import settings


@lru_cache(maxsize=1)
def get_service_client() -> Client:
    """Service-role Supabase client. Bypasses RLS - scope every query yourself."""
    return create_client(
        settings.SUPABASE_URL,
        settings.SUPABASE_SERVICE_ROLE_KEY,
    )


def get_db() -> Client:
    """FastAPI dependency yielding the service-role client."""
    return get_service_client()
