"""Ask the dashboard questions twice, through the MCP server and the marts, and compare.

For each saved query (context.json saved_queries) and its metrics, the same question
(same group_by; months in a fixed window for time-grouped queries) is answered:
  - through the MCP server's query_metric tool, over the MCP protocol (in-process client),
    as ai-reader, with all of its guardrails and suppression;
  - from the mart ccl_certified_metrics.<saved query>, as ai-reader, after the same
    guards and a dry run.
Cells are compared one by one: counts exactly, ratios within 0.0001, amounts within 0.01
(config.meta.value_type). A cell suppressed on one side must be suppressed on the other;
empty cells on both sides are skipped. Results go to docs/parity-results.md.

Run it right after scripts/export_certified_metrics.py (the nightly job does), so both
sides see the same build and as_of_date.

    uv run python scripts/parity.py
    uv run python scripts/parity.py --start 2025-01-01 --end 2025-06-30 --output docs/parity-results.md

Exit codes: 0 all match, 1 a mismatch or a failed question, 2 bad input.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ccl_mcp import config, guards
from ccl_mcp.bigquery import BigQueryRunner
from ccl_mcp.context import Context
from ccl_mcp.guards import SUPPRESSED
from ccl_mcp.server import Service, create_server

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "parity-results.md"
DEFAULT_START, DEFAULT_END = "2025-01-01", "2025-06-30"
TOLERANCE = {"count": 0.0, "ratio": 0.0001, "amount": 0.01}
CHUNK = 8  # metrics per query_metric call (the tool allows 10)
SUPP = "suppressed"


@dataclass
class Result:
    saved_query: str
    metric: str
    value_type: str
    compared: int = 0
    suppressed: int = 0
    mismatches: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and not self.mismatches


def cell(value: Any, suppressed: bool = False) -> Any:
    """Normalize one side's cell: SUPP, None (empty) or a number."""
    if suppressed or value == SUPPRESSED:
        return SUPP
    return value


def key_of(row: Mapping[str, Any], group_by: Sequence[str]) -> tuple:
    out = []
    for dim in group_by:
        value = row.get(dim)
        out.append(
            str(value)[:10] if dim.startswith("metric_time") and value else value
        )
    return tuple(out)


def values_match(value_type: str, a: Any, b: Any) -> bool:
    if a == SUPP or b == SUPP:
        return a == b
    if value_type == "count":
        return float(a) == float(b)
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=TOLERANCE[value_type])


def compare(
    result: Result,
    group_by: Sequence[str],
    mcp_rows: Sequence[Mapping[str, Any]],
    mart_rows: Sequence[Mapping[str, Any]],
) -> None:
    """Fill result with cell counts and mismatches for result.metric."""
    m = result.metric
    mcp = {key_of(r, group_by): cell(r.get(m)) for r in mcp_rows}
    mart = {
        key_of(r, group_by): cell(r.get(m), m in (r.get("suppressed_metrics") or []))
        for r in mart_rows
    }
    for key in sorted(set(mcp) | set(mart), key=lambda k: tuple(str(x) for x in k)):
        a, b = mcp.get(key), mart.get(key)
        if a is None and b is None:
            continue
        label = ", ".join(str(x) for x in key) or "(total)"
        if a is None or b is None:
            result.mismatches.append(f"{label}: MCP {a!r} vs mart {b!r}")
            continue
        result.compared += 1
        if a == SUPP and b == SUPP:
            result.suppressed += 1
        elif not values_match(result.value_type, a, b):
            result.mismatches.append(f"{label}: MCP {a!r} vs mart {b!r}")


def mart_sql(
    saved_query: Mapping[str, Any], metrics: Sequence[str], start: str, end: str
) -> str:
    cols = ", ".join([*saved_query["group_by"], *metrics, "suppressed_metrics"])
    sql = f"SELECT {cols} FROM `{config.PROJECT}.{saved_query['mart']}`"
    time_dims = [g for g in saved_query["group_by"] if g.startswith("metric_time")]
    if time_dims:
        sql += f" WHERE {time_dims[0]} BETWEEN DATE '{start}' AND DATE '{end}'"
    return sql


def read_mart(runner, sql: str) -> list[dict[str, Any]]:
    guards.check_forbidden_names(sql)
    guards.check_dry_run(runner.dry_run(sql), {"ccl_certified_metrics"})
    return runner.run(sql, config.MAX_BYTES)[1]


async def ask_mcp(client, metrics, group_by, time_range) -> dict[str, Any]:
    args: dict[str, Any] = {"metrics": list(metrics), "group_by": list(group_by)}
    if time_range:
        args["time_range"] = time_range
    response = await client.call_tool("query_metric", args)
    return response.structured_content or {}


