"""Tests for scripts/build_context.py and scripts/check_verified_queries.py."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

HERE = Path(__file__).parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bc = _load("build_context")
cvq = _load("check_verified_queries")


# -- fixtures -------------------------------------------------------------------------------


def _manifest() -> dict:
    col = lambda pii, dtype="string", desc="": {  # noqa: E731
        "data_type": dtype,
        "description": desc,
        "config": {"meta": {"pii": pii}},
    }
    return {
        "metadata": {"generated_at": "2026-01-01T00:00:00Z", "invocation_id": "x"},
        "nodes": {
            "model.customer_context.dim_customers": {
                "resource_type": "model",
                "name": "dim_customers",
                "fqn": ["customer_context", "gold", "dim_customers"],
                "description": "One row per customer.",
                "config": {"contract": {"enforced": True}},
                "raw_code": "select {{ hash_pii('user_id') }}",
                "compiled_code": "select to_hex(sha256(concat('" + "a" * 64 + "', x)))",
                "columns": {
                    "customer_key": col("indirect"),
                    "country": col("none"),
                    "gender": col("indirect"),
                },
            },
            "model.customer_context.customers_pii": {
                "resource_type": "model",
                "name": "customers_pii",
                "fqn": ["customer_context", "restricted_pii", "customers_pii"],
                "columns": {"email": col("direct")},
            },
            "model.customer_context.stg_users": {
                "resource_type": "model",
                "name": "stg_users",
                "fqn": ["customer_context", "staging", "stg_users"],
                "columns": {},
            },
        },
    }


def _metric(name: str, measure: str, certified: bool = True, synonyms=()) -> dict:
    return {
        "name": name,
        "label": name.replace("_", " ").title(),
        "type": "simple",
        "description": "Caveats: none.",
        "type_params": {"measure": {"name": measure}},
        "config": {
            "meta": {
                "certified": certified,
                "value_type": "count",
                "owner": "growth",
                "steward": "analytics-engineering",
                "synonyms": list(synonyms),
            }
        },
    }


def _semantic_manifest() -> dict:
    return {
        "semantic_models": [
            {
                "name": "customers",
                "primary_entity": None,
                "node_relation": {
                    "alias": "dim_customers",
                    "schema_name": "ccl_gold",
                    "database": "proj",
                },
                "entities": [
                    {"name": "customer", "type": "primary", "expr": "customer_key"}
                ],
                "measures": [{"name": "customer_count"}, {"name": "reach_count"}],
                "dimensions": [
                    {"name": "country", "type": "categorical", "type_params": None},
                    {"name": "gender", "type": "categorical", "type_params": None},
                    {
                        "name": "signup_date",
                        "type": "time",
                        "type_params": {"time_granularity": "day"},
                    },
                ],
            }
        ],
        "metrics": [
            _metric("customers", "customer_count", synonyms=["clients"]),
            _metric("reachable", "reach_count"),
            {
                "name": "share",
                "label": "Share",
                "type": "ratio",
                "description": "Caveats: ratio.",
                "type_params": {
                    "numerator": {
                        "name": "reachable",
                        "alias": "num",
                        "filter": {
                            "where_filters": [
                                {
                                    "where_sql_template": "{{ Dimension('customer__country') }} = 'X'\n"
                                }
                            ]
                        },
                    },
                    "denominator": {"name": "customers", "filter": None},
                },
                "config": {
                    "meta": {"certified": False, "value_type": "ratio", "synonyms": []}
                },
            },
        ],
    }


def _glossary() -> dict:
    return {
        "version": 1,
        "terms": [
            {
                "term": "customers",
                "definition": "All customers.",
                "synonyms": ["shoppers"],
                "maps_to": {"kind": "metric", "metric": "customers"},
            },
            {
                "term": "audience",
                "definition": "Opted in.",
                "maps_to": {"kind": "metric", "metric": "reachable"},
            },
            {
                "term": "United Kingdom",
                "definition": "UK.",
                "synonyms": ["UK"],
                "maps_to": {
                    "kind": "dimension_value",
                    "dimension": "customer__country",
                    "value": "United Kingdom",
                },
            },
            {
                "term": "profit",
                "definition": "Not available.",
                "maps_to": {
                    "kind": "not_a_metric",
                    "reason": "No costs.",
                    "alternative": {"metric": "customers", "note": "Not profit."},
                },
            },
        ],
    }


def _queries() -> dict:
    return {
        "version": 1,
        "queries": [
            {
                "id": "customers-by-month",
                "question": "How many customers by signup month?",
                "metrics": ["customers"],
                "group_by": ["customer__signup_date__month"],
                "order_by": ["-customers"],
            },
            {
                "id": "uk-reach",
                "question": "How many UK customers can we email?",
                "metrics": ["reachable"],
                "where": ["{{ Dimension('customer__country') }} = 'United Kingdom'"],
                "start_time": "2025-01-01",
            },
        ],
    }


def _policies() -> dict:
    return {
        "version": 1,
        "min_group_size": {
            "threshold": 10,
            "companion_counts": {"customers": "customers", "reachable": "reachable"},
        },
        "consent": {"metric": "reachable", "dimension": "customer__country"},
    }


def _build(**overrides):
    docs = {
        "manifest": _manifest(),
        "semantic_manifest": _semantic_manifest(),
        "glossary_doc": _glossary(),
        "queries_doc": _queries(),
        "policies_doc": _policies(),
    }
    docs.update(overrides)
    return bc.build(**docs)


# -- extraction -----------------------------------------------------------------------------


def test_valid_inputs_build_without_problems() -> None:
    context, problems = _build()
    assert problems == []
    assert [m["name"] for m in context["models"]] == ["dim_customers"]


def test_only_allow_listed_fields_are_copied() -> None:
    text = bc.render(_build()[0])
    for leaked in ("raw_code", "compiled_code", "hash_pii", "ccl_gold", "generated_at"):
        assert leaked not in text
    assert "a" * 64 not in text
    assert "customers_pii" not in text and "stg_users" not in text


def test_dimensions_are_entity_qualified_with_column_pii() -> None:
    dims = {d["name"]: d for d in _build()[0]["dimensions"]}
    assert set(dims) == {
        "customer__country",
        "customer__gender",
        "customer__signup_date",
    }
    assert dims["customer__gender"]["pii"] == "indirect"
    assert dims["customer__signup_date"]["time_granularity"] == "day"


def test_metrics_carry_governance_meta_and_ratio_inputs() -> None:
    metrics = {m["name"]: m for m in _build()[0]["metrics"]}
    assert metrics["customers"]["certified"] is True
    assert metrics["customers"]["semantic_model"] == "customers"
    assert metrics["share"]["numerator"] == {
        "metric": "reachable",
        "alias": "num",
        "filters": ["{{ Dimension('customer__country') }} = 'X'"],
    }


def test_mf_command_is_quoted_for_the_shell() -> None:
    q = _queries()["queries"][1]
    assert bc.mf_command(q) == (
        "mf query --metrics reachable --where "
        "'{{ Dimension('\"'\"'customer__country'\"'\"') }} = '\"'\"'United Kingdom'\"'\"'' "
        "--start-time 2025-01-01"
    )
    assert bc.mf_args(_queries()["queries"][0]) == [
        "--metrics",
        "customers",
        "--group-by",
        "customer__signup_date__month",
        "--order",
        "-customers",
    ]


def test_term_index_resolves_synonyms_and_values() -> None:
    index = _build()[0]["term_index"]
    assert index["uk"] == "dimension_value:customer__country=United Kingdom"
    assert index["clients"] == "metric:customers"
    assert index["shoppers"] == "metric:customers"
    assert index["profit"] == "not_a_metric:profit"


def test_output_is_deterministic_regardless_of_input_order() -> None:
    sm = _semantic_manifest()
    sm["metrics"].reverse()
    g = _glossary()
    g["terms"].reverse()
    assert bc.render(_build()[0]) == bc.render(
        _build(semantic_manifest=sm, glossary_doc=g)[0]
    )


# -- validation -----------------------------------------------------------------------------


def _problems(**overrides) -> list[str]:
    return _build(**overrides)[1]


def test_certified_metric_without_glossary_entry_fails() -> None:
    g = _glossary()
    g["terms"] = [t for t in g["terms"] if t["term"] != "audience"]
    assert any("reachable: no glossary entry" in p for p in _problems(glossary_doc=g))


def test_certified_metric_without_verified_query_fails() -> None:
    q = _queries()
    q["queries"] = q["queries"][:1]
    assert any("reachable: no verified query" in p for p in _problems(queries_doc=q))


def test_uncertified_metric_needs_neither() -> None:
    assert not any("share" in p for p in _problems())


def test_synonym_pointing_at_two_targets_fails() -> None:
    g = _glossary()
    g["terms"][1]["synonyms"] = ["Clients"]  # already a synonym of metric customers
    assert any(
        "'Clients' maps to metric:customers" in p for p in _problems(glossary_doc=g)
    )


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda g: g["terms"][0]["maps_to"].update(metric="nope"),
            "unknown metric 'nope'",
        ),
        (
            lambda g: g["terms"][2]["maps_to"].update(dimension="customer__planet"),
            "unknown dimension",
        ),
        (lambda g: g["terms"][2]["maps_to"].pop("value"), "needs a value"),
        (lambda g: g["terms"][3]["maps_to"].pop("alternative"), "alternative"),
        (lambda g: g["terms"][0]["maps_to"].update(kind="vibe"), "maps_to.kind"),
        (lambda g: g["terms"].append(copy.deepcopy(g["terms"][0])), "duplicate term"),
    ],
)
def test_glossary_errors(mutate, expected: str) -> None:
    g = _glossary()
    mutate(g)
    assert any(expected in p for p in _problems(glossary_doc=g))


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda q: q["queries"][0].update(metrics=["nope"]), "unknown metric"),
        (
            lambda q: q["queries"][0].update(group_by=["customer__x"]),
            "unknown dimension",
        ),
        (lambda q: q["queries"][0].update(order_by=["country"]), "order_by"),
        (
            lambda q: q["queries"][1].update(
                where=["{{ Dimension('customer__x') }} = 1"]
            ),
            "unknown dimension",
        ),
        (lambda q: q["queries"][1].update(start_time="Jan 2025"), "YYYY-MM-DD"),
        (lambda q: q["queries"][1].update(id="customers-by-month"), "duplicate id"),
    ],
)
def test_verified_query_errors(mutate, expected: str) -> None:
    q = _queries()
    mutate(q)
    assert any(expected in p for p in _problems(queries_doc=q))


@pytest.mark.parametrize(
    "group_by", ["metric_time", "metric_time__quarter", "customer__signup_date__year"]
)
def test_time_dimensions_accept_grains(group_by: str) -> None:
    q = _queries()
    q["queries"][0].update(group_by=[group_by], order_by=[])
    assert _problems(queries_doc=q) == []


def test_policies_need_companion_counts_and_known_consent_metric() -> None:
    p = _policies()
    p["min_group_size"]["companion_counts"].pop("reachable")
    p["consent"]["metric"] = "nope"
    problems = _problems(policies_doc=p)
    assert any("reachable has no companion_counts" in x for x in problems)
    assert any("policies consent: unknown metric 'nope'" in x for x in problems)


# -- secrets and CLI ------------------------------------------------------------------------


def test_secret_problems_detects_salt_and_hex64() -> None:
    salt = "s3cr3t-salt-value-for-tests"
    assert bc.secret_problems(f'{{"x": "{salt}"}}', {"PII_SALT": salt})
    assert bc.secret_problems("f" * 64, {})
    assert bc.secret_problems('{"x": "fine"}', {"PII_SALT": salt}) == []


def _write_inputs(tmp_path: Path) -> list[str]:
    (tmp_path / "manifest.json").write_text(json.dumps(_manifest()))
    (tmp_path / "semantic_manifest.json").write_text(json.dumps(_semantic_manifest()))
    ctx = tmp_path / "context"
    ctx.mkdir()
    (ctx / "glossary.yml").write_text(yaml.safe_dump(_glossary()))
    (ctx / "verified_queries.yml").write_text(yaml.safe_dump(_queries()))
    (ctx / "policies.yml").write_text(yaml.safe_dump(_policies()))
    return [
        "--manifest",
        str(tmp_path / "manifest.json"),
        "--semantic-manifest",
        str(tmp_path / "semantic_manifest.json"),
        "--context-dir",
        str(ctx),
        "--output",
        str(ctx / "context.json"),
    ]


def test_cli_writes_then_check_passes_then_detects_staleness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PII_SALT", raising=False)
    args = _write_inputs(tmp_path)
    out = tmp_path / "context" / "context.json"
    assert bc.main([*args, "--check"]) == 1  # missing file is stale
    assert bc.main(args) == 0
    assert bc.main([*args, "--check"]) == 0
    out.write_text(out.read_text().replace("One row per customer.", "edited"))
    assert bc.main([*args, "--check"]) == 1


def test_cli_does_not_write_when_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PII_SALT", raising=False)
    args = _write_inputs(tmp_path)
    q = _queries()
    q["queries"][0]["metrics"] = ["nope"]
    (tmp_path / "context" / "verified_queries.yml").write_text(yaml.safe_dump(q))
    assert bc.main(args) == 1
    assert not (tmp_path / "context" / "context.json").exists()


def test_cli_reports_unreadable_input(tmp_path: Path) -> None:
    assert bc.main(["--manifest", str(tmp_path / "missing.json")]) == 2


# -- check_verified_queries ------------------------------------------------------------------


def test_check_all_dry_runs_each_query_and_reports_failures() -> None:
    client = MagicMock()
    client.query.return_value = MagicMock(
        total_bytes_processed=100, statement_type="SELECT"
    )
    seen = []

    def explain(args):
        seen.append(args)
        return (
            "select * from ci_pr_1_restricted_pii.x"
            if "reachable" in args
            else "select 1"
        )

    results = cvq.check_all(_queries()["queries"], client, 10_000, explain)
    assert [qid for qid, err in results if err] == ["uk-reach"]
    assert seen[0] == bc.mf_args(_queries()["queries"][0])
    assert all(c.kwargs["job_config"].dry_run for c in client.query.call_args_list)


def test_metric_without_value_type_fails() -> None:
    sm = _semantic_manifest()
    del sm["metrics"][0]["config"]["meta"]["value_type"]
    assert any("value_type" in p for p in _problems(semantic_manifest=sm))


def _with_saved_query(metrics: list[str]) -> dict:
    sm = _semantic_manifest()
    sm["saved_queries"] = [
        {
            "name": "kpis",
            "label": "KPIs",
            "description": "d",
            "query_params": {
                "metrics": metrics,
                "group_by": [
                    "TimeDimension('metric_time', 'month')",
                    "Dimension('customer__country')",
                ],
            },
        }
    ]
    return sm


def test_saved_queries_are_listed_with_mart_and_mf_group_by_names() -> None:
    context, problems = _build(semantic_manifest=_with_saved_query(["customers"]))
    assert problems == []
    assert context["saved_queries"] == [
        {
            "name": "kpis",
            "label": "KPIs",
            "description": "d",
            "metrics": ["customers"],
            "group_by": ["metric_time__month", "customer__country"],
            "mart": "ccl_certified_metrics.kpis",
        }
    ]


def test_saved_query_missing_a_companion_fails() -> None:
    p = _policies()
    p["min_group_size"]["companion_counts"]["customers"] = "reachable"
    problems = _problems(
        semantic_manifest=_with_saved_query(["customers"]), policies_doc=p
    )
    assert any("needs its companion reachable" in x for x in problems)
