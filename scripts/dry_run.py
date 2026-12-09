"""Dry-run a SQL file on BigQuery and fail if it breaks a CLAUDE.md rule or the byte budget.

A dry run validates the query and reports how many bytes it would scan, without running
it or billing anything. Every query must pass this before it is run (CLAUDE.md).

    uv run python scripts/dry_run.py path/to/query.sql
    uv run python scripts/dry_run.py dbt/target/compiled/customer_context/models/gold/<model>.sql
    cd dbt && uv run mf query --metrics <metric> --group-by metric_time__month --explain \
        | uv run python ../scripts/dry_run.py -

The query is refused before reaching BigQuery if it names ccl_restricted_pii. It is
refused after the dry run unless BigQuery parses it as a SELECT, so DML (INSERT, UPDATE,
DELETE, MERGE, ...), DDL and scripts fail. These guards back up IAM; they don't replace it
(docs/adr/0001-pii-protected-by-permissions-not-prompts.md).

Exit codes: 0 within budget, 1 over budget, 2 invalid or forbidden query, or bad input.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from google.api_core.exceptions import GoogleAPIError
from google.cloud import bigquery

DEFAULT_PROJECT = "ccl-surendrathota-01"
LOCATION = "US"
# 1 GB, matching maximum_bytes_billed in dbt/profiles.yml.
DEFAULT_MAX_BYTES = 1_000_000_000

EXIT_OK, EXIT_OVER_BUDGET, EXIT_INVALID = 0, 1, 2

RESTRICTED_DATASET = "ccl_restricted_pii"
_RESTRICTED = re.compile(re.escape(RESTRICTED_DATASET), re.IGNORECASE)
ALLOWED_STATEMENT_TYPES = {"SELECT"}

_JINJA = re.compile(r"\{\{|\{%")


def human_bytes(n: int) -> str:
    """Format a byte count with decimal units (1 GB = 10^9 bytes, as BigQuery bills)."""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1000
    raise AssertionError("unreachable")


def extract_sql(text: str) -> str:
    """Return the SQL to dry-run. Accepts raw SQL or `mf query --explain` output."""
    marker = "SQL (remove --explain to see data or add --show-dataflow-plan to see the generated dataflow plan):"
    if marker in text:
        text = text.split(marker, 1)[1]
    return text.strip()


def dry_run(client: bigquery.Client, sql: str) -> tuple[int, str]:
    """Return (bytes the query would process, statement type). Raises GoogleAPIError if invalid."""
    job_config = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    job = client.query(sql, job_config=job_config, location=LOCATION)
    return int(job.total_bytes_processed or 0), str(job.statement_type or "")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sql_file", help="Path to a .sql file, or '-' to read from stdin")
    p.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help="Fail if the query would process more than this many bytes (default: %(default)s = 1 GB)",
    )
    p.add_argument(
        "--project",
        default=DEFAULT_PROJECT,
        help="GCP project to dry-run in (default: %(default)s)",
    )
    return p.parse_args(argv)


def main(
    argv: Sequence[str] | None = None, client: bigquery.Client | None = None
) -> int:
    args = parse_args(argv)

    try:
        text = (
            sys.stdin.read()
            if args.sql_file == "-"
            else Path(args.sql_file).read_text()
        )
    except OSError as exc:
        print(f"ERROR: cannot read {args.sql_file}: {exc}", file=sys.stderr)
        return EXIT_INVALID

    sql = extract_sql(text)
    if not sql:
        print("ERROR: no SQL to dry-run", file=sys.stderr)
        return EXIT_INVALID
    if _JINJA.search(sql):
        print(
            "ERROR: SQL contains Jinja ({{ }} / {% %}). Dry-run the compiled file instead: "
            "run `dbt compile` and pass dbt/target/compiled/...",
            file=sys.stderr,
        )
        return EXIT_INVALID
    if _RESTRICTED.search(sql):
        print(
            f"ERROR: query references {RESTRICTED_DATASET}. CLAUDE.md forbids querying it "
            "(docs/adr/0001-pii-protected-by-permissions-not-prompts.md).",
            file=sys.stderr,
        )
        return EXIT_INVALID

    client = client or bigquery.Client(project=args.project, location=LOCATION)
    try:
        total, statement_type = dry_run(client, sql)
    except GoogleAPIError as exc:
        message = getattr(exc, "message", None) or str(exc)
        print(f"ERROR: query is invalid: {message}", file=sys.stderr)
        return EXIT_INVALID

    if statement_type not in ALLOWED_STATEMENT_TYPES:
        print(
            f"ERROR: statement type is {statement_type or 'unknown'}, not SELECT. "
            "CLAUDE.md forbids DML and DDL: only dbt models write data.",
            file=sys.stderr,
        )
        return EXIT_INVALID

    print(f"Bytes processed: {total:,} ({human_bytes(total)})")
    if total > args.max_bytes:
        print(
            f"FAIL: exceeds budget of {args.max_bytes:,} bytes ({human_bytes(args.max_bytes)})",
            file=sys.stderr,
        )
        return EXIT_OVER_BUDGET
    print(f"OK: within budget of {human_bytes(args.max_bytes)}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
