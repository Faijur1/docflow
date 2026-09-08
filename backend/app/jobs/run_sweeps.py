"""CLI entry point for the background sweeps.

    python -m app.jobs.run_sweeps [sweep_name ...]

With no arguments every sweep runs, in dependency order. Naming one or more
sweeps runs only those, which is useful when investigating a specific problem.

Exit codes:
    0  every sweep completed with no per-row failures
    1  at least one row failed (the run still completed; see the log)
    2  configuration or connection error - nothing ran

A non-zero exit is what makes a scheduler surface the problem, so do not
swallow failures here.
"""

from __future__ import annotations

import json
import logging
import sys

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]

    # Imported inside main, not at module level. Settings are validated at
    # import time and raise when a required secret is missing, so a top-level
    # import would crash with a traceback and exit 1 - indistinguishable from
    # "some rows failed". Importing here keeps the exit-code contract honest.
    try:
        from app.core.logging import configure_logging
        from app.db.session import get_service_client
        from app.jobs.sweeps import SweepService
        from app.services.audit_service import AuditService

        logging.basicConfig(level=logging.INFO)
        configure_logging(debug=False)
        db = get_service_client()
        service = SweepService(db, AuditService(db))
    except Exception as exc:
        logging.basicConfig(level=logging.ERROR)
        logger.error("Could not start sweeps: %s", type(exc).__name__)
        logger.debug("Startup failure detail", exc_info=True)
        return 2

    if argv:
        results = []
        for name in argv:
            sweep = getattr(service, name, None)
            if sweep is None or not callable(sweep) or name.startswith("_"):
                logger.error("Unknown sweep: %s", name)
                return 2
            results.append(sweep())
    else:
        results = service.run_all()

    report = [result.as_dict() for result in results]
    # Structured on stdout so a scheduler can capture and parse it.
    print(json.dumps({"sweeps": report}, indent=2))

    total_failed = sum(result.failed for result in results)
    total_changed = sum(result.changed for result in results)
    logger.info("Sweeps finished: %s changed, %s failed", total_changed, total_failed)

    return 1 if total_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
