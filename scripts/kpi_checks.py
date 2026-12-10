"""Reconcile every certified metric: hand-written SQL on gold vs MetricFlow, as ai-reader.

For each metric, independent SQL over ccl_gold (written here, not generated) is compared
with the SQL MetricFlow generates (`mf query --explain`), month by month over a fixed
window. Counts must match exactly, ratios within 0.0001 and amounts within 0.01.

This is the one place where aggregate SQL is hand-written for a metric: it tests the
semantic layer and is not a way to answer metric questions (CLAUDE.md, rule 4).

Every query, the MetricFlow SQL included, goes through the dry_run.py guards first
(no ccl_restricted_pii, SELECT only, within the 1 GB budget) and then runs with
maximum_bytes_billed. The SQL that runs is exactly the SQL that was dry-run. Both sides
run as ai-reader (impersonated, like DBT_TARGET=ai). Only aggregates are printed.

With --target ci (GitHub Actions), it reads the PR's own ${DBT_CI_DATASET}_gold, runs mf
with the ci target and uses the job's credentials (github-ci), which can't read ccl_*.

    uv run python scripts/kpi_checks.py
    uv run python scripts/kpi_checks.py --metrics active_customers new_customers
    uv run python scripts/kpi_checks.py --start 2025-01-01 --end 2025-06-30
    DBT_CI_DATASET=ci_pr_3 uv run python scripts/kpi_checks.py --target ci   # CI only

Exit codes: 0 all match, 1 a mismatch, 2 a query was refused or failed.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import functools
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DBT_DIR = ROOT / "dbt"

_SPEC = importlib.util.spec_from_file_location(
    "dry_run", Path(__file__).with_name("dry_run.py")
)
dry_run = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dry_run)

PROJECT = dry_run.DEFAULT_PROJECT
AI_READER = f"ai-reader@{PROJECT}.iam.gserviceaccount.com"
CI_DATASET = re.compile(r"^ci_pr_[0-9]+$")
_ANY_RESTRICTED = re.compile(r"restricted_pii", re.IGNORECASE)

DEFAULT_START = "2025-01-01"
DEFAULT_END = "2025-06-30"

TOLERANCE = {"count": 0.0, "ratio": 0.0001, "amount": 0.01}

EXIT_OK, EXIT_MISMATCH, EXIT_ERROR = 0, 1, 2


class QueryRefused(Exception):
    """A query failed a dry_run.py guard, or BigQuery rejected it."""


@dataclass(frozen=True)
class Check:
    metric: str
    kind: str  # count | ratio | amount
    sql: str  # returns (period DATE, value); placeholders {gold}, {start}, {end}


# Shared building blocks. Valid order = not Cancelled, the same rule as the semantic layer,
# but recomputed here from fct_orders' raw columns rather than its derived ones.
_VALID = "select * from {gold}.fct_orders where status != 'Cancelled'"
_IN_WINDOW = "between date '{start}' and date '{end}'"
_AS_OF = "(select max(as_of_date) from {gold}.dim_customers)"
_PER_CUSTOMER = f"""
    select
        customer_key,
        min(order_date) as first_order_date,
        max(order_date) as last_order_date,
        count(*) as n_orders,
        sum(net_revenue_sek) as net_revenue_sek
    from ({_VALID})
    group by customer_key
"""


def _retention_sql(n: int) -> str:
    # Month n has fully ended by as_of when cohort_month + (n + 1) months <= as_of + 1 day.
    return f"""
with firsts as (
    select customer_key, date_trunc(min(order_date), month) as cohort_month
    from ({_VALID}) group by customer_key
),
activity as (
    select distinct customer_key, date_trunc(order_date, month) as activity_month
    from ({_VALID})
),
matured as (
    select * from firsts
    where cohort_month {_IN_WINDOW}
      and date_add(cohort_month, interval {n + 1} month)
          <= date_add({_AS_OF}, interval 1 day)
)
select
    matured.cohort_month as period,
    count(distinct activity.customer_key) / count(distinct matured.customer_key) as value
from matured
left join activity
    on activity.customer_key = matured.customer_key
   and activity.activity_month = date_add(matured.cohort_month, interval {n} month)
group by period
"""


CHECKS: tuple[Check, ...] = (
    Check(
        "active_customers",
        "count",
        f"""
select date_trunc(order_date, month) as period, count(distinct customer_key) as value
from ({_VALID}) where order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "new_customers",
        "count",
        f"""
select date_trunc(first_order_date, month) as period, count(*) as value
from ({_PER_CUSTOMER}) where first_order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "returning_customers",
        "count",
        f"""
