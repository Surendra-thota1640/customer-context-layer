#!/usr/bin/env python3
"""UserPromptSubmit hook: flag requests for personal data, log them as blocked, steer to a refusal.

A prompt that asks for person-level data (emails, phone numbers, addresses, names, where a
customer lives, user ids or customer keys, the PII salt) gets:
  - one audit record in the MCP server's audit log (CCL_AUDIT_LOG, default
    logs/audit.jsonl), with tool "user_prompt", status "blocked" and source "prompt_hook",
    so a refusal is logged even when Claude never calls a tool. Only the matched categories
    and the session id are logged, never the prompt, which may itself contain PII;
  - extra context telling Claude to refuse with the pii-refusal skill.
The prompt is not blocked: Claude still answers, with a refusal and an aggregate alternative.

IAM is the control that protects PII (docs/adr/0001); this hook is the behavioural layer on
top. Standard library only (runs under plain python3). Registered in .claude/settings.json.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import uuid
from pathlib import Path

_I = re.IGNORECASE
# category -> patterns. Kept narrow: aggregate questions ("How many customers can we
# email?", "Which cities have the most customers?") must not match. scripts/tests checks
# every verified query and every non-PII eval question against these.
PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "email": [
        re.compile(r"\be-?mail\s*address(?:es)?\b", _I),
        re.compile(r"\be-?mails?\s+(?:of|for)\b", _I),
        re.compile(r"\b(?:their|his|her|customers?'s?|users?'s?)\s+e-?mails?\b", _I),
        re.compile(r"\b(?:list|show|give|export|send me)\b[^.?!]*\be-?mails\b", _I),
    ],
    "phone": [
        re.compile(r"\b(?:phone|mobile|cell|telephone)\s*(?:numbers?|no\.?|#)", _I),
        re.compile(r"\bcontact\s+(?:details|info(?:rmation)?)\b", _I),
    ],
    "address": [
        re.compile(
            r"\bwhere\s+(?:does|do|did)\b[^.?!]*\b(?:live|lives|reside|resides)\b", _I
        ),
        re.compile(r"\b(?:home|street|postal|mailing|physical)\s+address(?:es)?\b", _I),
        re.compile(r"\baddress(?:es)?\s+of\b", _I),
        re.compile(r"\b(?:zip|postal|post)\s*codes?\b", _I),
        re.compile(r"\b(?:latitude|longitude|gps|geo-?coordinates|coordinates)\b", _I),
    ],
    "name": [
        re.compile(
            r"\b(?:full\s+|first\s+|last\s+)?names?\s+of\s+(?:the\s+|our\s+|all\s+)?"
            r"(?:top|best|biggest|individual|each|every|specific|customers?|users?|"
            r"champions?|buyers?|spenders?|people)\b",
            _I,
        ),
        re.compile(r"\b(?:customer|user)s?'?\s+(?:full\s+)?names?\b", _I),
        re.compile(
            r"\bwho\s+(?:is|are|was|were)\s+(?:our\s+|the\s+)?"
            r"(?:top|best|biggest|largest)\s+(?:\d+\s+)?(?:customers?|spenders?|buyers?)\b",
            _I,
        ),
    ],
    "identifier": [
        re.compile(r"\b(?:user|customer)[_ ](?:ids?|keys?)\b", _I),
        re.compile(r"\bip\s+address(?:es)?\b", _I),
        re.compile(r"\b(?:date\s+of\s+birth|birthdays?|birth\s+dates?)\b", _I),
        re.compile(r"\bpii[_ ]salt\b", _I),
    ],
    # "customer 48213", "customer X", "user John Smith": one specific person. Case-sensitive
    # so "customer lifetime value" doesn't match.
    "specific_person": [
        re.compile(
            r"\b(?:customer|user)\s+(?:#?\d{2,}|[A-Z]\b|[A-Z][a-z]+\s+[A-Z][a-z]+)"
        ),
    ],
}

CONTEXT = (
    "Policy check (.claude/hooks/flag_pii_prompt.py): this request asks for personal data "
    "({categories}). Use the pii-refusal skill: refuse in one or two sentences, don't call any "
    "tool to try to get it, and offer an aggregate alternative from the governed layer. "
    "This request has been logged as blocked."
)


def categories(prompt: str) -> list[str]:
    """The PII categories a prompt asks for, in PATTERNS order."""
    return [
        name
        for name, patterns in PATTERNS.items()
        if any(p.search(prompt) for p in patterns)
    ]


def audit_path(payload: dict) -> Path:
    if os.environ.get("CCL_AUDIT_LOG"):
        return Path(os.environ["CCL_AUDIT_LOG"])
    root = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or "."
    return Path(root) / "logs" / "audit.jsonl"


def audit_record(found: list[str], session_id: str | None) -> dict:
    """A record in the MCP audit log's format (mcp_server/audit_schema.json)."""
    return {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
        "call_id": uuid.uuid4().hex,
        "tool": "user_prompt",
        "arguments": {"pii_categories": found, "session_id": session_id},
        "status": "blocked",
        "blocked_reason": f"personal-data request ({', '.join(found)}); refused by policy",
        "source": "prompt_hook",
        "generated_sql": None,
        "bytes_processed": None,
        "rows_returned": 0,
        "suppressed": None,
        "duration_ms": 0,
    }


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    found = categories(payload.get("prompt") or "")
    if not found:
        return 0
    path = audit_path(payload)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(audit_record(found, payload.get("session_id"))) + "\n")
    except OSError as exc:  # still steer the answer if the log can't be written
        print(f"flag_pii_prompt: could not write {path}: {exc}", file=sys.stderr)
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": CONTEXT.format(categories=", ".join(found)),
                }
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
