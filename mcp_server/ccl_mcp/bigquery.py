"""BigQuery as ai-reader: dry run (with referenced tables) and capped execution."""

from __future__ import annotations

import datetime as dt
import decimal
from typing import Any, Protocol

from ccl_mcp import config
from ccl_mcp.guards import DryRun


class Runner(Protocol):
    def dry_run(self, sql: str) -> DryRun: ...

    def run(
        self, sql: str, max_bytes: int
    ) -> tuple[list[str], list[dict[str, Any]]]: ...


def _plain(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    return value


class BigQueryRunner:
    """Impersonates ai-reader from the caller's ADC, like the dbt `ai` target."""

    def __init__(self, client=None) -> None:
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import google.auth
            from google.auth import impersonated_credentials
            from google.cloud import bigquery

            source, _ = google.auth.default()
            creds = impersonated_credentials.Credentials(
                source_credentials=source,
                target_principal=config.AI_READER,
                target_scopes=["https://www.googleapis.com/auth/cloud-platform"],
            )
            self._client = bigquery.Client(
                project=config.PROJECT, credentials=creds, location=config.LOCATION
            )
        return self._client

    def dry_run(self, sql: str) -> DryRun:
        from google.cloud import bigquery

        job = self.client.query(
            sql,
            job_config=bigquery.QueryJobConfig(dry_run=True, use_query_cache=False),
            location=config.LOCATION,
        )
        tables = tuple(
            sorted(
                f"{t.project}.{t.dataset_id}.{t.table_id}"
                for t in job.referenced_tables or []
            )
        )
        return DryRun(
            int(job.total_bytes_processed or 0), str(job.statement_type or ""), tables
        )

    def run(self, sql: str, max_bytes: int) -> tuple[list[str], list[dict[str, Any]]]:
        from google.cloud import bigquery

        job = self.client.query(
            sql,
            job_config=bigquery.QueryJobConfig(maximum_bytes_billed=max_bytes),
            location=config.LOCATION,
        )
        result = job.result()
        columns = [f.name for f in result.schema]
        rows = [{k: _plain(v) for k, v in row.items()} for row in result]
        return columns, rows
