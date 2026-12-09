#!/usr/bin/env python3
"""PreToolUse hook (Bash): block destructive BigQuery commands.

Blocks any shell command containing `bq rm`, `DROP TABLE` or `DROP SCHEMA`
(case-insensitive, any whitespace; bq global flags between `bq` and `rm` are allowed).
Exit code 2 blocks the tool call and shows stderr to Claude. See docs/claude-setup.md.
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


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # not our input; never block on a parse problem
    command = (payload.get("tool_input") or {}).get("command") or ""

    for pattern, label in BLOCKED:
        if pattern.search(command):
            print(
                f"Blocked by .claude/hooks/block_destructive_bq.py: command contains '{label}'. "
                "CLAUDE.md requires asking the user before any destructive BigQuery command. "
                "Explain what you want to delete and why, and let the user run it themselves.",
                file=sys.stderr,
            )
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