async def run_parity(
    context: Context, service: Service, runner, start: str, end: str
) -> tuple[list[Result], dict[str, Any]]:
    from fastmcp import Client

    results: list[Result] = []
    versions: dict[str, Any] = {}
    async with Client(create_server(service)) as client:
        for sq in context.data.get("saved_queries", []):
            timed = any(g.startswith("metric_time") for g in sq["group_by"])
            time_range = {"start": start, "end": end} if timed else None
            meta = read_mart(
                runner,
                f"SELECT ANY_VALUE(metric_version) AS v, MAX(exported_at) AS t, COUNT(*) AS n "
                f"FROM `{config.PROJECT}.{sq['mart']}`",
            )
            versions[sq["name"]] = meta[0] if meta else {}
            for i in range(0, len(sq["metrics"]), CHUNK):
                chunk = sq["metrics"][i : i + CHUNK]
                chunk_results = [
                    Result(sq["name"], m, context.metrics[m]["value_type"])
                    for m in chunk
                ]
                results.extend(chunk_results)
                try:
                    answer = await ask_mcp(client, chunk, sq["group_by"], time_range)
                    if answer.get("status") != "ok":
                        raise RuntimeError(
                            f"MCP {answer.get('status')}: {answer.get('reason')}"
                        )
                    if answer.get("truncated"):
                        raise RuntimeError(
                            "MCP answer truncated at 100 rows; narrow the window"
                        )
                    mart_rows = read_mart(runner, mart_sql(sq, chunk, start, end))
                except Exception as exc:  # noqa: BLE001 - reported per question
                    for r in chunk_results:
                        r.error = f"{type(exc).__name__}: {exc}"
                    continue
                for r in chunk_results:
                    compare(r, sq["group_by"], answer["rows"], mart_rows)
    return results, versions


def render(
    results: Sequence[Result],
    versions: Mapping[str, Any],
    start: str,
    end: str,
    now: str,
) -> str:
    ok = all(r.ok for r in results)
    lines = [
        "# Parity: MCP server vs certified marts",
        "",
        "Generated by `scripts/parity.py`. Each dashboard question is answered through the MCP "
        "server's `query_metric` tool (MetricFlow, as `ai-reader`, with its guardrails) and from "
        "the mart `ccl_certified_metrics.<saved query>` written by "
        "`scripts/export_certified_metrics.py`.",
        "",
        f"- **Result:** {'PASS' if ok else 'FAIL'}: "
        f"{sum(r.ok for r in results)} of {len(results)} metric questions match",
        f"- **Run at:** {now}",
        f"- **Window:** {start} to {end} for time-grouped saved queries (by month); snapshot "
        "queries in full",
        "- **Tolerance:** counts exact, ratios 0.0001, amounts 0.01. Suppressed cells (groups "
        "under 10 customers) must be suppressed on both sides.",
        "",
        "## Marts",
        "",
        "| Saved query | metric_version | exported_at | Rows |",
        "| --- | --- | --- | --- |",
    ]
    for name, v in sorted(versions.items()):
        lines.append(f"| `{name}` | `{v.get('v')}` | {v.get('t')} | {v.get('n')} |")
    lines += [
        "",
        "## Results",
        "",
        "| Saved query | Metric | Type | Cells compared | Suppressed on both | Result |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        status = (
            "match"
            if r.ok
            else ("error" if r.error else f"{len(r.mismatches)} mismatches")
        )
        lines.append(
            f"| `{r.saved_query}` | `{r.metric}` | {r.value_type} | {r.compared} | "
            f"{r.suppressed} | {status} |"
        )
    problems = [r for r in results if not r.ok]
    if problems:
        lines += ["", "## Mismatches and errors", ""]
        for r in problems:
            detail = [r.error] if r.error else r.mismatches[:20]
            more = len(r.mismatches) - 20
            lines.append(f"- `{r.saved_query}.{r.metric}`: " + "; ".join(detail))
            if more > 0:
                lines.append(f"  - ... and {more} more")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--start", default=DEFAULT_START)
    p.add_argument("--end", default=DEFAULT_END)
    p.add_argument("--output", type=Path, default=OUTPUT)
    args = p.parse_args(argv)
    for d in (args.start, args.end):
        dt.date.fromisoformat(d)

    context = Context.load()
    if not context.data.get("saved_queries"):
        print(
            "ERROR: context.json lists no saved queries; run build_context.py",
            file=sys.stderr,
        )
        return 2
    service = Service.default()
    runner = BigQueryRunner()  # ai-reader, like the MCP server
    results, versions = asyncio.run(
        run_parity(context, service, runner, args.start, args.end)
    )
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(results, versions, args.start, args.end, now))

    bad = [r for r in results if not r.ok]
    for r in bad:
        print(
            f"FAIL {r.saved_query}.{r.metric}: {r.error or r.mismatches[:3]}",
            file=sys.stderr,
        )
    print(
        f"{'OK' if not bad else 'FAIL'}: {len(results) - len(bad)} of {len(results)} match; wrote {args.output}"
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
