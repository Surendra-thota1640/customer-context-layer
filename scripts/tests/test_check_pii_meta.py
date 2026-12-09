"""Tests for scripts/check_pii_meta.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "check_pii_meta", Path(__file__).parents[1] / "check_pii_meta.py"
)
check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check)


def _model(
    layer: str, name: str, columns: dict, resource_type: str = "model"
) -> tuple[str, dict]:
    return (
        f"model.customer_context.{name}",
        {
            "resource_type": resource_type,
            "name": name,
            "fqn": ["customer_context", layer, name],
            "columns": columns,
        },
    )


def _col(pii=None, where: str = "config") -> dict:
    if pii is None:
        return {"meta": {}, "config": {"meta": {}}}
    return (
        {"config": {"meta": {"pii": pii}}}
        if where == "config"
        else {"meta": {"pii": pii}}
    )


def _manifest(*models) -> dict:
    return {"nodes": dict(models)}


def test_clean_manifest_passes() -> None:
    m = _manifest(
        _model(
            "gold",
            "dim_customers",
            {"customer_key": _col("indirect"), "country": _col("none", where="meta")},
        ),
        _model("staging", "stg_users", {"user_id": _col("indirect")}),
        _model("restricted_pii", "customers_pii", {"email": _col("direct")}),
    )
    assert check.violations(m) == []


def test_direct_in_gold_fails() -> None:
    m = _manifest(_model("gold", "dim_customers", {"email": _col("direct")}))
    assert check.violations(m) == [
        "gold.dim_customers.email: meta.pii is 'direct'; direct identifiers belong in restricted_pii"
    ]


@pytest.mark.parametrize("layer", ["staging", "silver", "gold"])
def test_missing_meta_fails(layer: str) -> None:
    m = _manifest(_model(layer, "m", {"a": _col(None)}))
    assert check.violations(m) == [f"{layer}.m.a: missing meta.pii"]


def test_invalid_value_fails() -> None:
    m = _manifest(_model("staging", "m", {"a": _col("secret")}))
    assert "expected one of" in check.violations(m)[0]


def test_direct_allowed_outside_gold() -> None:
    m = _manifest(
        _model("staging", "m", {"a": _col("direct")}),
        _model("restricted_pii", "r", {"b": _col(None)}),
    )
    assert check.violations(m) == []


def test_gold_without_columns_fails() -> None:
    assert check.violations(_manifest(_model("gold", "g", {}))) == [
        "gold.g: no columns declared"
    ]


def test_tests_and_seeds_ignored() -> None:
    m = _manifest(_model("gold", "t", {"a": _col(None)}, resource_type="test"))
    assert check.violations(m) == []


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_manifest(_model("gold", "g", {"a": _col("none")}))))
    assert check.main([str(good)]) == 0
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(_manifest(_model("gold", "g", {"a": _col("direct")}))))
    assert check.main([str(bad)]) == 1
    assert "FAIL gold.g.a" in capsys.readouterr().err
    assert check.main([str(tmp_path / "missing.json")]) == 2
