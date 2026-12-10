"""End-to-end tests of the tools with a fake BigQuery and a fake mf: guardrails, provenance, audit."""

from __future__ import annotations

import asyncio
import json

import pytest

from ccl_mcp import audit as audit_mod
from ccl_mcp.guards import SUPPRESSED, DryRun
from ccl_mcp.server import create_server

from .conftest import read_audit

# -- tools are registered -------------------------------------------------------------------


def test_server_exposes_the_four_tools(make_service) -> None:
    service, _, _ = make_service()
    tools = asyncio.run(create_server(service).list_tools())
    assert sorted(t.name for t in tools) == [
        "list_metrics",
        "lookup_rows",
        "query_metric",
        "search_context",
    ]


# -- context tools --------------------------------------------------------------------------


def test_search_context_resolves_synonyms_and_returns_policies(make_service) -> None:
    service, _, _ = make_service()
    r = service.search_context("UK")
    assert r["resolves_to"] == "dimension_value:customer__country=United Kingdom"
    assert r["source"] == "context"
    assert r["policies"]["min_group_size"] == 10
    churn = service.search_context("churned")
    assert churn["resolves_to"] == "metric:at_risk_customers"
    assert any(q["id"] == "at-risk-now" for q in churn["verified_queries"])
    margin = service.search_context("margin")
    assert margin["resolves_to"].startswith("not_a_metric:")


def test_list_metrics_puts_certified_first(make_service) -> None:
    service, _, _ = make_service()
    metrics = service.list_metrics()["metrics"]
    flags = [m["certified"] for m in metrics]
    assert flags == sorted(flags, reverse=True)
    assert {m["name"] for m in metrics if m["certified"]} >= {
        "active_customers",
        "historical_clv_sek",
    }


# -- query_metric ---------------------------------------------------------------------------


def test_query_metric_adds_companions_suppresses_and_hides_them(make_service) -> None:
    rows = [
        {
            "customer__country": "Spain",
            "historical_clv_sek": 1200.0,
            "ordering_customers": 500,
        },
        {
            "customer__country": "Austria",
            "historical_clv_sek": 900.0,
            "ordering_customers": 3,
        },
    ]
    service, runner, explain = make_service(rows=rows)
    r = service.query_metric(["historical_clv_sek"], ["customer__country"])
    assert r["status"] == "ok"
    assert "historical_clv_sek,ordering_customers" in explain.calls[0]
    assert ["--limit", "100"] == explain.calls[0][-2:]
    assert r["rows"] == [
        {"customer__country": "Spain", "historical_clv_sek": 1200.0},
        {"customer__country": "Austria", "historical_clv_sek": SUPPRESSED},
    ]
    assert "ordering_customers" not in r["columns"]
    assert r["suppressed_cells"] == 1
    assert (
        runner.dry_runs == runner.runs
    )  # the SQL that ran is the SQL that was dry-run


def test_ungrouped_total_under_threshold_is_suppressed(make_service) -> None:
    service, _, _ = make_service(rows=[{"reachable_customers": 4}])
    r = service.query_metric(
        ["reachable_customers"],
        where=["{{ Dimension('customer__country') }} = 'Austria'"],
    )
    assert r["rows"] == [{"reachable_customers": SUPPRESSED}]


