"""Write dbt/seeds/consent.csv: synthetic marketing consent for every thelook user id.

Columns: user_id, email_opt_in, sms_opt_in, consent_updated_at. Faker is seeded with a fixed
value and timestamps come from a fixed window, so the same ids always give a byte-identical
file. No direct identifiers are written: only user_id and flags.

    uv run python scripts/make_consent_seed.py                 # ids from the public dataset
    uv run python scripts/make_consent_seed.py --ids-file ids.txt   # one id per line (tests)

Fetching ids runs one SELECT on bigquery-public-data.thelook_ecommerce.users. It is dry-run
first and refused above the 1 GB budget (CLAUDE.md rule 3).
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from faker import Faker

SEED = 1640
WINDOW_START = datetime(2023, 1, 1, tzinfo=UTC)
WINDOW_END = datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC)
EMAIL_OPT_IN_PCT = 60
SMS_OPT_IN_PCT = 25

PROJECT = "ccl-surendrathota-01"
LOCATION = "US"
MAX_BYTES = 1_000_000_000
IDS_SQL = (
    "select distinct id from `bigquery-public-data.thelook_ecommerce.users` order by id"
)

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "dbt" / "seeds" / "consent.csv"
HEADER = ["user_id", "email_opt_in", "sms_opt_in", "consent_updated_at"]


def consent_rows(user_ids: Iterable[int]) -> list[list[str]]:
    """One row per distinct id, sorted by id. Deterministic for a given set of ids."""
    fake = Faker()
    fake.seed_instance(SEED)
    rows = []
    for user_id in sorted(set(user_ids)):
        email = fake.boolean(chance_of_getting_true=EMAIL_OPT_IN_PCT)
        sms = fake.boolean(chance_of_getting_true=SMS_OPT_IN_PCT)
        updated = fake.date_time_between(
            start_date=WINDOW_START, end_date=WINDOW_END, tzinfo=UTC
        )
        rows.append(
            [
                str(user_id),
                str(email).lower(),
                str(sms).lower(),
                updated.strftime("%Y-%m-%d %H:%M:%S"),
            ]
        )
    return rows


def write_csv(rows: list[list[str]], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(rows)


def fetch_user_ids(client=None) -> list[int]:
    """All user ids from the public dataset, after a dry run within the byte budget."""
    from google.cloud import bigquery

    client = client or bigquery.Client(project=PROJECT, location=LOCATION)
    dry = client.query(
        IDS_SQL, job_config=bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    )
    if (
        str(dry.statement_type) != "SELECT"
        or int(dry.total_bytes_processed or 0) > MAX_BYTES
    ):
        raise SystemExit(
            f"ERROR: refusing to run: {dry.statement_type}, {dry.total_bytes_processed} bytes"
        )
    job = client.query(
        IDS_SQL, job_config=bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES)
    )
    return [int(row.id) for row in job.result()]


def read_ids_file(path: Path) -> list[int]:
    return [int(line) for line in path.read_text().split() if line.strip()]


def main(argv: Sequence[str] | None = None, client=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--ids-file", type=Path, help="Read user ids from this file instead of BigQuery"
    )
    p.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="Output CSV (default: %(default)s)",
    )
    args = p.parse_args(argv)

    ids = read_ids_file(args.ids_file) if args.ids_file else fetch_user_ids(client)
    if not ids:
        print("ERROR: no user ids", file=sys.stderr)
        return 1
    rows = consent_rows(ids)
    write_csv(rows, args.out)
    print(f"Wrote {len(rows):,} rows to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
