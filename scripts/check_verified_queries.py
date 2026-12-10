"""Compile every verified query with MetricFlow and dry-run the SQL it generates.

For each entry in context/verified_queries.yml, runs `mf query ... --explain` with the
arguments scripts/build_context.py renders, then puts the SQL through kpi_checks.py's
guards (no restricted_pii, SELECT only, within the 1 GB budget) as a BigQuery dry run.
Nothing is executed. This catches queries that validate structurally but fail in MetricFlow
or BigQuery.

    uv run python scripts/check_verified_queries.py              # ai target, as ai-reader
    uv run python scripts/check_verified_queries.py --target ci  # CI, on ci_pr_<N>_*

Exit codes: 0 all compile and dry-run, 1 one or more failed, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
QUERIES = HERE.parent / "context" / "verified_queries.yml"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


kpi = _load("kpi_checks")
context = _load("build_context")


def check_all(
    queries: Sequence[Mapping[str, Any]],
    client,
    max_bytes: int,
    explain: Callable[[Sequence[str]], str],
) -> list[tuple[str, str | None]]:
    """(id, error or None) per query."""
    results = []
    for q in queries:
        try:
            _, total = kpi.guard(client, explain(context.mf_args(q)), max_bytes)
            print(f"ok   {q['id']:<34} {kpi.dry_run.human_bytes(total)}")
            results.append((q["id"], None))
        except kpi.QueryRefused as exc:
            print(f"FAIL {q['id']:<34} {exc}", file=sys.stderr)
            results.append((q["id"], str(exc)))
    return results


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--queries", type=Path, default=QUERIES)
    p.add_argument("--target", choices=("ai", "ci"), default="ai")
    p.add_argument("--max-bytes", type=int, default=kpi.dry_run.DEFAULT_MAX_BYTES)
    args = p.parse_args(argv)

    try:
        queries = yaml.safe_load(args.queries.read_text())["queries"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        print(f"ERROR: cannot read {args.queries}: {exc}", file=sys.stderr)
        return 2

    results = check_all(
        queries,
        kpi.bigquery_client(args.target),
        args.max_bytes,
        lambda mf_args: kpi.mf_explain_args(mf_args, args.target),
    )
    failed = [qid for qid, error in results if error]
    if failed:
        print(
            f"FAIL: {len(failed)} of {len(results)} verified queries", file=sys.stderr
        )
        return 1
    print(f"OK: {len(results)} verified queries compile and dry-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
