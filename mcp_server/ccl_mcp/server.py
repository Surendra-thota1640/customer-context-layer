"""FastMCP server: search_context, list_metrics, query_metric, lookup_rows.

    uv run ccl-mcp            # stdio, e.g. from .mcp.json

Every response carries `source`:
  certified_metric            all metrics certified (governed semantic layer)
  semantic_layer_uncertified  includes uncertified building-block metrics
  gold_lookup                 ad-hoc SQL on gold: not governed
  context                     glossary/metric metadata, no data
Every call is appended to logs/audit.jsonl, including blocked and failed ones.
"""

from __future__ import annotations

import datetime as dt
import shlex
import time
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from fastmcp import FastMCP
from pydantic import BaseModel, Field

from ccl_mcp import config, guards, metricflow
from ccl_mcp.audit import AuditLog
from ccl_mcp.bigquery import BigQueryRunner, Runner
from ccl_mcp.context import Context
from ccl_mcp.guards import Blocked

MAX_METRICS = 10
NOT_GOVERNED = (
    "Not governed: an ad-hoc lookup on gold tables, not a certified metric. Numbers may not "
    "match certified definitions; use query_metric for metric questions."
)


class TimeRange(BaseModel):
    start: str | None = Field(None, description="First day, YYYY-MM-DD (inclusive)")
    end: str | None = Field(None, description="Last day, YYYY-MM-DD (inclusive)")


