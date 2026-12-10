from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from ccl_mcp.audit import AuditLog
from ccl_mcp.context import Context
from ccl_mcp.guards import DryRun
from ccl_mcp.server import Service

ROOT = Path(__file__).resolve().parents[2]
MF_SQL = (
    "SELECT customer__country, active_customers FROM "
    "`ccl-surendrathota-01`.`ccl_gold`.`dim_customers`"
)


class FakeRunner:
    """Stands in for BigQuery: records SQL, returns canned dry runs and rows."""

    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        dry: DryRun | None = None,
    ) -> None:
        self.rows = rows or []
        self.dry = dry or DryRun(
            1_000, "SELECT", ("ccl-surendrathota-01.ccl_gold.dim_customers",)
        )
        self.dry_runs: list[str] = []
        self.runs: list[str] = []

    def dry_run(self, sql: str) -> DryRun:
        self.dry_runs.append(sql)
        return self.dry

    def run(self, sql: str, max_bytes: int):
        self.runs.append(sql)
        rows = [dict(r) for r in self.rows]
        columns = list(rows[0]) if rows else []
        return columns, rows


class FakeExplain:
    def __init__(self, sql: str = MF_SQL) -> None:
        self.sql = sql
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> str:
        self.calls.append(list(args))
        return self.sql


@pytest.fixture(scope="session")
def context() -> Context:
    return Context.load(ROOT / "context" / "context.json")


@pytest.fixture
def audit_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


@pytest.fixture
def make_service(context: Context, audit_path: Path):
    def make(rows=None, dry=None, mf_sql: str = MF_SQL):
        runner, explain = FakeRunner(rows, dry), FakeExplain(mf_sql)
        service = Service(context, runner, explain, AuditLog(audit_path))
        return service, runner, explain

    return make


def read_audit(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]
