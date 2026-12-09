"""Dry-run a SQL file and fail if it would process more than a byte budget.

A dry run validates the query and reports how many bytes it would scan, without running
it or billing anything. Use it before running ad-hoc or generated SQL in the sandbox.
The warehouse follows DBT_TARGET, like dbt and `mf` (ADR 0004):

- BigQuery (dev, ci, parity): a BigQuery dry-run job, exact bytes processed.
- Databricks (dbx): `EXPLAIN COST`, which plans the query without running it. The
  estimate is the size of every table the plan reads (Spark's sizeInBytes), an upper
  bound: column pruning and data skipping usually read less.

    uv run python scripts/dry_run.py path/to/query.sql
    uv run python scripts/dry_run.py dbt/target/compiled/thelook_analytics/models/gold/fct_orders.sql
    cd dbt && uv run mf query --metrics revenue_sek --group-by metric_time__month --explain \
        | uv run python ../scripts/dry_run.py -

Exit codes: 0 within budget, 1 over budget, 2 invalid query or input.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from google.api_core.exceptions import GoogleAPIError
from google.cloud import bigquery

DEFAULT_PROJECT = "intricate-ward-516615-q8"
LOCATION = "US"
# 1 GB, matching maximum_bytes_billed in dbt/profiles.yml.
DEFAULT_MAX_BYTES = 1_000_000_000

EXIT_OK, EXIT_OVER_BUDGET, EXIT_INVALID = 0, 1, 2
DATABRICKS_TARGETS = {"dbx"}

_RELATION_SIZE = re.compile(
    r"^\W*Relation (\S+?)\[.*?Statistics\(sizeInBytes=([\d.Ee+]+) ?([KMGTP]?i?B)\b", re.MULTILINE
)
_BINARY = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40, "PiB": 2**50}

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


def dry_run(client: bigquery.Client, sql: str) -> int:
    """Return total bytes the query would process. Raises GoogleAPIError if the query is invalid."""
    job_config = bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    job = client.query(sql, job_config=job_config, location=LOCATION)
    return int(job.total_bytes_processed or 0)


class InvalidQueryError(ValueError):
    """The warehouse could not plan the query."""


def explain_size(plan: str) -> tuple[int, dict[str, int]]:
    """Total and per-table bytes read, from Databricks `EXPLAIN COST` output."""
    if "== Optimized Logical Plan ==" not in plan:
        lines = plan.replace("Error occurred during query planning:", "").strip().splitlines()
        raise InvalidQueryError(lines[0] if lines else "query could not be planned")
    plan = plan.split("== Physical Plan ==", 1)[0]
    tables: dict[str, int] = {}
    for name, number, unit in _RELATION_SIZE.findall(plan):
        size = int(float(number) * _BINARY[unit])
        tables[name] = max(tables.get(name, 0), size)  # a table read twice is counted once
    return sum(tables.values()), tables


def dry_run_databricks(dbx, sql: str) -> tuple[int, dict[str, int]]:
    """Plan the query on the SQL warehouse (nothing is executed) and estimate bytes read."""
    _, rows = dbx.query(f"EXPLAIN COST {sql}")
    return explain_size("\n".join(row[0] or "" for row in rows))  # the plan may span rows


def databricks_client():
    """The SQL warehouse from .env (DATABRICKS_WAREHOUSE_ID, DATABRICKS_CONFIG_PROFILE)."""
    from databricks.sdk import WorkspaceClient
    from dbx_mirror.mirror import Databricks

    warehouse = os.environ.get("DATABRICKS_WAREHOUSE_ID")
    if not warehouse:
        raise SystemExit("ERROR: DATABRICKS_WAREHOUSE_ID is not set: load .env (see docs/databricks.md)")
    return Databricks(WorkspaceClient(profile=os.environ.get("DATABRICKS_CONFIG_PROFILE")), warehouse)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sql_file", nargs="?", help="Path to a .sql file, or '-' to read from stdin")
    p.add_argument("--show-target", action="store_true", help="Only print the warehouse DBT_TARGET points at")
    p.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help="Fail if the query would process more than this many bytes (default: %(default)s = 1 GB)",
    )
    p.add_argument("--project", default=DEFAULT_PROJECT, help="GCP project to dry-run in (default: %(default)s)")
    p.add_argument(
        "--target",
        default=os.environ.get("DBT_TARGET", "dev"),
        help="dbt target whose warehouse plans the query (default: $DBT_TARGET or dev; dbx = Databricks)",
    )
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None, client: bigquery.Client | None = None, dbx=None) -> int:
    args = parse_args(argv)
    if args.show_target or args.sql_file is None:
        warehouse = "Databricks" if args.target in DATABRICKS_TARGETS else "BigQuery"
        print(f"Warehouse: {warehouse} (DBT_TARGET={args.target})")
        return EXIT_OK if args.show_target else EXIT_INVALID

    try:
        text = sys.stdin.read() if args.sql_file == "-" else Path(args.sql_file).read_text()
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

    warehouse = "Databricks" if args.target in DATABRICKS_TARGETS else "BigQuery"
    print(f"Warehouse: {warehouse} (DBT_TARGET={args.target})")
    if args.target in DATABRICKS_TARGETS:
        try:
            total, tables = dry_run_databricks(dbx or databricks_client(), sql)
        except (InvalidQueryError, RuntimeError) as exc:
            print(f"ERROR: query is invalid: {exc}", file=sys.stderr)
            return EXIT_INVALID
        for name, size in sorted(tables.items()):
            print(f"  reads {name}: {human_bytes(size)}")
        return _verdict(total, args.max_bytes, "Estimated bytes read (Databricks EXPLAIN COST, upper bound)")

    client = client or bigquery.Client(project=args.project, location=LOCATION)
    try:
        total = dry_run(client, sql)
    except GoogleAPIError as exc:
        message = getattr(exc, "message", None) or str(exc)
        print(f"ERROR: query is invalid: {message}", file=sys.stderr)
        return EXIT_INVALID

    return _verdict(total, args.max_bytes, "Bytes processed")


def _verdict(total: int, max_bytes: int, label: str) -> int:
    print(f"{label}: {total:,} ({human_bytes(total)})")
    if total > max_bytes:
        print(f"FAIL: exceeds budget of {max_bytes:,} bytes ({human_bytes(max_bytes)})", file=sys.stderr)
        return EXIT_OVER_BUDGET
    print(f"OK: within budget of {human_bytes(max_bytes)}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
