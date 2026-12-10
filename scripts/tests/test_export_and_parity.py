"""Tests for scripts/export_certified_metrics.py and scripts/parity.py (no BigQuery, no mf)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

HERE = Path(__file__).parents[1]
ROOT = HERE.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


export = _load("export_certified_metrics")
parity = _load("parity")

from ccl_mcp.guards import SUPPRESSED, Blocked, DryRun  # noqa: E402

SQ = export.SavedQuery(
    name="kpis",
    label="KPIs",
    description="d",
    metrics=("active_customers", "historical_clv_sek", "ordering_customers"),
    group_by=("metric_time__month", "customer__country"),
)
COMPANIONS = {
    "active_customers": "active_customers",
    "historical_clv_sek": "ordering_customers",
    "ordering_customers": "ordering_customers",
}


# -- export: saved queries ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "name"),
    [
        ("TimeDimension('metric_time', 'month')", "metric_time__month"),
        ("Dimension('customer__country')", "customer__country"),
        (
            "TimeDimension('customer__signup_date', 'year')",
            "customer__signup_date__year",
        ),
    ],
)
def test_group_by_names(item: str, name: str) -> None:
    assert export.group_by_name(item) == name


def test_unsupported_group_by_is_an_error() -> None:
    with pytest.raises(ValueError):
        export.group_by_name("Entity('customer')")


def test_load_saved_queries_from_semantic_manifest() -> None:
    manifest = {
        "saved_queries": [
            {
                "name": "kpis",
                "label": "KPIs",
                "description": " d ",
                "query_params": {
                    "metrics": list(SQ.metrics),
                    "group_by": [
                        "TimeDimension('metric_time', 'month')",
                        "Dimension('customer__country')",
                    ],
                },
            }
        ]
    }
    assert export.load_saved_queries(manifest) == [SQ]
    assert SQ.table == "ccl-surendrathota-01.ccl_certified_metrics.kpis"


def test_missing_companions_are_reported() -> None:
    sq = export.SavedQuery("x", "x", "", ("historical_clv_sek", "profit"), ())
    assert export.missing_companions(sq, COMPANIONS) == [
        "historical_clv_sek needs its companion ordering_customers in the saved query",
        "profit has no companion count in policies.yml",
    ]
    assert export.missing_companions(SQ, COMPANIONS) == []


def test_every_saved_query_in_the_repo_includes_its_companions() -> None:
    policies = yaml.safe_load((ROOT / "context" / "policies.yml").read_text())
    companions = policies["min_group_size"]["companion_counts"]
    doc = yaml.safe_load(
        (ROOT / "dbt" / "models" / "semantic" / "saved_queries.yml").read_text()
    )
    names = []
    for raw in doc["saved_queries"]:
        sq = export.SavedQuery(
            raw["name"],
            raw["label"],
            raw["description"],
            tuple(raw["query_params"]["metrics"]),
            tuple(export.group_by_name(g) for g in raw["query_params"]["group_by"]),
        )
        assert export.missing_companions(sq, companions) == [], sq.name
        names.append(sq.name)
    assert names == [
        "kpis_by_month",
        "kpis_by_country",
        "kpis_by_traffic_source",
        "kpis_by_rfm_segment",
    ]


# -- export: transform ----------------------------------------------------------------------


def test_transform_suppresses_small_groups_and_adds_version_columns() -> None:
    rows = [
        {
            "metric_time__month": "2025-01-01T00:00:00+00:00",
            "customer__country": "Spain",
            "active_customers": 400,
            "historical_clv_sek": 1200.5,
            "ordering_customers": 380,
        },
        {
            "metric_time__month": "2025-01-01T00:00:00+00:00",
            "customer__country": "Austria",
            "active_customers": 12,
            "historical_clv_sek": 900.0,
            "ordering_customers": 3,
        },
        {
            "metric_time__month": "2025-02-01T00:00:00+00:00",
            "customer__country": "Colombia",
            "active_customers": 2,
            "historical_clv_sek": None,
            "ordering_customers": None,
        },
    ]
    original = [dict(r) for r in rows]
    out = export.transform(
        SQ, rows, COMPANIONS, 10, "abc123", "2026-12-10T03:00:00+00:00"
    )
    assert rows == original  # input untouched
    assert out[0] == {
        "metric_time__month": "2025-01-01",
        "customer__country": "Spain",
        "active_customers": 400,
        "historical_clv_sek": 1200.5,
        "ordering_customers": 380,
        "suppressed_metrics": [],
        "metric_version": "abc123",
        "exported_at": "2026-12-10T03:00:00+00:00",
    }
    assert out[1]["active_customers"] == 12
    assert out[1]["historical_clv_sek"] is None and out[1]["ordering_customers"] is None
    assert out[1]["suppressed_metrics"] == ["historical_clv_sek", "ordering_customers"]
    # Empty cells stay empty and are not listed as suppressed.
    assert out[2]["suppressed_metrics"] == ["active_customers"]


def test_schema_types_follow_value_type() -> None:
    types = {
        "active_customers": "count",
        "historical_clv_sek": "amount",
        "ordering_customers": "count",
    }
    fields = {f["name"]: (f["type"], f["mode"]) for f in export.schema(SQ, types)}
    assert fields == {
        "metric_time__month": ("DATE", "NULLABLE"),
        "customer__country": ("STRING", "NULLABLE"),
        "active_customers": ("INT64", "NULLABLE"),
        "historical_clv_sek": ("FLOAT64", "NULLABLE"),
        "ordering_customers": ("INT64", "NULLABLE"),
        "suppressed_metrics": ("STRING", "REPEATED"),
        "metric_version": ("STRING", "REQUIRED"),
        "exported_at": ("TIMESTAMP", "REQUIRED"),
    }


# -- export: guarded run and load -----------------------------------------------------------


class _Runner:
    def __init__(self, dry: DryRun, rows=None):
        self.dry, self.rows, self.ran = dry, rows or [], []

    def dry_run(self, sql):
        return self.dry

    def run(self, sql, max_bytes):
        self.ran.append(sql)
        return [], [dict(r) for r in self.rows]


def _context():
    ctx = MagicMock()
    ctx.companions = COMPANIONS
    ctx.min_group_size = 10
    ctx.metrics = {
        "active_customers": {"value_type": "count"},
        "historical_clv_sek": {"value_type": "amount"},
        "ordering_customers": {"value_type": "count"},
    }
    return ctx


GOLD = ("ccl-surendrathota-01.ccl_gold.dim_customers",)


def test_export_one_dry_runs_then_runs_the_explained_sql_and_skips_load() -> None:
    runner = _Runner(DryRun(10, "SELECT", GOLD), rows=[{"active_customers": 50}])
    explain = MagicMock(return_value="SELECT 1")
    n = export.export_one(
        SQ, _context(), runner, MagicMock(), "v", "t", explain=explain, do_load=False
    )
    assert n == 1 and runner.ran == ["SELECT 1"]
    explain.assert_called_once_with(["--saved-query", "kpis"], target="dev")


@pytest.mark.parametrize(
    ("sql", "dry"),
    [
        ("SELECT email FROM x", DryRun(10, "SELECT", GOLD)),
        ("SELECT 1 FROM ccl_restricted_pii.customers_pii", DryRun(10, "SELECT", GOLD)),
        (
            "SELECT 1",
            DryRun(10, "SELECT", ("ccl-surendrathota-01.ccl_staging.stg_users",)),
        ),
        ("SELECT 1", DryRun(2_000_000_000, "SELECT", GOLD)),
    ],
)
def test_export_refuses_unsafe_sql_before_running(sql: str, dry: DryRun) -> None:
    runner = _Runner(dry)
    with pytest.raises(Blocked):
        export.export_one(
            SQ, _context(), runner, MagicMock(), "v", "t", explain=lambda *a, **k: sql
        )
    assert runner.ran == []


def test_load_truncates_with_explicit_schema_and_refreshes_expiry() -> None:
    client = MagicMock()
    fields = export.schema(SQ, {m: "count" for m in SQ.metrics})
    export.load(client, SQ, [{"x": 1}], fields, "abc")
    _, kwargs = client.load_table_from_json.call_args
    cfg = kwargs["job_config"]
    assert cfg.write_disposition == "WRITE_TRUNCATE"
    assert [f.name for f in cfg.schema][-3:] == [
        "suppressed_metrics",
        "metric_version",
        "exported_at",
    ]
    table = client.get_table.return_value
    client.update_table.assert_called_once_with(table, ["expires", "description"])
    assert "abc" in table.description


def test_git_version_marks_dirty_trees(tmp_path: Path) -> None:
    import subprocess

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git(
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )
    clean = export.git_version(tmp_path)
    assert len(clean) == 40
    (tmp_path / "f").write_text("a")
    git("add", "f")
    assert export.git_version(tmp_path) == f"{clean}-dirty"


# -- parity: comparison ---------------------------------------------------------------------

GB = ["metric_time__month", "customer__country"]


def _result(metric="active_customers", value_type="count"):
    return parity.Result("kpis", metric, value_type)


def test_parity_matches_values_and_suppression() -> None:
    mcp = [
        {
            "metric_time__month": "2025-01-01T00:00:00+00:00",
            "customer__country": "Spain",
            "active_customers": 400,
        },
        {
            "metric_time__month": "2025-01-01T00:00:00+00:00",
            "customer__country": "Austria",
            "active_customers": SUPPRESSED,
        },
    ]
    mart = [
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "Spain",
            "active_customers": 400,
            "suppressed_metrics": [],
        },
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "Austria",
            "active_customers": None,
            "suppressed_metrics": ["active_customers"],
        },
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "Peru",
            "active_customers": None,
            "suppressed_metrics": [],
        },
    ]
    r = _result()
    parity.compare(r, GB, mcp, mart)
    assert r.ok and r.compared == 2 and r.suppressed == 1


@pytest.mark.parametrize(
    ("value_type", "mcp_value", "mart_value", "ok"),
    [
        ("count", 400, 400, True),
        ("count", 400, 401, False),
        ("amount", 1200.0, 1200.009, True),
        ("amount", 1200.0, 1200.02, False),
        ("ratio", 0.25, 0.25009, True),
        ("ratio", 0.25, 0.2502, False),
    ],
)
def test_parity_tolerances(value_type, mcp_value, mart_value, ok) -> None:
    r = _result("m", value_type)
    parity.compare(
        r,
        GB,
        [
            {
                "metric_time__month": "2025-01-01",
                "customer__country": "X",
                "m": mcp_value,
            }
        ],
        [
            {
                "metric_time__month": "2025-01-01",
                "customer__country": "X",
                "m": mart_value,
                "suppressed_metrics": [],
            }
        ],
    )
    assert r.ok is ok


def test_parity_flags_suppression_on_one_side_and_missing_rows() -> None:
    mcp = [
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "A",
            "active_customers": SUPPRESSED,
        },
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "B",
            "active_customers": 50,
        },
    ]
    mart = [
        {
            "metric_time__month": "2025-01-01",
            "customer__country": "A",
            "active_customers": 8,
            "suppressed_metrics": [],
        },
    ]
    r = _result()
    parity.compare(r, GB, mcp, mart)
    assert len(r.mismatches) == 2
    assert "2025-01-01, A" in r.mismatches[0] and "2025-01-01, B" in r.mismatches[1]


def test_mart_sql_filters_the_window_only_for_time_grouped_queries() -> None:
    timed = {"group_by": GB, "mart": "ccl_certified_metrics.kpis"}
    snap = {"group_by": ["customer__rfm_segment"], "mart": "ccl_certified_metrics.snap"}
    sql = parity.mart_sql(timed, ["active_customers"], "2025-01-01", "2025-06-30")
    assert sql == (
        "SELECT metric_time__month, customer__country, active_customers, suppressed_metrics "
        "FROM `ccl-surendrathota-01.ccl_certified_metrics.kpis` "
        "WHERE metric_time__month BETWEEN DATE '2025-01-01' AND DATE '2025-06-30'"
    )
    assert "WHERE" not in parity.mart_sql(snap, ["at_risk_customers"], "a", "b")


def test_read_mart_only_reads_certified_metrics() -> None:
    runner = _Runner(DryRun(10, "SELECT", GOLD))
    with pytest.raises(Blocked, match="outside"):
        parity.read_mart(runner, "SELECT 1")


def test_report_lists_results_and_mismatches() -> None:
    good, bad, err = _result(), _result("new_customers"), _result("x")
    good.compared = 6
    bad.mismatches = ["2025-01-01, A: MCP 1 vs mart 2"]
    err.error = "RuntimeError: boom"
    text = parity.render(
        [good, bad, err], {"kpis": {"v": "abc", "t": "now", "n": 6}}, "s", "e", "now"
    )
    assert "**Result:** FAIL: 1 of 3" in text
    assert "| `kpis` | `abc` | now | 6 |" in text
    assert "1 mismatches" in text and "RuntimeError: boom" in text
