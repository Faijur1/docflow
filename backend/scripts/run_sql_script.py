r"""Run a psql-style verification script through psycopg.

verify_schema.sql was written for psql and uses meta-commands (\echo, \set,
\pset) that psycopg cannot execute. This splits the file at \echo boundaries,
prints those as section headers, and executes each chunk - capturing RAISE
NOTICE output, which is where the script's PASS/FAIL assertions live.
"""

from __future__ import annotations

import pathlib
import sys

import psycopg

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from db_dsn import get_dsn  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: run_sql_script.py <file.sql>")
        return 2

    sql = pathlib.Path(argv[0]).read_text(encoding="utf-8")

    chunks: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith(r"\echo"):
            label = stripped[5:].strip().strip("'")
            chunks.append((label, []))
        elif stripped.startswith("\\"):
            continue  # other meta-commands are not needed
        else:
            chunks[-1][1].append(line)

    notices: list[str] = []
    passes = failures = 0

    with psycopg.connect(get_dsn(), connect_timeout=25, autocommit=True) as conn:
        conn.add_notice_handler(lambda d: notices.append(d.message_primary))

        for label, lines in chunks:
            body = "\n".join(lines).strip()
            if label:
                print(f"\n{label}")
            if not body:
                continue

            notices.clear()
            try:
                with conn.cursor() as cur:
                    cur.execute(body)
                    while True:
                        if cur.description:
                            cols = [d.name for d in cur.description]
                            rows = cur.fetchall()
                            if rows:
                                print("    " + " | ".join(cols))
                                for row in rows:
                                    print("    " + " | ".join(str(v) for v in row))
                        if not cur.nextset():
                            break
            except Exception as exc:
                failures += 1
                print(f"    ERROR: {type(exc).__name__}: {str(exc)[:300]}")

            for note in notices:
                print(f"    {note}")
                if note.startswith("PASS"):
                    passes += 1
                elif note.startswith("FAIL"):
                    failures += 1

    print("\n" + "=" * 60)
    print(f"Assertions passed: {passes}   failures: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
