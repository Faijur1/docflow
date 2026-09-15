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

import threading

from supabase import Client, create_client

from app.core.config import settings

# ONE CLIENT PER THREAD, NOT ONE PER PROCESS
# ------------------------------------------
# A Supabase client wraps a single httpx.Client, which owns a single httpcore
# connection pool. Every request handler here is `def` rather than `async def`
# (deliberately - they block on IO, so FastAPI runs them in a threadpool), which
# means a process-wide client is driven by many threads at once.
#
# That pool does not survive it. Above roughly twenty concurrent callers the
# sockets interleave and requests fail with WinError 10035 - a read attempted
# while another thread was mid-operation on the same socket. It degrades exactly
# as you would expect a shared mutable resource to: flawless under light load,
# then intermittent 500s and read timeouts for identical requests, which is
# painful to diagnose precisely because retrying often works.
#
# Thread-local clients remove the sharing. The threadpool is bounded, so the
# number of clients is bounded with it, and each thread reuses its own
# connections across requests - so this costs a handful of extra pools, not a
# new TLS handshake per request.
_local = threading.local()


def get_service_client() -> Client:
    """Service-role Supabase client for THIS thread.

    Bypasses RLS - scope every query yourself.
    """
    client = getattr(_local, "client", None)
    if client is None:
        client = create_client(
            settings.SUPABASE_URL,
            settings.SUPABASE_SERVICE_ROLE_KEY,
        )
        _local.client = client
    return client


def get_db() -> Client:
    """FastAPI dependency yielding the service-role client."""
    return get_service_client()
