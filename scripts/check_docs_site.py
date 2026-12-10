"""Check a dbt docs build before it is published: no PII salt, no compiled SQL.

Compiled SQL of models that use hash_pii() contains PII_SALT, and `dbt docs generate`
embeds compiled SQL in manifest.json and in the static index.html. The public docs site is
therefore built with `--no-compile --empty-catalog` (raw Jinja only, no warehouse access),
and this script fails if that ever changes:
  - any node in manifest.json has compiled_code;
  - any file in the site directory contains the salt (PII_SALT from the environment, if set;
    the value is never printed).

    uv run python scripts/check_docs_site.py --manifest <target>/manifest.json --site <dir>

Exit 0 clean, 1 on a finding, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path


def compiled_nodes(manifest: dict) -> list[str]:
    nodes = {**manifest.get("nodes", {}), **manifest.get("analyses", {})}
    return sorted(uid for uid, node in nodes.items() if node.get("compiled_code"))


def files_with(secret: str, site: Path) -> list[str]:
    hits = []
    needle = secret.encode()
    for path in sorted(site.rglob("*")):
        if path.is_file() and needle in path.read_bytes():
            hits.append(str(path.relative_to(site)))
    return hits


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--site", type=Path, required=True)
    args = p.parse_args(argv)
    if not args.manifest.is_file() or not args.site.is_dir():
        print(
            "ERROR: --manifest must be a file and --site a directory", file=sys.stderr
        )
        return 2

    problems = []
    compiled = compiled_nodes(json.loads(args.manifest.read_text()))
    if compiled:
        problems.append(
            f"{len(compiled)} nodes have compiled SQL (e.g. {compiled[0]}); "
            "build with dbt docs generate --no-compile"
        )
    salt = os.environ.get("PII_SALT", "")
    if salt:
        hits = files_with(salt, args.site)
        if hits:
            problems.append(f"PII_SALT found in {', '.join(hits)}")
    else:
        print(
            "note: PII_SALT not set; skipped the salt scan (compiled-SQL check still ran)"
        )

    for problem in problems:
        print(f"FAIL: {problem}", file=sys.stderr)
    if not problems:
        print(
            f"OK: no compiled SQL; {'no PII_SALT in ' + str(args.site) if salt else 'salt scan skipped'}"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
