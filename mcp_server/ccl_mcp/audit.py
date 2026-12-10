"""Append-only audit log: one JSON line per tool call (logs/audit.jsonl).

Fields match mcp_server/audit_schema.json, which `make audit-upload` uses to load the log
into ccl_audit.ai_queries. Result values are never logged, only counts.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

from ccl_mcp import config

FIELDS = (
    "ts",
    "call_id",
    "tool",
    "arguments",
    "status",
    "blocked_reason",
    "source",
    "generated_sql",
    "bytes_processed",
    "rows_returned",
    "suppressed",
    "duration_ms",
)


class AuditLog:
    def __init__(self, path: Path = config.AUDIT_LOG) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def write(self, **record: Any) -> dict[str, Any]:
        unknown = set(record) - set(FIELDS)
        if unknown:
            raise ValueError(f"unknown audit fields: {sorted(unknown)}")
        line = {name: record.get(name) for name in FIELDS}
        line["ts"] = line["ts"] or dt.datetime.now(dt.UTC).isoformat(
            timespec="milliseconds"
        )
        text = json.dumps(line, default=str, ensure_ascii=False, sort_keys=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(text + "\n")
        return line
