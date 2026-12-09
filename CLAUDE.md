# customer-context-layer

A governed customer data layer on BigQuery, built with dbt and MetricFlow, that AI agents can
query safely. Scaffolded from thelook-claude-analytics.

## Hard rules

These are not negotiable. If a task seems to need breaking one, stop and ask the user.

1. **Never query `ccl_restricted_pii`.** Don't read, join, sample, describe or dry-run against it,
   and don't write SQL that references it. PII is protected by IAM, not by this file
   ([ADR 0001](docs/adr/0001-pii-protected-by-permissions-not-prompts.md)): `ai-reader` and
   `github-ci` have no grant on it. The PreToolUse hook and `scripts/dry_run.py` also refuse it.
2. **No DML or DDL.** No `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE`, `CREATE`, `ALTER` or
   `DROP` by hand. Only dbt models write data, through `dbt build`/`dbt run`. `dry_run.py` rejects
   any statement BigQuery does not parse as `SELECT`, and the hook blocks DML in `bq query`.
3. **Dry-run every query before running it**, including ad-hoc SQL, compiled dbt SQL and
   `mf query --explain` output:
   `uv run python scripts/dry_run.py <file.sql | ->`. The budget is 1 GB (it exits 1 above that),
   matching `maximum_bytes_billed` in `dbt/profiles.yml`.
4. **Metrics come only from MetricFlow.** Answer metric questions with `mf query` against the
   semantic layer. Don't hand-write aggregate SQL to compute a metric. If a metric is missing,
   propose adding it to the semantic layer instead.
5. **Every gold column needs `meta.pii`.** Each column of each model in `dbt/models/gold/` must
   declare `meta: {pii: none | indirect | direct}` in its YAML. Gold models also have
   enforced contracts, so every column is declared with a `data_type`.
6. **Stop and ask before any IAM, cloud or `git push` action.** That covers `gcloud`, IAM
   bindings (`bq add-iam-policy-binding`, etc.), creating or deleting cloud resources (`bq mk`,
   `bq rm`), GitHub secrets and settings, and `git push`. You may edit scripts such as
   `scripts/setup_wif.sh`, but the user runs them. `.claude/settings.json` sets these to
   `ask` or `deny`.

## Project

- GCP project `ccl-surendrathota-01`, location `US`.
- Datasets, all pre-existing:

  | Dataset | Purpose | Written by |
  | --- | --- | --- |
  | `ccl_bronze` | Raw landed data, read as dbt source `bronze` | ingestion (not dbt) |
  | `ccl_staging` | Cleaned, renamed views | dbt |
  | `ccl_silver` | Conformed entities | dbt |
  | `ccl_gold` | Consumption tables, contracts, `meta.pii` on every column | dbt |
  | `ccl_restricted_pii` | Direct identifiers. **Off limits** (rule 1) | not this project |
  | `ccl_semantic` | Semantic-layer tables for MetricFlow | dbt |
  | `ccl_certified_metrics` | Certified metric outputs | dbt |
  | `ccl_audit` | Audit records | not dbt |

- Service accounts: `dbt-runner` builds models; `ai-reader` gives agents read access with no PII;
  `github-ci` runs CI through Workload Identity Federation (`scripts/setup_wif.sh`).

## dbt

- The dbt project is in `dbt/` (name `customer_context`), and `profiles.yml` lives there too.
  Run dbt from `dbt/`.
- The target comes from `DBT_TARGET` (default `dev`):
  - `dev`: impersonates `dbt-runner`, base dataset `ccl`.
  - `ai`: impersonates `ai-reader`, base dataset `ccl`. Use it for agent reads (`mf query`,
    `dbt show`).
  - `ci`: GitHub Actions only, dataset `$DBT_CI_DATASET` (`ci_pr_<N>`).
- Folder-level `+schema` plus base dataset `ccl` gives `ccl_<layer>`. A model must live under a
  layer folder (`staging`, `silver`, `gold`, `semantic`, `certified_metrics`).
- Every target sets `maximum_bytes_billed: 1000000000`.
- Impersonation needs your gcloud user ADC and `roles/iam.serviceAccountTokenCreator` on the SA:
  `gcloud auth application-default login`.

## Commands

```bash
uv sync --all-groups
cd dbt && uv run dbt debug                    # dev (dbt-runner)
cd dbt && DBT_TARGET=ai uv run dbt debug      # ai (ai-reader)
cd dbt && uv run dbt build
uv run python scripts/dry_run.py path/to/query.sql
uv run pytest scripts
uv run pre-commit run --all-files
```

## Guardrails in this repo

- `.claude/hooks/block_destructive_bq.py` (PreToolUse, Bash): blocks `bq rm`, `DROP TABLE` or
  `DROP SCHEMA`, any `bq`/`dbt show`/`mf query` that mentions `ccl_restricted_pii`, and DML or
  DDL in `bq query`.
- `.claude/hooks/lint_sql.py` (PostToolUse, Edit|Write): runs sqlfluff on changed `.sql` files.
- CI (`.github/workflows/ci.yml`): pre-commit, pytest, sqlfluff, and `dbt build` into
  `ci_pr_<N>_*`, then `scripts/drop_ci_datasets.py`, which deletes only that PR's datasets.
