"""Tests for scripts/kpi_checks.py, plus the governance rules on certified metric YAML."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

ROOT = Path(__file__).parents[2]
METRICS_DIR = ROOT / "dbt" / "models" / "semantic" / "metrics"

_SPEC = importlib.util.spec_from_file_location(
    "kpi_checks", Path(__file__).parents[1] / "kpi_checks.py"
)
kpi = importlib.util.module_from_spec(_SPEC)
sys.modules["kpi_checks"] = kpi  # dataclasses look the module up
_SPEC.loader.exec_module(kpi)

# Owner of each metric file; CODEOWNERS routes the file to the same owner.
FILE_OWNERS = {
    "growth.yml": "growth",
    "finance.yml": "finance",
    "crm.yml": "crm",
    "_building_blocks.yml": "analytics-engineering",
}


def _metrics() -> list[tuple[str, dict]]:
    out = []
    for path in sorted(METRICS_DIR.glob("*.yml")):
        for metric in yaml.safe_load(path.read_text()).get("metrics", []):
            out.append((path.name, metric))
    return out


def _certified() -> list[tuple[str, dict]]:
    return [(f, m) for f, m in _metrics() if m["config"]["meta"]["certified"] is True]


# -- comparison -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "gold", "mf", "expected"),
    [
        ("count", 10, 10, True),
        ("count", 10, 11, False),
        ("count", 10, 10.0000001, False),
        ("amount", 100.0, 100.009, True),
        ("amount", 100.0, 100.02, False),
        ("ratio", 0.25, 0.25005, True),
        ("ratio", 0.25, 0.2502, False),
        ("ratio", None, None, True),
        ("ratio", None, 0.1, False),
    ],
)
def test_values_match(kind: str, gold, mf, expected: bool) -> None:
    assert kpi.values_match(kind, gold, mf) is expected


def test_unknown_kind_is_an_error() -> None:
    with pytest.raises(ValueError):
        kpi.values_match("percent", 1, 1)


def test_compare_flags_a_period_missing_on_either_side() -> None:
    rows = kpi.compare(
        "m",
        "count",
        {"2025-01-01": 5, "2025-02-01": 6},
        {"2025-02-01": 6, "2025-03-01": 7},
    )
    assert [(r.period, r.ok) for r in rows] == [
        ("2025-01-01", False),
        ("2025-02-01", True),
        ("2025-03-01", False),
    ]


def test_normalize_period_accepts_date_datetime_and_timestamp() -> None:
    assert kpi.normalize_period(date(2025, 1, 1)) == "2025-01-01"
    assert (
        kpi.normalize_period(datetime(2025, 1, 1, tzinfo=timezone.utc)) == "2025-01-01"
    )
    assert kpi.normalize_period("2025-01-01 00:00:00+00") == "2025-01-01"


# -- SQL and guards ---------------------------------------------------------------------


@pytest.mark.parametrize("check", kpi.CHECKS, ids=lambda c: c.metric)
def test_rendered_sql_is_complete_and_reads_only_gold(check) -> None:
    sql = kpi.render_sql(check, "2025-01-01", "2025-06-30", kpi.gold_dataset("ai"))
    assert "{" not in sql and "}" not in sql
    assert "restricted_pii" not in sql
    assert "ccl_gold" in sql
    assert "date '2025-01-01'" in sql or "2025-01-01" in sql


def _client(statement_type: str = "SELECT", total_bytes: int = 1000) -> MagicMock:
    client = MagicMock()
    dry = MagicMock(total_bytes_processed=total_bytes, statement_type=statement_type)
    real = MagicMock()
    real.result.return_value = [{"period": date(2025, 1, 1), "value": 3}]
    client.query.side_effect = lambda sql, job_config, location: (
        dry if job_config.dry_run else real
    )
    return client


def test_guarded_query_dry_runs_then_runs_the_same_sql_with_a_byte_cap() -> None:
    client = _client()
    assert kpi.guarded_query(client, "select 1", 10_000) == [(date(2025, 1, 1), 3)]
    (dry_call, real_call) = client.query.call_args_list
    assert dry_call.args[0] == real_call.args[0] == "select 1"
    assert dry_call.kwargs["job_config"].dry_run is True
    assert real_call.kwargs["job_config"].maximum_bytes_billed == 10_000


@pytest.mark.parametrize("dataset", ["ccl_restricted_pii", "ci_pr_3_restricted_pii"])
def test_guarded_query_refuses_restricted_pii_without_calling_bigquery(
    dataset: str,
) -> None:
    client = _client()
    with pytest.raises(kpi.QueryRefused):
        kpi.guarded_query(client, f"select * from {dataset}.customers_pii", 10)
    client.query.assert_not_called()


def test_gold_dataset_per_target() -> None:
    assert kpi.gold_dataset("ai") == "`ccl-surendrathota-01.ccl_gold`"
    assert (
        kpi.gold_dataset("ci", {"DBT_CI_DATASET": "ci_pr_42"})
        == "`ccl-surendrathota-01.ci_pr_42_gold`"
    )


@pytest.mark.parametrize("value", ["", "ccl", "ci_pr_42`; select 1 --", "ci_pr_x"])
def test_ci_target_requires_a_ci_pr_dataset(value: str) -> None:
    with pytest.raises(kpi.QueryRefused):
        kpi.gold_dataset("ci", {"DBT_CI_DATASET": value})


def test_ci_target_renders_ci_gold() -> None:
    gold = kpi.gold_dataset("ci", {"DBT_CI_DATASET": "ci_pr_7"})
    sql = kpi.render_sql(kpi.CHECKS[0], "2025-01-01", "2025-06-30", gold)
    assert "ci_pr_7_gold" in sql and "ccl_gold" not in sql


@pytest.mark.parametrize(
    ("statement_type", "total"), [("INSERT", 10), ("SELECT", 10_001)]
)
def test_guarded_query_refuses_non_select_or_over_budget(
    statement_type: str, total: int
) -> None:
    client = _client(statement_type=statement_type, total_bytes=total)
    with pytest.raises(kpi.QueryRefused):
        kpi.guarded_query(client, "select 1", 10_000)
    assert client.query.call_count == 1  # only the dry run


def test_guarded_query_reads_mf_explain_output() -> None:
    client = _client()
    explain = "🔎 SQL (remove --explain to see data or add --show-dataflow-plan to see the generated dataflow plan):\n\nSELECT 1"
    kpi.guarded_query(client, explain, 10_000)
    assert client.query.call_args_list[-1].args[0] == "SELECT 1"


def test_run_compares_gold_with_mf() -> None:
    rows = kpi.run(
        [kpi.CHECKS[0]],
        _client(),
        "2025-01-01",
        "2025-06-30",
        10_000,
        gold=kpi.gold_dataset("ai"),
        explain=lambda metric, start, end: "select 1",
    )
    assert [(r.metric, r.period, r.ok) for r in rows] == [
        ("active_customers", "2025-01-01", True)
    ]


# -- governance -------------------------------------------------------------------------


def test_every_certified_metric_has_a_kpi_check_and_no_check_is_orphaned() -> None:
    certified = {m["name"] for _, m in _certified()}
    checked = {c.metric for c in kpi.CHECKS}
    assert certified == checked


def test_check_kinds_are_known() -> None:
    assert {c.kind for c in kpi.CHECKS} <= set(kpi.TOLERANCE)


@pytest.mark.parametrize(
    ("file_name", "metric"), _metrics(), ids=lambda x: x if isinstance(x, str) else ""
)
def test_metric_governance_fields(file_name: str, metric: dict) -> None:
    meta = metric["config"]["meta"]
    assert metric.get("label"), "label is required"
    assert len(metric.get("description", "")) > 40, "description needs caveats"
    assert isinstance(meta["certified"], bool)
    assert meta["owner"] == FILE_OWNERS[file_name]
    assert meta["steward"] == "analytics-engineering"
    assert meta["value_type"] in {"count", "ratio", "amount"}
    assert meta["synonyms"] and all(isinstance(s, str) for s in meta["synonyms"])
    if meta["certified"]:
        assert "Caveat" in metric["description"]


def test_codeowners_covers_every_metric_file() -> None:
    codeowners = (ROOT / ".github" / "CODEOWNERS").read_text()
    for name in FILE_OWNERS:
        assert f"/dbt/models/semantic/metrics/{name}" in codeowners