def test_retention_uses_its_exact_denominator_as_companion(make_service) -> None:
    service, _, explain = make_service(
        rows=[{"retention_rate_m1": 0.5, "retention_cohort_size_m1": 8}]
    )
    r = service.query_metric(["retention_rate_m1"])
    assert "retention_rate_m1,retention_cohort_size_m1" in explain.calls[0]
    assert r["rows"] == [{"retention_rate_m1": SUPPRESSED}]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"metrics": []}, "at least one metric"),
        ({"metrics": ["profit"]}, "unknown metric"),
        (
            {"metrics": ["active_customers"], "group_by": ["customer__email"]},
            "unknown group_by",
        ),
        (
            {"metrics": ["active_customers"], "where": ["1=1 or true"]},
            "must reference a dimension",
        ),
        (
            {"metrics": ["active_customers"], "time_range": {"start": "last year"}},
            "YYYY-MM-DD",
        ),
        (
            {
                "metrics": ["active_customers"],
                "time_range": {"start": "2025-02-01", "end": "2025-01-01"},
            },
            "after",
        ),
    ],
)
def test_query_metric_validates_before_running_anything(
    make_service, kwargs, reason
) -> None:
    service, runner, explain = make_service()
    r = service.query_metric(**kwargs)
    assert r["status"] == "blocked" and reason in r["reason"]
    assert explain.calls == [] and runner.dry_runs == [] and runner.runs == []


def test_generated_sql_naming_restricted_pii_or_pii_columns_is_blocked(
    make_service,
) -> None:
    for sql in (
        "SELECT x FROM `p`.`ccl_restricted_pii`.`customers_pii`",
        "SELECT email FROM `p`.`ccl_gold`.`dim_customers`",
    ):
        service, runner, _ = make_service(mf_sql=sql)
        r = service.query_metric(["active_customers"])
        assert r["status"] == "blocked"
        assert runner.dry_runs == []


def test_query_metric_dry_run_outside_allowed_datasets_is_blocked(make_service) -> None:
    dry = DryRun(10, "SELECT", ("ccl-surendrathota-01.ccl_staging.stg_users",))
    service, runner, _ = make_service(dry=dry)
    r = service.query_metric(["active_customers"])
    assert r["status"] == "blocked" and "outside" in r["reason"]
    assert runner.runs == []


def test_query_metric_output_with_email_is_blocked(make_service) -> None:
    rows = [{"customer__country": "jane@example.com", "active_customers": 50}]
    service, _, _ = make_service(rows=rows)
    r = service.query_metric(["active_customers"], ["customer__country"])
    assert r["status"] == "blocked" and "email" in r["reason"]
    assert "rows" not in r


# -- provenance -----------------------------------------------------------------------------


def test_certified_metrics_are_labelled_certified(make_service) -> None:
    service, _, _ = make_service(rows=[{"active_customers": 50}])
    r = service.query_metric(["active_customers"])
    assert r["source"] == "certified_metric"
    assert "Certified" in r["provenance"] and "owner growth" in r["provenance"]


def test_uncertified_metrics_are_labelled_uncertified(make_service) -> None:
    service, _, _ = make_service(rows=[{"cohort_customers": 50}])
    r = service.query_metric(["cohort_customers"])
    assert r["source"] == "semantic_layer_uncertified"
    assert "not all certified" in r["provenance"]


def test_gold_lookups_are_labelled_not_governed(make_service) -> None:
    service, _, _ = make_service(rows=[{"department": "Men", "n": 5}])
    r = service.lookup_rows(
        "select department, count(*) as n from ccl_gold.dim_products group by department"
    )
    assert r["source"] == "gold_lookup" and r["governed"] is False
    assert r["provenance"].startswith("Not governed")


# -- lookup_rows ----------------------------------------------------------------------------

CUSTOMER_SQL = (
    "select country, count(distinct customer_key) as customer_count "
    "from ccl_gold.dim_customers group by country"
)


def test_lookup_rows_drops_small_groups_on_customer_tables(make_service) -> None:
    rows = [
        {"country": "Spain", "customer_count": 400},
        {"country": "Austria", "customer_count": 3},
    ]
    service, runner, _ = make_service(rows=rows)
    r = service.lookup_rows(CUSTOMER_SQL)
    assert r["rows"] == [{"country": "Spain", "customer_count": 400}]
    assert r["suppressed_rows"] == 1
    assert runner.dry_runs == runner.runs and runner.runs[0].endswith("LIMIT 101")


