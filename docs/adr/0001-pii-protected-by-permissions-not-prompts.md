# ADR 0001: PII is protected by permissions, not prompts

- **Status:** Accepted
- **Date:** 2026-12-09

## Context

This project builds a customer data layer that AI agents (Claude Code, MCP tools, MetricFlow
clients) query directly. Some customer data is personally identifiable: names, emails, phone
numbers, addresses and payment details.

The tempting control is an instruction, a line in CLAUDE.md or a system prompt saying "do
not read PII". That isn't a security boundary:

- **Prompts are advisory.** A model can misread, forget or deprioritize an instruction,
  especially deep in a long session or after context is summarized.
- **Prompts can be overridden.** Text the agent reads (a table description, a ticket, a
  web page, a column value) can carry instructions that compete with the rules.
- **Prompts don't cover every path.** A tool, script or new agent that never loaded
  CLAUDE.md is bound by nothing in it.
- **Prompts can't be audited.** BigQuery IAM can show who was able to read a dataset. No
  equivalent shows whether a model "followed" an instruction.

If a credential can read PII, we have to assume that it eventually will.

## Decision

PII is protected by **BigQuery IAM on the identity running the query**, not by instructions
to the agent.

1. **Isolation.** Direct identifiers live only in the `ccl_restricted_pii` dataset
   (`customers_pii`, the only model that selects them). Other datasets (`ccl_staging` through
   `ccl_certified_metrics`) hold no direct identifiers: `stg_users` drops names, email,
   street, postal code and coordinates, and `stg_events` drops `ip_address`. Gold joins on
   `customer_key` and never exposes `user_id`. The `consent` seed holds only `user_id` and
   flags.
2. **Agents run as identities with no PII grant.**
   - `ai-reader`: used by the dbt `ai` target and any agent-facing tool. It reads
     the non-PII layers and has **no role on `ccl_restricted_pii`**.
   - `github-ci`: CI through Workload Identity Federation. It gets `bigquery.jobUser` and
     `bigquery.user` on the project and ownership of the `ci_pr_*` datasets it creates, and
     **no grant on any `ccl_*` dataset**. It also gets no project-level data role, since that
     would include every dataset. CI reads the public, synthetic thelook dataset and builds
     every layer, including its own restricted copy, into `ci_pr_<N>_*` (see 6).
   - Access to `ccl_restricted_pii` is granted per dataset to named humans or pipelines
     that need it. Agents never get it.
3. **Every gold column is classified.** Each column carries `meta.pii`
   (`none` / `indirect` / `direct`). `direct` should never appear in gold. If it does,
   the column belongs in `ccl_restricted_pii`.
4. **Prompts and hooks are defense in depth, not the control.** CLAUDE.md forbids querying
   `ccl_restricted_pii`. The PreToolUse hook blocks commands that mention it, and
   `scripts/dry_run.py` refuses SQL that references it. These catch mistakes early and give
   a clear error, but the design assumes they can fail. When they do, BigQuery returns
   `Access Denied`.
5. **IAM changes are human-only.** Claude may edit IAM scripts (`scripts/setup_wif.sh`) but
   must stop and ask before running any IAM or cloud command (CLAUDE.md rule 6,
   `.claude/settings.json` `ask`/`deny` rules).
6. **CI builds a throwaway restricted layer.** To test the whole pipeline, CI builds
   `restricted_pii` too, into `ci_pr_<N>_restricted_pii`, from `bigquery-public-data`. That
   data is synthetic and public, the dataset is owned by `github-ci`, and it is dropped at the
   end of every run. No real PII and no `ccl_*` data ever reaches CI.
7. **Pseudonymous keys are salted.** Non-restricted layers join on `customer_key =
   hash_pii(id)`, a SHA-256 over a secret salt (`PII_SALT`), so the key can't be reversed by
   hashing candidate IDs. The salt is in `.env` locally and a GitHub secret in CI, and dbt
   refuses to run without it. It does appear in compiled SQL (`dbt/target/`, gitignored,
   including the partial-parse cache) and in BigQuery job query text, which only principals
   with `bigquery.jobs.listAll` can see. `ai-reader` must never hold that permission.

## Consequences

- **Good:** a prompt injection, a misread instruction or a new agent can't exfiltrate PII
  through these identities, because the credential can't read it. A PII exposure would need
  an IAM change, which is visible in Cloud Audit Logs and needs a human.
- **Good:** "who can read PII?" has one checkable answer: the IAM policy on
  `ccl_restricted_pii`.
- **Cost:** use cases that need identifiers (for example, an outbound email list) can't be
  served by agents. They need a separate, human-run pipeline with its own grant.
- **Known gap (M1, by design):** the source is the public, synthetic
  `bigquery-public-data.thelook_ecommerce`, which every Google account can read, `ai-reader`
  included. So the boundary is proven for `ccl_restricted_pii` itself, but the raw source is
  not protected. With real customer data, the source must be a private dataset (for example
  `ccl_bronze`) with no grant to `ai-reader` or `github-ci`.
- **Enforced in CI:** `scripts/check_pii_meta.py` fails the build if any staging, silver or
  gold column lacks a valid `meta.pii`, or any gold column is `direct`.
- **Cost:** rotating `PII_SALT` changes every `customer_key`, so it means a full rebuild and
  breaks any key stored outside dbt.
- **Cost:** staging, silver and gold need `meta.pii` on every column, which is extra YAML per
  model.
- **Verify periodically:** run `bq show --format=prettyjson ccl-surendrathota-01:ccl_restricted_pii`
  and confirm neither `ai-reader` nor `github-ci` appears in its access list. Also confirm that
  neither holds a project-level BigQuery data role (`dataViewer`, `dataEditor`, `dataOwner`,
  `admin`) or `bigquery.jobs.listAll`, and that `github-ci` is on no `ccl_*` access list.
