#!/usr/bin/env python3
"""PostToolUse hook (Edit|Write): run sqlfluff on a .sql file Claude just changed.

Files under dbt/ are linted with the repo's .sqlfluff (dbt templater, BigQuery dialect).
Other .sql files are linted with the raw templater, since the dbt templater can only
render files inside the dbt project. Compiled output under dbt/target/ is skipped.
Exit code 2 shows the lint report to Claude so it fixes the file. Registered in
.claude/settings.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    file_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if not file_path.endswith(".sql"):
        return 0

    project_dir = Path(
        os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or "."
    ).resolve()
    path = Path(file_path).resolve()
    if not path.is_file():
        return 0

    dbt_dir = project_dir / "dbt"
    if path.is_relative_to(dbt_dir / "target") or path.is_relative_to(
        dbt_dir / "dbt_packages"
    ):
        return 0

    cmd = ["uv", "run", "--quiet", "sqlfluff", "lint", str(path)]
    if not path.is_relative_to(dbt_dir):
        cmd += ["--templater", "raw", "--dialect", "bigquery"]

    result = subprocess.run(
        cmd, cwd=project_dir, capture_output=True, text=True, check=False
    )
    if result.returncode == 0:
        return 0

    report = (result.stdout + result.stderr).strip()
    print(
        f"sqlfluff lint failed for {path.relative_to(project_dir) if path.is_relative_to(project_dir) else path}:\n"
        f"{report}\n"
        "Fix these violations (or run `uv run sqlfluff fix <file>`) before moving on.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
