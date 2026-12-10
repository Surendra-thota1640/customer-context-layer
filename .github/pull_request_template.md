## What and why

<!-- What changes, and the problem or request behind it. Link the issue if there is one. -->

## Type of change

- [ ] Metric definition (anything under `dbt/models/semantic/metrics/`, or a semantic model, gold column or seed a metric reads)
- [ ] New metric
- [ ] Gold model or contract
- [ ] Tooling, CI or docs only

## Metric definition change checklist

Skip this section only if no metric's value or meaning can change.

**Metrics affected:** <!-- e.g. retention_rate_m1, historical_clv_sek -->

- [ ] **Owner sign-off.** The owner in `config.meta.owner` (growth, finance or crm) has approved, through the CODEOWNERS review request or a linked comment.
- [ ] **Description and caveats updated.** The `description` says what is counted, how it is bucketed by `metric_time`, and every known caveat. Agents read it.
- [ ] **Label and synonyms.** The `label` is still accurate, and the `synonyms` cover the words people use for it without clashing with another metric.
- [ ] **Certification.** `certified` is still true only if the definition is final and reconciled. A metric whose meaning changed is reviewed again before it stays certified.
- [ ] **Reconciliation.** `uv run python scripts/kpi_checks.py` passes, and `CHECKS` in `scripts/kpi_checks.py` is updated to the new definition, written independently of the semantic model.
- [ ] **Before and after values.** Paste the metric for the check window (Jan–Jun 2025) from before and after the change, and explain any difference:

  | Metric | Period | Before | After | Why |
  | --- | --- | --- | --- | --- |
  |  |  |  |  |  |

- [ ] **Downstream impact.** Dashboards, saved queries, agent prompts or docs that use the metric are listed or updated. Say whether historical values move.
- [ ] **Shared rules.** Any change to a shared rule (valid order = not Cancelled, net revenue excludes Cancelled and Returned items, the USDSEK rate, `as_of_date`) is called out here, since it affects several owners' metrics.

## Dashboard marts

- [ ] A metric added to a saved query (`dbt/models/semantic/saved_queries.yml`) brings its companion count, and every metric has `config.meta.value_type`.
- [ ] `uv run python scripts/export_certified_metrics.py --no-load` passes; if marts change shape, dashboards using them are updated.
- [ ] After an export, `uv run python scripts/parity.py` passes (the nightly job runs both).

## Agent context

- [ ] A new or renamed certified metric has a `context/glossary.yml` entry and at least one `context/verified_queries.yml` query.
- [ ] Glossary synonyms don't collide with another metric's (`build_context.py` checks this).
- [ ] `context/context.json` is regenerated and committed: `cd dbt && uv run dbt parse && cd .. && uv run python scripts/build_context.py`.
- [ ] `context/policies.yml` changes (PII, minimum group size, consent) are approved by their owner (crm for consent).

## Agent skills, hooks and evals

- [ ] Changes to `.claude/skills/`, `.claude/agents/`, `.claude/hooks/`, the glossary or the MCP server: ran `make evals LIMIT=5` (or the full `make evals`) and committed `docs/eval-results.md`.
- [ ] A new PII pattern in `flag_pii_prompt.py` doesn't flag any verified query or non-PII eval question (pytest checks).

## Data and PII

- [ ] New or changed columns in staging, silver or gold declare `meta.pii`, and gold columns have a `data_type` (`scripts/check_pii_meta.py` passes).
- [ ] Nothing new reads `ccl_restricted_pii` or exposes `user_id` outside it.
- [ ] Every query was dry-run (`scripts/dry_run.py`) and stays under 1 GB.

## Checks

- [ ] `uv run pre-commit run --all-files`
- [ ] `uv run pytest scripts`
- [ ] `cd dbt && uv run dbt build` (dev) passes
- [ ] `cd dbt && uv run mf validate-configs`