def _iso_date(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise Blocked(f"time_range.{name} must be YYYY-MM-DD, got {value!r}") from exc


class Service:
    def __init__(
        self,
        context: Context,
        runner: Runner,
        explain: Callable[[Sequence[str]], str] = metricflow.explain,
        audit: AuditLog | None = None,
    ) -> None:
        self.context = context
        self.runner = runner
        self.explain = explain
        self.audit = audit or AuditLog()

    @classmethod
    def default(cls) -> Service:
        return cls(Context.load(), BigQueryRunner())

    # -- audit wrapper -----------------------------------------------------------------------

    def _call(self, tool: str, arguments: dict[str, Any], fn) -> dict[str, Any]:
        trace: dict[str, Any] = {}
        started = time.monotonic()
        status, reason, response = "ok", None, None
        try:
            response = fn(trace)
        except Blocked as exc:
            status, reason = "blocked", str(exc)
        except Exception as exc:  # noqa: BLE001 - reported to the caller and the audit log
            status, reason = "error", f"{type(exc).__name__}: {exc}"
        if response is None:
            response = {
                "status": status,
                "reason": reason,
                "source": trace.get("source") or "none",
                "provenance": "No data returned: the call was refused or failed.",
            }
        self.audit.write(
            call_id=uuid.uuid4().hex,
            tool=tool,
            arguments=arguments,
            status=status,
            blocked_reason=reason,
            source=response.get("source"),
            generated_sql=trace.get("sql"),
            bytes_processed=trace.get("bytes"),
            rows_returned=response.get("row_count", 0) if status == "ok" else 0,
            suppressed=trace.get("suppressed"),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return response

    # -- tools --------------------------------------------------------------------------------

    def search_context(self, term: str) -> dict[str, Any]:
        def fn(trace):
            trace["source"] = "context"
            if not term or not term.strip():
                raise Blocked("term is empty")
            result = self.context.search(term)
            return {"status": "ok", "source": "context", **result, "row_count": 0}

        return self._call("search_context", {"term": term}, fn)

    def list_metrics(self) -> dict[str, Any]:
        def fn(trace):
            trace["source"] = "context"
            metrics = sorted(
                self.context.metrics.values(),
                key=lambda m: (not m["certified"], m["name"]),
            )
            return {
                "status": "ok",
                "source": "context",
                "metrics": [
                    {
                        k: m.get(k)
                        for k in (
                            "name",
                            "label",
                            "certified",
                            "owner",
                            "steward",
                            "synonyms",
                            "description",
                        )
                    }
                    for m in metrics
                ],
                "note": "Prefer certified metrics. Uncertified ones are building blocks.",
                "row_count": 0,
            }

        return self._call("list_metrics", {}, fn)

    def query_metric(
        self,
        metrics: Sequence[str],
        group_by: Sequence[str] | None = None,
        where: Sequence[str] | None = None,
        time_range: TimeRange | dict | None = None,
    ) -> dict[str, Any]:
        if isinstance(time_range, BaseModel):
            time_range = time_range.model_dump()
        arguments = {
            "metrics": list(metrics or []),
            "group_by": list(group_by or []),
            "where": list(where or []),
            "time_range": time_range,
        }

        def fn(trace):
            ctx = self.context
            names = arguments["metrics"]
            if not names:
                raise Blocked("name at least one metric (see list_metrics)")
            if len(names) > MAX_METRICS:
                raise Blocked(f"at most {MAX_METRICS} metrics per query")
            for name in names:
                if name not in ctx.metrics:
                    raise Blocked(
                        f"unknown metric {name!r} (see list_metrics or search_context)"
                    )
            for dim in arguments["group_by"]:
                if not ctx.dimension_ok(dim):
                    raise Blocked(f"unknown group_by dimension {dim!r}")
            for clause in arguments["where"]:
                guards.check_where(clause, ctx.dimension_ok)
            tr = time_range or {}
            start, end = (
                _iso_date(tr.get("start"), "start"),
                _iso_date(tr.get("end"), "end"),
            )
            if start and end and start > end:
                raise Blocked("time_range.start is after time_range.end")

            companions = ctx.companions
            missing = [m for m in names if m not in companions]
            if missing:
                raise Blocked(
                    f"no companion count for {missing}, so the minimum group size can't be enforced"
                )
            all_certified = all(ctx.metrics[m]["certified"] for m in names)
            trace["source"] = (
                "certified_metric" if all_certified else "semantic_layer_uncertified"
            )

            query_metrics = list(
                dict.fromkeys([*names, *(companions[m] for m in names)])
            )
            order = [g for g in arguments["group_by"] if g.startswith("metric_time")]
            args = metricflow.mf_args(
                query_metrics,
                arguments["group_by"],
                arguments["where"],
                start,
                end,
                order,
            )
            sql = self.explain(args)
            trace["sql"] = sql
            guards.check_forbidden_names(sql)
            dry = self.runner.dry_run(sql)
            trace["bytes"] = dry.bytes_processed
            guards.check_dry_run(dry, config.METRIC_DATASETS)

            columns, rows = self.runner.run(sql, config.MAX_BYTES)
            suppressed = guards.suppress_metric_cells(
                rows, names, companions, ctx.min_group_size
            )
            trace["suppressed"] = suppressed
            hidden = set(query_metrics) - set(names)
            columns = [c for c in columns if c not in hidden]
            rows = [{k: v for k, v in row.items() if k not in hidden} for row in rows]
            guards.scan_output(rows, columns)

            owners = ", ".join(
                f"{m} ({'certified' if ctx.metrics[m]['certified'] else 'not certified'}, owner "
                f"{ctx.metrics[m]['owner']})"
                for m in names
            )
            provenance = (
                f"Certified metrics from the governed semantic layer (MetricFlow): {owners}."
                if all_certified
                else f"From the semantic layer, but not all certified: {owners}. Treat "
                "uncertified metrics as building blocks, not reported KPIs."
            )
            return {
                "status": "ok",
                "source": trace["source"],
                "provenance": provenance,
                "metrics": [
                    {
                        k: ctx.metrics[m].get(k)
                        for k in ("name", "label", "certified", "owner", "description")
                    }
                    for m in names
                ],
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "truncated": len(rows) >= config.ROW_LIMIT,
                "suppressed_cells": suppressed,
                "min_group_size": ctx.min_group_size,
                "mf_command": shlex.join(["mf", "query", *args]),
            }

        return self._call("query_metric", arguments, fn)

    def lookup_rows(self, sql: str) -> dict[str, Any]:
        def fn(trace):
            trace["source"] = "gold_lookup"
            trace["sql"] = sql
            plan = guards.plan_lookup(sql, self.context.customer_tables())
            trace["sql"] = plan.sql
            dry = self.runner.dry_run(plan.sql)
            trace["bytes"] = dry.bytes_processed
            guards.check_dry_run(dry, config.LOOKUP_DATASETS)

            columns, rows = self.runner.run(plan.sql, config.MAX_BYTES)
            truncated = len(rows) > config.ROW_LIMIT
            rows = rows[: config.ROW_LIMIT]
            dropped = 0
            if plan.customer_tables:
                rows, dropped = guards.drop_small_groups(
                    rows, self.context.min_group_size
                )
            trace["suppressed"] = dropped
            guards.scan_output(rows, columns)
            return {
                "status": "ok",
                "source": "gold_lookup",
                "governed": False,
                "provenance": NOT_GOVERNED,
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "truncated": truncated,
                "suppressed_rows": dropped,
                "min_group_size": self.context.min_group_size,
            }

        return self._call("lookup_rows", {"sql": sql}, fn)


INSTRUCTIONS = """\
Governed customer data for thelook (synthetic e-commerce). Use search_context to resolve
business words, list_metrics to see metrics, query_metric for any metric question (certified,
from MetricFlow), and lookup_rows only for aggregate questions no metric answers (not
governed). Always tell the user the answer's source: a certified metric or an ungoverned gold
lookup. Groups under 10 customers are suppressed; never try to work them out. Never ask for
personal data.
"""


def create_server(service: Service | None = None) -> FastMCP:
    holder: dict[str, Service] = {}

    def svc() -> Service:
        if "s" not in holder:
            holder["s"] = service or Service.default()
        return holder["s"]

    mcp = FastMCP("customer-context-layer", instructions=INSTRUCTIONS)
    read_only = {"readOnlyHint": True, "openWorldHint": False}

    @mcp.tool(annotations=read_only)
    def search_context(term: str) -> dict:
        """Look up a business term (e.g. "churned", "UK", "margin") in the glossary.

        Returns what it maps to (metric, dimension, dimension value, or not a metric with the
        nearest governed alternative), matching metrics and dimensions, verified queries, and
        the policies that apply.
        """
        return svc().search_context(term)

    @mcp.tool(annotations=read_only)
    def list_metrics() -> dict:
        """List every metric: name, label, certified flag, owner, synonyms and caveats."""
        return svc().list_metrics()

    @mcp.tool(annotations=read_only)
    def query_metric(
        metrics: list[str],
        group_by: list[str] | None = None,
        where: list[str] | None = None,
        time_range: TimeRange | None = None,
    ) -> dict:
        """Answer a metric question from the governed semantic layer (MetricFlow, as ai-reader).

        metrics: metric names from list_metrics, e.g. ["active_customers"].
        group_by: dimensions such as "metric_time__month" or "customer__country".
        where: filters like "{{ Dimension('customer__country') }} = 'United Kingdom'";
          only dimension comparisons are allowed.
        time_range: {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"} on metric_time.
        At most 100 rows. Cells for groups under 10 customers come back as "suppressed".
        """
        return svc().query_metric(metrics, group_by, where, time_range)

    @mcp.tool(annotations=read_only)
    def lookup_rows(sql: str) -> dict:
        """Run one aggregate BigQuery SELECT on ccl_gold or ccl_certified_metrics. NOT governed.

        Rules: name columns (no SELECT *); qualify tables (ccl_gold.dim_products); never select,
        filter or group by customer_key or any personal column. Queries on customer tables
        (dim_customers, fct_orders, fct_order_items, fct_customer_cohort_months) must GROUP BY
        and include COUNT(DISTINCT customer_key) AS customer_count; groups under 10 are
        dropped. Dry-run first (1 GB cap), at most 100 rows.
        """
        return svc().lookup_rows(sql)

    return mcp


def main() -> None:
    create_server().run(show_banner=False)


if __name__ == "__main__":
    main()
