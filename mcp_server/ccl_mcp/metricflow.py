"""Generate MetricFlow SQL with `mf query --explain` as the ai target (nothing is executed)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence

from ccl_mcp import config

_MARKER = "SQL (remove --explain to see data or add --show-dataflow-plan to see the generated dataflow plan):"


class MetricFlowError(Exception):
    pass


def mf_args(
    metrics: Sequence[str],
    group_by: Sequence[str] = (),
    where: Sequence[str] = (),
    start: str | None = None,
    end: str | None = None,
    order_by: Sequence[str] = (),
    limit: int | None = config.ROW_LIMIT,
) -> list[str]:
    args = ["--metrics", ",".join(metrics)]
    if group_by:
        args += ["--group-by", ",".join(group_by)]
    for clause in where:
        args += ["--where", clause]
    if start:
        args += ["--start-time", start]
    if end:
        args += ["--end-time", end]
    if order_by:
        args += ["--order", ",".join(order_by)]
    if limit is not None:
        args += ["--limit", str(limit)]
    return args


def explain(args: Sequence[str], target: str = "ai") -> str:
    """The SQL `mf query <args>` would run, for the dbt target (default ai)."""
    env = {**os.environ, "DBT_TARGET": target}
    proc = subprocess.run(
        ["mf", "query", *args, "--explain"],
        cwd=config.DBT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=config.MF_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0 or _MARKER not in proc.stdout:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        raise MetricFlowError("mf query --explain failed: " + " | ".join(detail))
    return proc.stdout.split(_MARKER, 1)[1].strip()
