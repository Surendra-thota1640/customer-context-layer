"""Tests for .claude/hooks/block_destructive_bq.py."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "block_destructive_bq",
    Path(__file__).parents[2] / ".claude" / "hooks" / "block_destructive_bq.py",
)
hook = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hook)


@pytest.mark.parametrize(
    "command",
    [
        "bq rm -f ccl_silver.x",
        "bq --project_id=ccl-surendrathota-01 rm -r -f ccl_gold",
        "bq query 'DROP TABLE ccl_gold.x'",
        "echo 'drop  schema ccl_gold' | bq query",
        "bq query --use_legacy_sql=false 'select email from ccl_restricted_pii.customers'",
        "bq show ccl-surendrathota-01:ccl_restricted_pii",
        "bq ls ccl_restricted_pii",
        "dbt show --inline 'select * from ccl_restricted_pii.customers'",
        "mf query --metrics x --where \"{{ Dimension('ccl_restricted_pii') }}\"",
        "bq query --use_legacy_sql=false 'INSERT INTO ccl_gold.x VALUES (1)'",
        "bq query --use_legacy_sql=false 'update ccl_gold.x set a = 1 where true'",
        "bq query 'DELETE FROM ccl_silver.x WHERE true'",
        "bq query 'MERGE ccl_gold.x t USING s ON false WHEN NOT MATCHED THEN INSERT ROW'",
        "bq query 'TRUNCATE TABLE ccl_gold.x'",
        "bq query 'CREATE TABLE ccl_gold.y AS SELECT 1'",
        "bq query 'ALTER TABLE ccl_gold.x ADD COLUMN b INT64'",
    ],
)
def test_blocks(command: str) -> None:
    assert hook.violation(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "bq query --dry_run --use_legacy_sql=false 'select count(*) from ccl_gold.x'",
        "bq ls ccl_gold",
        "uv run python scripts/dry_run.py q.sql",
        "cd dbt && uv run dbt build",
        "git commit -m 'update readme; document ccl_restricted_pii rule'",
        "grep -rn ccl_restricted_pii CLAUDE.md",
    ],
)
def test_allows(command: str) -> None:
    assert hook.violation(command) is None


def test_main_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({"tool_input": {"command": "bq rm x"}}))
    )
    assert hook.main() == 2
    assert "Blocked" in capsys.readouterr().err

    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({"tool_input": {"command": "ls"}}))
    )
    assert hook.main() == 0

    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert hook.main() == 0
