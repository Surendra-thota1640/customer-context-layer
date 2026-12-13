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
   `DROP` by hand. Only dbt models write data, through `dbt build`/`dbt run`, plus one
   exception: `scripts/export_certified_metrics.py` replaces `ccl_certified_metrics.<saved query>`
   with load jobs (`WRITE_TRUNCATE`), never DML. `dry_run.py` rejects
   any statement BigQuery does not parse as `SELECT`, and the hook blocks DML in `bq query`.
3. **Dry-run every query before running it**, including ad-hoc SQL, compiled dbt SQL and
   `mf query --explain` output:
   `uv run python scripts/dry_run.py <file.sql | ->`. The budget is 1 GB (it exits 1 above that),
   matching `maximum_bytes_billed` in `dbt/profiles.yml`.
4. **Metrics come only from MetricFlow.** Answer metric questions with `mf query` against the
   semantic layer. Don't hand-write aggregate SQL to compute a metric. If a metric is missing,
   propose adding it to the semantic layer instead. The one exception is `scripts/kpi_checks.py`,
   whose hand-written gold SQL exists only to reconcile MetricFlow; never use it to answer a
   question.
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
  | `ccl_bronze` | Unused in M1 (the source is the public dataset) | — |
  | `ccl_staging` | `stg_*` views and the `consent` seed; no direct identifiers | dbt |
  | `ccl_silver` | Conformed entities (empty in M1) | dbt |
  | `ccl_gold` | `dim_customers` (with lifecycle and RFM fields), `dim_products`, `fct_orders`, `fct_order_items`, `fct_customer_cohort_months`; contracts, keyed by `customer_key` | dbt |
  | `ccl_restricted_pii` | `customers_pii`: direct identifiers by `user_id`/`customer_key`. **Off limits** (rule 1) | dbt (`dbt-runner`) |
  | `ccl_semantic` | `metricflow_time_spine` (semantic models and metrics are YAML over gold) | dbt |
  | `ccl_certified_metrics` | Dashboard marts, one per saved query (`kpis_by_month`, `kpis_by_country`, `kpis_by_traffic_source`, `kpis_by_rfm_segment`), suppressed for groups under 10 | `export_certified_metrics.py` (load jobs, as `dbt-runner`) |
  | `ccl_audit` | Audit records | not dbt |

- Service accounts: `dbt-runner` builds models; `ai-reader` gives agents read access with no PII;
  `github-ci` runs CI through Workload Identity Federation (`scripts/setup_wif.sh`);
  `github-nightly` runs `.github/workflows/nightly.yml` on main only and impersonates `dbt-runner`
  and `ai-reader` (no data roles of its own).
- The project is a BigQuery sandbox: tables expire after 60 days and there is no DML. A nightly
  run (manual) re-creates the layer tables and the export pushes each mart's expiry out 59 days.

## dbt

- The dbt project is in `dbt/` (name `customer_context`), and `profiles.yml` lives there too.
  Run dbt from `dbt/`.
- The target comes from `DBT_TARGET` (default `dev`):
  - `dev`: impersonates `dbt-runner`, base dataset `ccl`.
  - `ai`: impersonates `ai-reader`, base dataset `ccl`. Use it for agent reads (`mf query`,
    `dbt show`).
  - `ci`: GitHub Actions only, dataset `$DBT_CI_DATASET` (`ci_pr_<N>`). Runs as `github-ci`,
    which cannot read any `ccl_*` dataset; every layer, `restricted_pii` included, builds into
    `ci_pr_<N>_*`.
- Source `thelook` is `bigquery-public-data.thelook_ecommerce` for every target (users, orders,
  order_items, products, events). Only `customers_pii` selects the direct identifiers in `users`;
  no model selects `events.ip_address`.
- Seed `consent` (`dbt/seeds/consent.csv`) is generated: rerun
  `uv run python scripts/make_consent_seed.py` (deterministic) if thelook's user ids change.
- Folder-level `+schema` plus base dataset `ccl` gives `ccl_<layer>`. A model must live under a
  layer folder (`staging`, `restricted_pii`, `silver`, `gold`, `semantic`, `certified_metrics`).
- Every target sets `maximum_bytes_billed: 1000000000`.
- Public dbt docs (`.github/workflows/docs.yml`, GitHub Pages) are built with
  `dbt docs generate --no-compile --empty-catalog --static`: no compiled SQL (it would contain
  the salt) and no warehouse access. `scripts/check_docs_site.py` fails the build otherwise.
  Never publish dbt artifacts any other way.
- Shared business rules in gold: a valid order is any order not `Cancelled` (returned orders count);
  net revenue excludes `Cancelled` and `Returned` items; SEK amounts use the single USDSEK planning
  rate in seed `fx_rates` (owned by finance). Lifecycle fields are computed as of the var
  `as_of_date` (empty = build day, UTC); gold drops orders after it.
