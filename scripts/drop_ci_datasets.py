"""Drop the throwaway BigQuery datasets of one PR's CI build (ci_pr_<N> and ci_pr_<N>_<layer>).

dbt's `ci` target writes to ci_pr_<N>, and dbt appends each layer's custom schema, so a build
creates ci_pr_<N>_staging, ci_pr_<N>_silver, ci_pr_<N>_gold, ci_pr_<N>_semantic and
ci_pr_<N>_certified_metrics. This deletes exactly those datasets and refuses any other name. It is the only deletion CI does.

    uv run python scripts/drop_ci_datasets.py 42            # drop ci_pr_42 and ci_pr_42_*
    uv run python scripts/drop_ci_datasets.py 42 --dry-run  # only list them

Exits 0 when there is nothing to drop (e.g. the build failed before creating datasets).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Sequence

DEFAULT_PROJECT = "ccl-surendrathota-01"


def ci_dataset_pattern(pr_number: int) -> re.Pattern[str]:
    """ci_pr_<N> or ci_pr_<N>_<layer>, and nothing else (ci_pr_4 must not match ci_pr_42)."""
    return re.compile(rf"^ci_pr_{pr_number}(?:_[a-z][a-z0-9_]*)?$")


def select_datasets(dataset_ids: Iterable[str], pr_number: int) -> list[str]:
    pattern = ci_dataset_pattern(pr_number)
    return sorted(d for d in dataset_ids if pattern.match(d))


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError(
            f"PR number must be a positive integer, got {value}"
        )
    return n


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("pr_number", type=_positive_int, help="Pull request number")
    p.add_argument(
        "--project", default=DEFAULT_PROJECT, help="GCP project (default: %(default)s)"
    )
    p.add_argument(
        "--dry-run", action="store_true", help="List the datasets without deleting them"
    )
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None, client=None) -> int:
    args = parse_args(argv)
    if client is None:
        from google.cloud import bigquery

        client = bigquery.Client(project=args.project, location="US")

    listed = (d.dataset_id for d in client.list_datasets(project=args.project))
    targets = select_datasets(listed, args.pr_number)
    if not targets:
        print(f"No datasets to drop for PR {args.pr_number}")
        return 0
    for dataset_id in targets:
        ref = f"{args.project}.{dataset_id}"
        if args.dry_run:
            print(f"Would drop {ref}")
            continue
        client.delete_dataset(ref, delete_contents=True, not_found_ok=True)
        print(f"Dropped {ref}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
