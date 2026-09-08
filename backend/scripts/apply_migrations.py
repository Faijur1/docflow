"""Apply SQL migrations in filename order.

Each migration runs in its own transaction: a failure rolls that file back
entirely and stops the run, so the database is never left half-way through a
migration. Already-applied files are not tracked here - the migrations are
written to be idempotent (IF NOT EXISTS, CREATE OR REPLACE, DO $$ ... EXCEPTION
duplicate_object), so re-running is safe.
"""

from __future__ import annotations

import pathlib
import sys

import psycopg

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from db_dsn import get_dsn  # noqa: E402

MIGRATIONS_DIR = pathlib.Path("app/db/migrations")


def main(argv: list[str]) -> int:
    only = set(argv) if argv else None
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if only:
        files = [f for f in files if f.name in only or f.stem[:4] in only]

    if not files:
        print("No migration files found.")
        return 2

    try:
        conn = psycopg.connect(get_dsn(), connect_timeout=25, autocommit=False)
    except Exception as exc:
        print(f"CONNECTION FAILED: {type(exc).__name__}: {str(exc)[:300]}")
        return 2

    applied, failed = 0, None
    with conn:
        for path in files:
            sql = path.read_text(encoding="utf-8")
            print(f"\n=== {path.name} ({len(sql):,} bytes) ===")
            notices: list[str] = []
            conn.add_notice_handler(lambda d: notices.append(d.message_primary))
            try:
                with conn.cursor() as cur:
                    cur.execute(sql)
                conn.commit()
                applied += 1
                shown = [n for n in notices if "skipping" not in n.lower()]
                for note in shown[:5]:
                    print(f"    notice: {note}")
                print(f"    OK ({len(notices)} notices, {len(shown)} non-routine)")
            except Exception as exc:
                conn.rollback()
                failed = path.name
                print(f"    FAILED: {type(exc).__name__}")
                print(f"    {exc}")
                diag = getattr(exc, "diag", None)
                if diag is not None:
                    for label, value in (
                        ("sqlstate", getattr(diag, "sqlstate", None)),
                        ("detail", getattr(diag, "message_detail", None)),
                        ("hint", getattr(diag, "message_hint", None)),
                        ("context", getattr(diag, "context", None)),
                        ("position", getattr(diag, "statement_position", None)),
                    ):
                        if value:
                            print(f"    {label}: {value}")
                    pos = getattr(diag, "statement_position", None)
                    if pos:
                        start = max(0, int(pos) - 200)
                        print("    --- SQL near the error ---")
                        print("    " + sql[start:int(pos) + 200].replace("\n", "\n    "))
                break

    print("\n" + "=" * 60)
    print(f"Applied: {applied}/{len(files)}")
    if failed:
        print(f"STOPPED AT: {failed}")
        return 1
    print("All migrations applied successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
