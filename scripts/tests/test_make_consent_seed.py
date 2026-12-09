"""Tests for scripts/make_consent_seed.py: deterministic, one row per id, no BigQuery needed."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "make_consent_seed", Path(__file__).parents[1] / "make_consent_seed.py"
)
seed = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed)


def _write(tmp_path: Path, ids: list[int], name: str) -> Path:
    ids_file = tmp_path / f"{name}.txt"
    ids_file.write_text("\n".join(str(i) for i in ids))
    out = tmp_path / f"{name}.csv"
    assert seed.main(["--ids-file", str(ids_file), "--out", str(out)]) == 0
    return out


def test_same_ids_give_identical_files(tmp_path: Path) -> None:
    a = _write(tmp_path, [3, 1, 2, 2], "a")
    b = _write(tmp_path, [1, 2, 3], "b")
    assert a.read_bytes() == b.read_bytes()


def test_columns_and_values(tmp_path: Path) -> None:
    out = _write(tmp_path, list(range(1, 501)), "c")
    rows = list(csv.DictReader(out.open()))
    assert list(rows[0].keys()) == [
        "user_id",
        "email_opt_in",
        "sms_opt_in",
        "consent_updated_at",
    ]
    assert [int(r["user_id"]) for r in rows] == list(range(1, 501))
    assert {r["email_opt_in"] for r in rows} == {"true", "false"}
    assert {r["sms_opt_in"] for r in rows} == {"true", "false"}
    for r in rows:
        ts = r["consent_updated_at"]
        assert "2023-01-01 00:00:00" <= ts <= "2025-12-31 23:59:59"


def test_no_ids_fails(tmp_path: Path) -> None:
    ids_file = tmp_path / "empty.txt"
    ids_file.write_text("")
    assert (
        seed.main(["--ids-file", str(ids_file), "--out", str(tmp_path / "x.csv")]) == 1
    )


def test_fetch_refuses_over_budget() -> None:
    client = MagicMock()
    client.query.return_value = SimpleNamespace(
        statement_type="SELECT", total_bytes_processed=2_000_000_000
    )
    with pytest.raises(SystemExit):
        seed.fetch_user_ids(client)
    assert client.query.call_count == 1  # only the dry run


def test_fetch_runs_after_dry_run() -> None:
    client = MagicMock()
    dry = SimpleNamespace(statement_type="SELECT", total_bytes_processed=800_000)
    real = MagicMock()
    real.result.return_value = [SimpleNamespace(id=2), SimpleNamespace(id=1)]
    client.query.side_effect = [dry, real]
    assert seed.fetch_user_ids(client) == [2, 1]
    assert client.query.call_args_list[0].kwargs["job_config"].dry_run is True
