"""Tests for scripts/dry_run.py: byte budget, ccl_restricted_pii guard, SELECT-only guard."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import BadRequest

_SPEC = importlib.util.spec_from_file_location(
    "dry_run", Path(__file__).parents[1] / "dry_run.py"
)
dry_run = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(dry_run)

GB = 1_000_000_000


def _client(
    total_bytes: int | None = 0,
    statement_type: str = "SELECT",
    error: Exception | None = None,
) -> MagicMock:
    client = MagicMock()
    if error is not None:
        client.query.side_effect = error
    else:
        client.query.return_value.total_bytes_processed = total_bytes
        client.query.return_value.statement_type = statement_type
    return client


def _file(tmp_path: Path, sql: str) -> str:
    f = tmp_path / "q.sql"
    f.write_text(sql)
    return str(f)


@pytest.fixture
def sql_file(tmp_path: Path) -> str:
    return _file(tmp_path, "select 1\n")


def test_within_budget_prints_bytes_and_passes(
    sql_file: str, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _client(total_bytes=123_456_789)

    assert dry_run.main([sql_file], client=client) == 0

    out = capsys.readouterr().out
    assert "Bytes processed: 123,456,789 (123.46 MB)" in out
    cfg = client.query.call_args.kwargs["job_config"]
    assert cfg.dry_run is True
    assert cfg.use_query_cache is False
    assert client.query.call_args.args[0] == "select 1"
    assert client.query.call_args.kwargs["location"] == "US"


def test_exactly_one_gb_passes(sql_file: str) -> None:
    assert dry_run.main([sql_file], client=_client(total_bytes=GB)) == 0


def test_over_one_gb_fails(sql_file: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert dry_run.main([sql_file], client=_client(total_bytes=GB + 1)) == 1
    captured = capsys.readouterr()
    assert "Bytes processed: 1,000,000,001" in captured.out
    assert "FAIL" in captured.err


def test_custom_budget(sql_file: str) -> None:
    assert (
        dry_run.main([sql_file, "--max-bytes", "100"], client=_client(total_bytes=101))
        == 1
    )


def test_invalid_query_exits_2(
    sql_file: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        dry_run.main([sql_file], client=_client(error=BadRequest("Syntax error"))) == 2
    )
    assert "query is invalid" in capsys.readouterr().err


@pytest.mark.parametrize(
    "sql",
    [
        "select * from ccl_restricted_pii.customers",
        "select * from `ccl-surendrathota-01.ccl_restricted_pii.customers`",
        "SELECT email FROM CCL_RESTRICTED_PII.customers",
    ],
)
def test_restricted_pii_is_refused_before_bigquery(
    tmp_path: Path, sql: str, capsys
) -> None:
    client = _client()
    assert dry_run.main([_file(tmp_path, sql)], client=client) == 2
    client.query.assert_not_called()
    assert "ccl_restricted_pii" in capsys.readouterr().err


@pytest.mark.parametrize(
    "statement_type",
    ["INSERT", "UPDATE", "DELETE", "MERGE", "CREATE_TABLE", "SCRIPT", ""],
)
def test_non_select_is_refused(sql_file: str, statement_type: str, capsys) -> None:
    assert dry_run.main([sql_file], client=_client(statement_type=statement_type)) == 2
    assert "not SELECT" in capsys.readouterr().err


def test_jinja_is_refused(tmp_path: Path) -> None:
    client = _client()
    assert (
        dry_run.main([_file(tmp_path, "select * from {{ ref('x') }}")], client=client)
        == 2
    )
    client.query.assert_not_called()


def test_empty_sql_is_refused(tmp_path: Path) -> None:
    assert dry_run.main([_file(tmp_path, "  \n")], client=_client()) == 2


def test_reads_mf_explain_output_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    explain = (
        "✔ Success 🦄 - query completed after 0.1 seconds\n"
        "🔎 SQL (remove --explain to see data or add --show-dataflow-plan to see the generated dataflow plan):\n"
        "SELECT 1 AS x\n"
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(explain))
    client = _client()
    assert dry_run.main(["-"], client=client) == 0
    assert client.query.call_args.args[0] == "SELECT 1 AS x"


def test_human_bytes() -> None:
    assert dry_run.human_bytes(999) == "999 B"
    assert dry_run.human_bytes(1_500_000) == "1.50 MB"
    assert dry_run.human_bytes(GB) == "1.00 GB"