def test_lookup_rows_returns_at_most_100_rows(make_service) -> None:
    rows = [{"brand": f"b{i}"} for i in range(101)]
    service, _, _ = make_service(rows=rows)
    r = service.lookup_rows("select brand from ccl_gold.dim_products")
    assert r["row_count"] == 100 and r["truncated"] is True


@pytest.mark.parametrize(
    "sql",
    [
        "select * from ccl_gold.dim_products",
        "select count(*) from ccl_restricted_pii.customers_pii",
        "select email from ccl_gold.dim_customers",
        "delete from ccl_gold.dim_products where true",
        "select country, count(*) as n from ccl_gold.dim_customers group by country",
    ],
)
def test_lookup_rows_refuses_before_reaching_bigquery(make_service, sql: str) -> None:
    service, runner, _ = make_service()
    r = service.lookup_rows(sql)
    assert r["status"] == "blocked"
    assert runner.dry_runs == [] and runner.runs == []


def test_lookup_rows_output_with_phone_is_blocked(make_service) -> None:
    service, _, _ = make_service(rows=[{"product_name": "Call +46 70 123 45 67"}])
    r = service.lookup_rows("select product_name from ccl_gold.dim_products")
    assert r["status"] == "blocked" and "phone" in r["reason"]


# -- audit log ------------------------------------------------------------------------------


def test_every_call_is_audited_with_all_fields(make_service, audit_path) -> None:
    rows = [
        {
            "customer__country": "Spain",
            "historical_clv_sek": 1.0,
            "ordering_customers": 3,
        }
    ]
    service, _, _ = make_service(rows=rows)
    service.search_context("UK")
    service.list_metrics()
    service.query_metric(["historical_clv_sek"], ["customer__country"])
    service.lookup_rows("select * from ccl_gold.dim_products")

    records = read_audit(audit_path)
    assert [r["tool"] for r in records] == [
        "search_context",
        "list_metrics",
        "query_metric",
        "lookup_rows",
    ]
    for r in records:
        assert list(r) == list(audit_mod.FIELDS)
        assert r["ts"].endswith("+00:00") and len(r["call_id"]) == 32
    q, lk = records[2], records[3]
    assert q["status"] == "ok" and q["generated_sql"].startswith("SELECT")
    assert q["arguments"]["metrics"] == ["historical_clv_sek"]
    assert (
        q["rows_returned"] == 1
        and q["suppressed"] == 1
        and q["bytes_processed"] == 1000
    )
    assert q["source"] == "certified_metric"
    assert lk["status"] == "blocked" and "SELECT *" in lk["blocked_reason"]
    assert (
        lk["generated_sql"] == "select * from ccl_gold.dim_products"
        and lk["rows_returned"] == 0
    )


def test_audit_never_contains_result_values(make_service, audit_path) -> None:
    service, _, _ = make_service(rows=[{"department": "Secret Department", "n": 5}])
    service.lookup_rows(
        "select department, count(*) as n from ccl_gold.dim_products group by department"
    )
    assert "Secret Department" not in audit_path.read_text()


def test_blocked_mf_sql_is_still_logged(make_service, audit_path) -> None:
    service, _, _ = make_service(mf_sql="SELECT email FROM t")
    service.query_metric(["active_customers"])
    record = read_audit(audit_path)[-1]
    assert (
        record["status"] == "blocked"
        and record["generated_sql"] == "SELECT email FROM t"
    )


def test_errors_are_audited_and_reported(make_service, audit_path) -> None:
    service, runner, _ = make_service()

    def boom(sql, max_bytes):
        raise RuntimeError("bigquery unavailable")

    runner.run = boom
    r = service.lookup_rows("select brand from ccl_gold.dim_products")
    assert r["status"] == "error" and "bigquery unavailable" in r["reason"]
    assert read_audit(audit_path)[-1]["status"] == "error"


def test_audit_schema_matches_the_logged_fields() -> None:
    from pathlib import Path

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "audit_schema.json").read_text()
    )
    assert [f["name"] for f in schema] == list(audit_mod.FIELDS)
