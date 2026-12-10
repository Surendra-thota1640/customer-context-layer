"""Export each MetricFlow saved query to ccl_certified_metrics.<name> with a load job.

For every saved query in dbt/target/semantic_manifest.json:
  1. `mf query --saved-query <name> --explain` (dev target) gives the SQL;
  2. the SQL goes through the MCP server's guards (no restricted_pii or PII columns) and a
     BigQuery dry run (SELECT only, within 1 GB, only ccl_gold/ccl_semantic), then exactly
     that SQL runs, as dbt-runner;
  3. cells for groups under the minimum group size are set to NULL and named in
     suppressed_metrics, with the companion counts from context/policies.yml, the same
     rule the MCP server applies (these marts are readable through lookup_rows);
  4. metric_version (git SHA, -dirty if tracked files changed) and exported_at are added;
  5. a load job (WRITE_TRUNCATE, explicit schema) replaces ccl_certified_metrics.<name>.
     No DML: the project is a BigQuery sandbox.
  6. the table's expiry is pushed to 59 days from now (sandbox tables expire after 60), so
     the nightly run keeps the marts alive.

    cd dbt && uv run dbt parse && cd ..
    uv run python scripts/export_certified_metrics.py                # all saved queries
    uv run python scripts/export_certified_metrics.py --no-load      # everything but the load
    uv run python scripts/export_certified_metrics.py --saved-queries kpis_by_month

Exit codes: 0 all exported, 1 one or more failed, 2 bad input.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ccl_mcp import config, guards, metricflow
from ccl_mcp.bigquery import BigQueryRunner
from ccl_mcp.context import Context

ROOT = Path(__file__).resolve().parents[1]
SEMANTIC_MANIFEST = ROOT / "dbt" / "target" / "semantic_manifest.json"
DATASET = "ccl_certified_metrics"
DBT_RUNNER = f"dbt-runner@{config.PROJECT}.iam.gserviceaccount.com"
EXPIRY = dt.timedelta(days=59)

_TIME_DIM = re.compile(r"TimeDimension\(\s*'([a-z0-9_]+)'\s*,\s*'([a-z]+)'\s*\)")
_DIM = re.compile(r"Dimension\(\s*'([a-z0-9_]+)'\s*\)")


@dataclass(frozen=True)
class SavedQuery:
    name: str
    label: str
    description: str
    metrics: tuple[str, ...]
    group_by: tuple[str, ...]  # mf names: metric_time__month, customer__country

    @property
    def table(self) -> str:
        return f"{config.PROJECT}.{DATASET}.{self.name}"


def group_by_name(item: str) -> str:
    """TimeDimension('metric_time', 'month') -> metric_time__month; Dimension('a__b') -> a__b."""
    m = _TIME_DIM.fullmatch(item.strip())
    if m:
        return f"{m.group(1)}__{m.group(2)}"
    m = _DIM.fullmatch(item.strip())
    if m:
        return m.group(1)
    raise ValueError(f"unsupported group_by {item!r}")


def load_saved_queries(semantic_manifest: Mapping[str, Any]) -> list[SavedQuery]:
    out = []
    for sq in semantic_manifest.get("saved_queries", []):
        params = sq["query_params"]
        out.append(
            SavedQuery(
                name=sq["name"],
                label=sq.get("label") or sq["name"],
                description=(sq.get("description") or "").strip(),
                metrics=tuple(params["metrics"]),
                group_by=tuple(group_by_name(g) for g in params.get("group_by") or []),
            )
        )
    return sorted(out, key=lambda q: q.name)


def missing_companions(sq: SavedQuery, companions: Mapping[str, str]) -> list[str]:
    problems = []
    for metric in sq.metrics:
        companion = companions.get(metric)
        if companion is None:
            problems.append(f"{metric} has no companion count in policies.yml")
        elif companion not in sq.metrics:
            problems.append(
                f"{metric} needs its companion {companion} in the saved query"
            )
    return problems


def git_version(root: Path = ROOT) -> str:
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return f"{sha}-dirty" if dirty else sha


def schema(sq: SavedQuery, value_types: Mapping[str, str]) -> list[dict[str, str]]:
    fields = []
    for dim in sq.group_by:
        kind = "DATE" if dim.startswith("metric_time") else "STRING"
        fields.append({"name": dim, "type": kind, "mode": "NULLABLE"})
    for metric in sq.metrics:
        kind = "INT64" if value_types[metric] == "count" else "FLOAT64"
        fields.append({"name": metric, "type": kind, "mode": "NULLABLE"})
    fields += [
        {"name": "suppressed_metrics", "type": "STRING", "mode": "REPEATED"},
        {"name": "metric_version", "type": "STRING", "mode": "REQUIRED"},
        {"name": "exported_at", "type": "TIMESTAMP", "mode": "REQUIRED"},
    ]
    return fields


def transform(
    sq: SavedQuery,
    rows: Sequence[Mapping[str, Any]],
    companions: Mapping[str, str],
    threshold: int,
    version: str,
    exported_at: str,
) -> list[dict[str, Any]]:
    """Suppress small groups, normalize dates, add version columns. Never mutates rows."""
    out = []
    for row in rows:
        small = sorted(
            m
            for m in sq.metrics
            if row.get(m) is not None  # nothing to hide in an empty cell
            and (
                not isinstance(row.get(companions[m]), (int, float))
                or row[companions[m]] < threshold
            )
        )
        record: dict[str, Any] = {}
        for dim in sq.group_by:
            value = row.get(dim)
            if dim.startswith("metric_time") and isinstance(value, str):
                value = value[:10]
            record[dim] = value
        for metric in sq.metrics:
            record[metric] = None if metric in small else row.get(metric)
        record["suppressed_metrics"] = small
        record["metric_version"] = version
        record["exported_at"] = exported_at
        out.append(record)
    return out


def dbt_runner_client():
    import google.auth
    from google.auth import impersonated_credentials
    from google.cloud import bigquery

    source, _ = google.auth.default()
    creds = impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=DBT_RUNNER,
        target_scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    return bigquery.Client(
        project=config.PROJECT, credentials=creds, location=config.LOCATION
    )


def load(
    client, sq: SavedQuery, records: list[dict], fields: list[dict], version: str
) -> None:
    from google.cloud import bigquery

    job_config = bigquery.LoadJobConfig(
        schema=[
            bigquery.SchemaField(f["name"], f["type"], mode=f["mode"]) for f in fields
        ],
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
    )
    client.load_table_from_json(
        records, sq.table, job_config=job_config, location=config.LOCATION
    ).result()
    table = client.get_table(sq.table)
    table.expires = dt.datetime.now(dt.UTC) + EXPIRY
    table.description = (
        f"{sq.label}. Exported from MetricFlow saved query {sq.name} by "
        f"scripts/export_certified_metrics.py at metric_version {version}. Cells for groups "
        "under 10 customers are NULL and listed in suppressed_metrics."
    )
    client.update_table(table, ["expires", "description"])


def export_one(
    sq: SavedQuery,
    context: Context,
    runner: BigQueryRunner,
    client,
    version: str,
    exported_at: str,
    explain=metricflow.explain,
    do_load: bool = True,
) -> int:
    problems = missing_companions(sq, context.companions)
    if problems:
        raise guards.Blocked("; ".join(problems))
    sql = explain(["--saved-query", sq.name], target="dev")
    guards.check_forbidden_names(sql)
    dry = runner.dry_run(sql)
    guards.check_dry_run(dry, config.METRIC_DATASETS)
    _, rows = runner.run(sql, config.MAX_BYTES)
    records = transform(
        sq, rows, context.companions, context.min_group_size, version, exported_at
    )
    value_types = {name: m["value_type"] for name, m in context.metrics.items()}
    if do_load:
        load(client, sq, records, schema(sq, value_types), version)
    suppressed = sum(len(r["suppressed_metrics"]) for r in records)
    print(
        f"{'loaded' if do_load else 'checked'} {sq.table}: {len(records)} rows, "
        f"{suppressed} suppressed cells, {dry.bytes_processed:,} bytes scanned"
    )
    return len(records)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--semantic-manifest", type=Path, default=SEMANTIC_MANIFEST)
    p.add_argument("--saved-queries", nargs="+", help="Only these (default: all)")
    p.add_argument(
        "--no-load", action="store_true", help="Run and check, but don't load"
    )
    args = p.parse_args(argv)

    try:
        all_queries = load_saved_queries(json.loads(args.semantic_manifest.read_text()))
        context = Context.load()
    except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    by_name = {q.name: q for q in all_queries}
    unknown = sorted(set(args.saved_queries or []) - set(by_name))
    if unknown or not all_queries:
        print(
            f"ERROR: unknown or no saved queries: {unknown or 'none defined'}",
            file=sys.stderr,
        )
        return 2
    queries = (
        [by_name[n] for n in args.saved_queries] if args.saved_queries else all_queries
    )

    version = git_version()
    exported_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    client = dbt_runner_client()
    runner = BigQueryRunner(client)
    failed = []
    for sq in queries:
        try:
            export_one(
                sq,
                context,
                runner,
                client,
                version,
                exported_at,
                do_load=not args.no_load,
            )
        except Exception as exc:  # noqa: BLE001 - report and continue with the rest
            failed.append(sq.name)
            print(f"FAIL {sq.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
    if failed:
        print(f"FAIL: {len(failed)} of {len(queries)} saved queries", file=sys.stderr)
        return 1
    print(f"OK: {len(queries)} saved queries at metric_version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
