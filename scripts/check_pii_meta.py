"""Fail if a staging, silver or gold column has no valid meta.pii, or a gold column is direct.

Reads dbt's manifest.json (written by dbt parse/compile/build). Every column declared on a
model in those layers must set meta.pii to direct, indirect or none, under `config.meta` or
`meta`. Gold columns must not be `direct`: direct identifiers belong only in restricted_pii
(docs/adr/0001-pii-protected-by-permissions-not-prompts.md). A gold model with no declared
columns also fails. Gold contracts are enforced, so every gold column is declared and
checked; staging and silver are checked as declared.

    uv run python scripts/check_pii_meta.py dbt/target/manifest.json

Exit codes: 0 ok, 1 violations, 2 unreadable manifest.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

CHECKED_LAYERS = ("staging", "silver", "gold")
VALID = {"direct", "indirect", "none"}
PROJECT = "customer_context"


def _layer(node: dict) -> str | None:
    fqn = node.get("fqn") or []
    return fqn[1] if len(fqn) > 2 and fqn[0] == PROJECT else None


def _pii(column: dict) -> object:
    config_meta = (column.get("config") or {}).get("meta") or {}
    if "pii" in config_meta:
        return config_meta["pii"]
    return (column.get("meta") or {}).get("pii")


def violations(manifest: dict) -> list[str]:
    problems = []
    for node in manifest.get("nodes", {}).values():
        if node.get("resource_type") != "model":
            continue
        layer = _layer(node)
        if layer not in CHECKED_LAYERS:
            continue
        name = node.get("name")
        columns = node.get("columns") or {}
        if layer == "gold" and not columns:
            problems.append(f"{layer}.{name}: no columns declared")
        for column_name, column in sorted(columns.items()):
            pii = _pii(column)
            where = f"{layer}.{name}.{column_name}"
            if pii is None:
                problems.append(f"{where}: missing meta.pii")
            elif pii not in VALID:
                problems.append(
                    f"{where}: meta.pii is {pii!r}, expected one of {sorted(VALID)}"
                )
            elif layer == "gold" and pii == "direct":
                problems.append(
                    f"{where}: meta.pii is 'direct'; direct identifiers belong in restricted_pii"
                )
    return sorted(problems)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("manifest", type=Path, help="Path to dbt's target/manifest.json")
    args = p.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read {args.manifest}: {exc}", file=sys.stderr)
        return 2

    problems = violations(manifest)
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if problems:
        print(f"{len(problems)} meta.pii violation(s)", file=sys.stderr)
        return 1
    checked = sum(
        len(n.get("columns") or {})
        for n in manifest.get("nodes", {}).values()
        if n.get("resource_type") == "model" and _layer(n) in CHECKED_LAYERS
    )
    print(
        f"OK: {checked} columns in {', '.join(CHECKED_LAYERS)} have valid meta.pii; no direct in gold"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