with seq as (
    select customer_key, order_date,
        row_number() over (partition by customer_key order by created_at, order_id) as n
    from ({_VALID})
)
select date_trunc(order_date, month) as period, count(distinct customer_key) as value
from seq where n > 1 and order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "repeat_purchase_rate",
        "ratio",
        f"""
select date_trunc(first_order_date, month) as period,
    countif(n_orders >= 2) / count(*) as value
from ({_PER_CUSTOMER}) where first_order_date {_IN_WINDOW} group by period
""",
    ),
    Check("retention_rate_m1", "ratio", _retention_sql(1)),
    Check("retention_rate_m3", "ratio", _retention_sql(3)),
    Check("retention_rate_m6", "ratio", _retention_sql(6)),
    Check(
        "purchase_frequency",
        "ratio",
        f"""
select date_trunc(order_date, month) as period,
    count(*) / count(distinct customer_key) as value
from ({_VALID}) where order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "avg_days_between_orders",
        "amount",
        f"""
with gaps as (
    select order_date,
        date_diff(order_date, lag(order_date) over (
            partition by customer_key order by created_at, order_id), day) as gap
    from ({_VALID})
)
select date_trunc(order_date, month) as period, avg(gap) as value
from gaps where gap is not null and order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "historical_clv_sek",
        "amount",
        f"""
select date_trunc(first_order_date, month) as period, avg(net_revenue_sek) as value
from ({_PER_CUSTOMER}) where first_order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "at_risk_customers",
        "count",
        f"""
select date_trunc(last_order_date, month) as period,
    countif(date_diff({_AS_OF}, last_order_date, day) > 180) as value
from ({_PER_CUSTOMER}) where last_order_date {_IN_WINDOW} group by period
""",
    ),
    Check(
        "reachable_customers",
        "count",
        f"""
select date_trunc(signup_date, month) as period, countif(email_opt_in) as value
from {{gold}}.dim_customers where signup_date {_IN_WINDOW} group by period
""",
    ),
)


@dataclass(frozen=True)
class Row:
    metric: str
    period: str
    gold: float | None
    mf: float | None
    ok: bool


def normalize_period(value: object) -> str:
    """Return YYYY-MM-DD for a DATE, DATETIME or TIMESTAMP period."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def values_match(kind: str, gold: float | None, mf: float | None) -> bool:
    if kind not in TOLERANCE:
        raise ValueError(f"unknown check kind {kind!r}")
    if gold is None or mf is None:
        return gold is None and mf is None
    if kind == "count":
        return float(gold) == float(mf)
    return math.isclose(float(gold), float(mf), rel_tol=0.0, abs_tol=TOLERANCE[kind])


def compare(
    metric: str,
    kind: str,
    gold: Mapping[str, float | None],
    mf: Mapping[str, float | None],
) -> list[Row]:
    """One Row per period on either side; a period missing on one side is a mismatch."""
    rows = []
    for period in sorted(set(gold) | set(mf)):
        g, m = gold.get(period), mf.get(period)
        ok = period in gold and period in mf and values_match(kind, g, m)
        rows.append(Row(metric, period, g, m, ok))
    return rows


def gold_dataset(target: str, environ: Mapping[str, str] = os.environ) -> str:
    """Fully qualified gold dataset for the target: ccl_gold, or ${DBT_CI_DATASET}_gold."""
    if target == "ai":
        return f"`{PROJECT}.ccl_gold`"
    if target == "ci":
        base = environ.get("DBT_CI_DATASET", "")
        if not CI_DATASET.match(base):
            raise QueryRefused(f"DBT_CI_DATASET must look like ci_pr_<N>, got {base!r}")
        return f"`{PROJECT}.{base}_gold`"
    raise ValueError(f"unknown target {target!r}")


def render_sql(check: Check, start: str, end: str, gold: str) -> str:
    return check.sql.format(gold=gold, start=start, end=end)


def guard(client, sql: str, max_bytes: int) -> tuple[str, int]:
    """Apply dry_run.py's guards and dry-run. Returns (the SQL to run, bytes it scans)."""
    from google.api_core.exceptions import GoogleAPIError

    sql = dry_run.extract_sql(sql)
    # Stricter than dry_run.py: also catches ci_pr_<N>_restricted_pii in CI.
    if dry_run._RESTRICTED.search(sql) or _ANY_RESTRICTED.search(sql):
        raise QueryRefused("query references a restricted_pii dataset")
    try:
        total, statement_type = dry_run.dry_run(client, sql)
    except GoogleAPIError as exc:
        raise QueryRefused(f"dry run failed: {getattr(exc, 'message', exc)}") from exc
    if statement_type not in dry_run.ALLOWED_STATEMENT_TYPES:
        raise QueryRefused(
            f"statement type is {statement_type or 'unknown'}, not SELECT"
        )
    if total > max_bytes:
        raise QueryRefused(
            f"would process {dry_run.human_bytes(total)}, over {dry_run.human_bytes(max_bytes)}"
        )
    return sql, total


def guarded_query(client, sql: str, max_bytes: int) -> list[tuple[object, ...]]:
    """Apply dry_run.py's guards, dry-run, then run the same SQL with a byte cap."""
    from google.api_core.exceptions import GoogleAPIError
    from google.cloud import bigquery

    sql, _ = guard(client, sql, max_bytes)
    config = bigquery.QueryJobConfig(maximum_bytes_billed=max_bytes)
    try:
        job = client.query(sql, job_config=config, location=dry_run.LOCATION)
        return [tuple(r.values()) for r in job.result()]
    except GoogleAPIError as exc:
        raise QueryRefused(f"query failed: {getattr(exc, 'message', exc)}") from exc


def mf_explain(metric: str, start: str, end: str, target: str = "ai") -> str:
    """SQL that `mf query` would run for the metric by month, for the dbt target."""
    return mf_explain_args(
        [
            "--metrics",
            metric,
            "--group-by",
            "metric_time__month",
            "--order",
            "metric_time__month",
            "--start-time",
            start,
            "--end-time",
            end,
        ],
        target,
    )


def mf_explain_args(args: Sequence[str], target: str = "ai") -> str:
    """Output of `mf query <args> --explain` for the dbt target."""
    cmd = ["mf", "query", *args, "--explain"]
    env = {**os.environ, "DBT_TARGET": target}
    proc = subprocess.run(
        cmd, cwd=DBT_DIR, env=env, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise QueryRefused(f"mf query --explain failed: {proc.stderr.strip()[-500:]}")
    return proc.stdout


def to_series(rows: Sequence[tuple[object, ...]]) -> dict[str, float | None]:
    return {
        normalize_period(period): (None if value is None else float(value))
        for period, value in rows
    }


def bigquery_client(target: str):
    """ai: impersonate ai-reader from your ADC. ci: the job's own ADC (github-ci)."""
    import google.auth
    from google.auth import impersonated_credentials
    from google.cloud import bigquery

    source, _ = google.auth.default()
    if target == "ci":
        return bigquery.Client(
            project=PROJECT, credentials=source, location=dry_run.LOCATION
        )
    creds = impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=AI_READER,
        target_scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    return bigquery.Client(
        project=PROJECT, credentials=creds, location=dry_run.LOCATION
    )


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:,.4f}".rstrip("0").rstrip(".")


def run(
    checks: Sequence[Check],
    client,
    start: str,
    end: str,
    max_bytes: int,
    gold: str,
    explain: Callable[[str, str, str], str] = mf_explain,
) -> list[Row]:
    rows: list[Row] = []
    for check in checks:
        gold_series = to_series(
            guarded_query(client, render_sql(check, start, end, gold), max_bytes)
        )
        mf = to_series(
            guarded_query(client, explain(check.metric, start, end), max_bytes)
        )
        rows.extend(compare(check.metric, check.kind, gold_series, mf))
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--start", default=DEFAULT_START, help="First day (default: %(default)s)"
    )
    p.add_argument("--end", default=DEFAULT_END, help="Last day (default: %(default)s)")
    p.add_argument("--metrics", nargs="+", help="Only these metrics (default: all)")
    p.add_argument("--max-bytes", type=int, default=dry_run.DEFAULT_MAX_BYTES)
    p.add_argument(
        "--target",
        choices=("ai", "ci"),
        default="ai",
        help="ai: ccl_gold as ai-reader (default). ci: ${DBT_CI_DATASET}_gold in CI",
    )
    args = p.parse_args(argv)

    for d in (args.start, args.end):
        date.fromisoformat(d)  # rejects anything but YYYY-MM-DD before it reaches SQL

    by_name = {c.metric: c for c in CHECKS}
    unknown = sorted(set(args.metrics or []) - set(by_name))
    if unknown:
        print(f"ERROR: no check for {', '.join(unknown)}", file=sys.stderr)
        return EXIT_ERROR
    checks = [by_name[m] for m in args.metrics] if args.metrics else list(CHECKS)

    try:
        rows = run(
            checks,
            bigquery_client(args.target),
            args.start,
            args.end,
            args.max_bytes,
            gold=gold_dataset(args.target),
            explain=functools.partial(mf_explain, target=args.target),
        )
    except QueryRefused as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(f"{'metric':<26} {'period':<10} {'gold':>14} {'mf':>14}  result")
    for r in rows:
        print(
            f"{r.metric:<26} {r.period:<10} {_fmt(r.gold):>14} {_fmt(r.mf):>14}  "
            f"{'ok' if r.ok else 'MISMATCH'}"
        )
    bad = [r for r in rows if not r.ok]
    checked = sorted({r.metric for r in rows})
    missing = sorted({c.metric for c in checks} - set(checked))
    if missing:
        print(f"FAIL: no rows in the window for {', '.join(missing)}", file=sys.stderr)
        return EXIT_MISMATCH
    if bad:
        print(f"FAIL: {len(bad)} of {len(rows)} values differ", file=sys.stderr)
        return EXIT_MISMATCH
    print(f"OK: {len(rows)} values across {len(checked)} metrics match")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