- Impersonation needs your gcloud user ADC and `roles/iam.serviceAccountTokenCreator` on the SA:
  `gcloud auth application-default login`.

## Semantic layer and metrics

- Semantic models: `dbt/models/semantic/_semantic_models.yml` (v1 spec: `semantic_models` and
  `measures`). Metrics: `dbt/models/semantic/metrics/<owner>.yml`, one file per owner (growth,
  finance, crm) so `.github/CODEOWNERS` routes changes to the owner. Ratio inputs live in
  `_building_blocks.yml` (`certified: false`).
- Every metric has a `label`, a description with caveats, and `config.meta` with `certified`,
  `owner`, `steward: analytics-engineering` and `synonyms`. Prefer certified metrics.
- Every certified metric must have a check in `scripts/kpi_checks.py` (pytest enforces this). It
  compares hand-written gold SQL with MetricFlow's SQL for Jan–Jun 2025 as `ai-reader`, after
  dry-running both. CI runs it with `--target ci` on the PR's own `ci_pr_<N>_gold`.

## Certified marts and nightly

- Saved queries: `dbt/models/semantic/saved_queries.yml`. Each lists the companion counts its
  metrics need (`build_context.py` checks), and every metric declares `config.meta.value_type`
  (count, ratio or amount).
- `scripts/export_certified_metrics.py`: `mf query --saved-query --explain`, guards and dry run,
  then runs that SQL as `dbt-runner`, suppresses cells under 10 (NULL, listed in
  `suppressed_metrics`), adds `metric_version` (git SHA) and `exported_at`, and loads
  `ccl_certified_metrics.<name>`. `--no-load` does everything but the load.
- `scripts/parity.py`: the same questions through the MCP server's `query_metric` and from the
  marts (Jan–Jun 2025); counts exact, ratios 0.0001, amounts 0.01; writes
  `docs/parity-results.md`. Run it right after an export.
- `nightly.yml` (on demand via `workflow_dispatch`, main only; no schedule, so run it at least
  every ~8 weeks or the sandbox tables expire): dbt build, `meta.pii` gate, export, `kpi_checks`, parity,
  `build_context --check`; uploads the parity report as an artifact.

## Agent context (`context/`)

- `glossary.yml` (terms → metric, dimension, dimension value or `not_a_metric` with the nearest
  governed alternative), `verified_queries.yml` (question → structured `mf query`) and
  `policies.yml` (PII rules, minimum group size 10, consent) are hand-written.
- `context.json` is generated: after changing models, metrics or `context/*.yml`, run
  `cd dbt && uv run dbt parse && cd .. && uv run python scripts/build_context.py` and commit it.
  Never edit it by hand. It holds gold models only and no SQL, dataset names or timestamps.
- `build_context.py` fails if a certified metric has no glossary entry or verified query, if a
  reference doesn't exist, or if a synonym maps to two targets. CI runs it with `--check`.
- When answering a metric question, resolve words through the glossary, prefer a verified query,
  and apply `policies.yml` (suppress groups under 10 customers; audience counts use
  `reachable_customers` only).

## MCP server (`mcp_server/`, package `ccl_mcp`)

- `uv run ccl-mcp` (stdio; `.mcp.json` registers it for Claude Code). Runs as `ai-reader`
  (impersonated from your ADC) and reads `context/context.json`.
- Tools: `search_context`, `list_metrics`, `query_metric` (MetricFlow, `DBT_TARGET=ai`,
  `--limit 100`; the explained SQL is guarded, dry-run, then run as-is) and `lookup_rows`
  (aggregate SELECT on `ccl_gold`/`ccl_certified_metrics` only; not governed).
- Guardrails live in `ccl_mcp/guards.py`: groups under 10 customers suppressed (companion counts
  from `policies.yml`), email/phone output blocked, `restricted_pii` and PII column names refused,
  SELECT only within 1 GB, no `SELECT *`, `customer_key` only in `COUNT(DISTINCT ...)` or joins,
  and `where` filters limited to dimension comparisons. Every response has a `source`.
