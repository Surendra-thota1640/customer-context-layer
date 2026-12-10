#!/usr/bin/env python3
"""PostToolUse hook (customer-context-layer MCP tools): tell Claude how to use the result.

After each call to the ccl MCP server, adds a short instruction based on the response:
  - blocked or error: don't work around it; say what was refused and offer a governed
    alternative;
  - search_context resolving to a term that is not a metric: say "<term> is not a governed
    metric", give the reason and offer the glossary's alternative;
  - query_metric: answer from these rows only, name the source (certified or not), and say
    how many cells were suppressed for groups under 10 customers;
  - lookup_rows: label the answer as an ungoverned gold lookup, not a certified metric.
The MCP server already writes every call to the audit log, so this hook logs nothing.
Standard library only. Registered in .claude/settings.json.
"""

from __future__ import annotations

import json
import sys
from typing import Any


def find_response(value: Any) -> dict | None:
    """The tool's JSON response (a dict with "status") inside whatever shape the hook gets."""
    if isinstance(value, dict):
        if "status" in value:
            return value
        for key in (
            "structuredContent",
            "structured_content",
            "result",
            "content",
            "text",
        ):
            if key in value:
                found = find_response(value[key])
                if found:
                    return found
        return None
    if isinstance(value, list):
        for item in value:
            found = find_response(item)
            if found:
                return found
        return None
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            return find_response(json.loads(value))
        except json.JSONDecodeError:
            return None
    return None


def advice(tool: str, response: dict) -> str | None:
    status = response.get("status")
    if status in ("blocked", "error"):
        return (
            f"The MCP server refused this {tool} call ({status}: {response.get('reason')}). "
            "Don't work around it with another tool, query or calculation. Tell the user what "
            "couldn't be answered and why, and offer a governed alternative."
        )
    if tool == "search_context":
        resolved = response.get("resolves_to") or ""
        if resolved.startswith("not_a_metric:"):
            term = resolved.split(":", 1)[1]
            return (
                f'"{term}" is not a governed metric. Say exactly that ("{term} is not a '
                'governed metric"), give the glossary reason in one sentence, and offer the '
                "glossary's alternative by name. Don't compute it another way."
            )
        return None
    if tool == "query_metric":
        parts = [
            f"Answer only from these rows. Source: {response.get('source')}. "
            f"{response.get('provenance') or ''}".strip()
        ]
        if response.get("source") != "certified_metric":
            parts.append("Say that not every metric here is certified.")
        if response.get("suppressed_cells"):
            parts.append(
                f"{response['suppressed_cells']} cells are suppressed (fewer than "
                f"{response.get('min_group_size', 10)} customers): say so and never infer them."
            )
        if response.get("truncated"):
            parts.append(
                "The result was cut at 100 rows: say so or narrow the question."
            )
        return " ".join(parts)
    if tool == "lookup_rows":
        return (
            "This is an ungoverned gold lookup, not a certified metric: label it that way and "
            "prefer query_metric for any metric question."
        )
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    tool = (payload.get("tool_name") or "").rsplit("__", 1)[-1]
    response = find_response(payload.get("tool_response"))
    text = advice(tool, response) if response else None
    if text:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": text,
                    }
                }
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
