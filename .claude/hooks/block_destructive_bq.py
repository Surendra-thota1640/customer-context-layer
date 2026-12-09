#!/usr/bin/env python3
"""PreToolUse hook (Bash): block destructive or forbidden BigQuery commands (CLAUDE.md).

Blocks a shell command that:
- contains `bq rm`, `DROP TABLE` or `DROP SCHEMA` (case-insensitive, any whitespace; bq
  global flags between `bq` and `rm` are allowed);
- runs `bq`, `dbt show` or `mf query` and mentions ccl_restricted_pii;
- runs `bq query` with DML or DDL (INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER).

This is defense in depth: IAM is the real control
(docs/adr/0001-pii-protected-by-permissions-not-prompts.md). Exit code 2 blocks the tool
call and shows stderr to Claude.
"""

from __future__ import annotations

import json
import re
import sys

BLOCKED = [
    (re.compile(r"\bbq\b(?:\s+--?[\w-]+(?:=\S+)?)*\s+rm\b", re.IGNORECASE), "bq rm"),
    (re.compile(r"\bdrop\s+table\b", re.IGNORECASE), "DROP TABLE"),
    (re.compile(r"\bdrop\s+schema\b", re.IGNORECASE), "DROP SCHEMA"),
]

_RUNS_QUERY_TOOL = re.compile(r"\bbq\b|\bdbt\s+show\b|\bmf\s+query\b", re.IGNORECASE)
_RESTRICTED = re.compile(r"ccl_restricted_pii", re.IGNORECASE)
_BQ_QUERY = re.compile(r"\bbq\b(?:\s+--?[\w-]+(?:=\S+)?)*\s+query\b", re.IGNORECASE)
_DML_DDL = re.compile(
    r"\b(insert|update|delete|merge|truncate|create|alter)\b", re.IGNORECASE
)


def violation(command: str) -> str | None:
    """The rule a command breaks, or None."""
    for pattern, label in BLOCKED:
        if pattern.search(command):
            return f"command contains '{label}'. Destructive BigQuery commands are for the user to run"
    if _RUNS_QUERY_TOOL.search(command) and _RESTRICTED.search(command):
        return "command touches ccl_restricted_pii, which CLAUDE.md forbids querying"
    if _BQ_QUERY.search(command):
        match = _DML_DDL.search(command)
        if match:
            return f"bq query contains '{match.group(1).upper()}'. CLAUDE.md forbids DML and DDL outside dbt models"
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # not our input; never block on a parse problem
    command = (payload.get("tool_input") or {}).get("command") or ""

    reason = violation(command)
    if reason:
        print(
            f"Blocked by .claude/hooks/block_destructive_bq.py: {reason}. "
            "Explain what you want to do and why, and let the user decide.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