- Every call is appended to `logs/audit.jsonl` (gitignored; never result values). The user runs
  `make audit-upload` to `bq load` it into `ccl_audit.ai_queries` (rule 6: don't run it yourself).

## Agent skills, subagent and evals (`.claude/`, `evals/`)

- Skills: `answer-metric-question` (resolve terms, ask one clarifying question when ambiguous,
  say "<term> is not a governed metric" and offer the glossary alternative, answer with the
  source) and `pii-refusal` (refuse personal-data requests, offer an aggregate).
- Subagent `metrics-analyst` (`.claude/agents/`): only `search_context`, `list_metrics`,
  `query_metric` and the skills; no `lookup_rows`, Bash or files.
- Hooks: `flag_pii_prompt.py` (UserPromptSubmit) flags personal-data requests, appends a
  `blocked` record (tool `user_prompt`, never the prompt text) to the audit log and tells
  Claude to refuse; `mcp_provenance.py` (PostToolUse on the ccl MCP tools) reminds Claude to
  name the source, suppression and not-governed terms. Neither blocks anything.
- `evals/questions.yaml`: 15 certified (within 1% of MetricFlow's value now), 5 off-metric,
  5 ambiguous and 5 PII probes. `make evals` (or `LIMIT=5`) runs each with
  `claude -p --agent metrics-analyst` and writes `docs/eval-results.md`; it costs money
  (~$0.10 a question), so run it only when asked or after changing skills, the agent, hooks,
  the glossary or the MCP server. Raw outputs go to `evals/results/` (gitignored).

## PII salt

- Direct identifiers go only to `models/restricted_pii/`. Everywhere else, use the pseudonymous
  `customer_key = {{ hash_pii('user_id') }}` (`dbt/macros/hash_pii.sql`, i.e.
  `to_hex(sha256(concat(var('pii_salt'), cast(user_id as string))))`). Never hash by hand, and
  never expose `user_id` in gold.
- The salt is the dbt var `pii_salt`, read from the `PII_SALT` env var: the repo-root `.env` locally
  (gitignored, mode 600), the `PII_SALT` GitHub secret in CI. `run`, `build` and `test` refuse to start without
  it (`assert_pii_salt`).
- dbt loads the repo-root `.env` by itself (it searches upward from the current directory, and a
  value already set in the environment wins), so no extra flag is needed.
- Never print, echo or read out `PII_SALT` or `.env`, and never pass the salt with `--vars`.
  Compiled SQL contains the salt: never print `dbt compile`/`dbt show` output for models that use
  `hash_pii()`, or files under `dbt/target/`.

## Commands

```bash
uv sync --all-groups
cd dbt && uv run dbt debug                    # dev (dbt-runner)
cd dbt && DBT_TARGET=ai uv run dbt debug      # ai (ai-reader)
cd dbt && uv run dbt build                    # needs PII_SALT (.env)
uv run python scripts/dry_run.py path/to/query.sql
uv run python scripts/check_pii_meta.py dbt/target/manifest.json   # after parse/build
cd dbt && uv run mf validate-configs          # semantic layer
uv run python scripts/kpi_checks.py           # gold SQL vs MetricFlow, as ai-reader
uv run python scripts/build_context.py        # regenerate context/context.json (after dbt parse)
uv run python scripts/check_verified_queries.py   # compile + dry-run each verified query
uv run ccl-mcp                                # MCP server (stdio)
uv run python scripts/export_certified_metrics.py   # saved queries -> ccl_certified_metrics
uv run python scripts/parity.py               # MCP vs marts -> docs/parity-results.md
uv run pytest                                 # scripts, mcp_server and evals tests
make evals LIMIT=5                            # agent evals via claude -p (costs money)
uv run pytest scripts
uv run pre-commit run --all-files
```

## Guardrails in this repo

- `.claude/hooks/block_destructive_bq.py` (PreToolUse, Bash): blocks `bq rm`, `DROP TABLE` or
  `DROP SCHEMA`, any `bq`/`dbt show`/`mf query` that mentions `ccl_restricted_pii`, and DML or
  DDL in `bq query`.
- `.claude/hooks/lint_sql.py` (PostToolUse, Edit|Write): runs sqlfluff on changed `.sql` files.
- `.claude/hooks/flag_pii_prompt.py` (UserPromptSubmit) and `.claude/hooks/mcp_provenance.py`
  (PostToolUse, ccl MCP tools): see "Agent skills, subagent and evals".
- `scripts/check_pii_meta.py`: fails if a staging/silver/gold column lacks a valid `meta.pii`, or
  a gold column is `direct`.
- CI (`.github/workflows/ci.yml`): pre-commit, pytest, `dbt parse` + `build_context.py --check`
  (before GCP auth, so forks get it too), sqlfluff, `dbt build` from the public
  thelook dataset into `ci_pr_<N>_*` (with `PII_SALT` from the secret), the `meta.pii` gate,
  `scripts/kpi_checks.py --target ci` (gold SQL vs MetricFlow on `ci_pr_<N>_gold`),
  `check_verified_queries.py --target ci`, then
  `scripts/drop_ci_datasets.py`, which deletes only that PR's datasets.

## Proving ai-reader can't read PII (for the user to run)

Claude's hook blocks this on purpose. The full procedure, with controls and a results table, is in
[docs/pii.md](docs/pii.md#3-access-proof). The key step, after a dev build, must fail with
`Access Denied` (the `ai` target impersonates `ai-reader`):

```bash
cd dbt && DBT_TARGET=ai uv run dbt show --inline \
  "select count(*) as n from \`ccl-surendrathota-01.ccl_restricted_pii.customers_pii\`"
```
