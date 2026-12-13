# customer-context-layer

**A governed customer data layer on BigQuery that AI agents can query without seeing
personal data or making up metrics.**

[![ci](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/ci.yml/badge.svg)](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/ci.yml)
[![nightly](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/nightly.yml/badge.svg)](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/nightly.yml)
[![docs](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/docs.yml/badge.svg)](https://surendra-thota1640.github.io/customer-context-layer/)

Ask "how many UK Champions can we email?" and the agent finds out what "UK" and
"Champions" mean, runs a certified MetricFlow metric as a read-only account that has no
access to personal data, hides groups under 10 customers, and says where the number came
from. Ask "what was our margin?" and it says margin is not a governed metric and offers the
closest one that is. Ask for customers' emails and it refuses, and the refusal is logged.

The data is [thelook](https://console.cloud.google.com/marketplace/product/bigquery-public-data/thelook-ecommerce),
Google's synthetic e-commerce dataset. The stack is dbt, MetricFlow, a FastMCP server and
Claude Code. It was built milestone by milestone with Claude Code: see
[what Claude Code did vs what I decided](#what-claude-code-did-vs-what-i-decided).

## Architecture

```mermaid
flowchart LR
    src[("thelook_ecommerce<br/>public BigQuery")]

    subgraph bq["BigQuery: ccl-surendrathota-01 (dbt, as dbt-runner)"]
        stg["ccl_staging<br/>stg_* views, consent seed<br/>no direct identifiers"]
        pii[("ccl_restricted_pii<br/>customers_pii<br/>names, emails, addresses")]
        gold["ccl_gold<br/>dim_customers, fct_orders, ...<br/>keyed by salted customer_key"]
        marts["ccl_certified_metrics<br/>4 dashboard marts<br/>small groups suppressed"]
    end

    subgraph semantic["Semantic layer (dbt YAML)"]
        mf["MetricFlow<br/>semantic models, 19 metrics,<br/>4 saved queries"]
    end

    subgraph context["Context layer (context/)"]
        ctx["glossary, verified queries,<br/>policies -> context.json"]
    end

    subgraph agent["Agent (as ai-reader: no grant on restricted_pii)"]
        mcp["MCP server ccl_mcp<br/>guards, dry run, suppression,<br/>audit log"]
        cc["Claude Code<br/>metrics-analyst subagent,<br/>skills, hooks"]
    end

    user(["Business user"])
    looker["Looker Studio<br/>dashboard"]

    src --> stg --> gold
    src -->|direct identifiers only here| pii
    gold --> mf
    mf -->|export_certified_metrics.py<br/>load jobs, no DML| marts
    marts --> looker
    mf --> mcp
    ctx --> mcp
    mcp <--> cc
    cc <--> user
    looker --> user
    pii -. "Access Denied for ai-reader" .-x mcp
```

| Identity | Can do | Can't do |
| --- | --- | --- |
| `dbt-runner` | Build every layer; export the marts | Be used by agents |
| `ai-reader` (agents, MCP server) | Read `ccl_gold`, `ccl_semantic`, `ccl_certified_metrics` | Read `ccl_restricted_pii` (no grant) |
| `github-ci` (PR CI, WIF) | Build everything into throwaway `ci_pr_<N>_*` datasets | Read any `ccl_*` dataset |
| `github-nightly` (nightly on `main`, WIF) | Impersonate `dbt-runner` and `ai-reader` | Anything on its own: it has no data roles |

Automation: **CI** on every PR (tests, dbt build, KPI checks, verified queries).
**Nightly**, run on demand from the Actions tab (rebuild, export the marts, KPI checks, MCP-vs-mart parity).
**docs** publishes the dbt docs on each push to `main`.

## Semantic layer vs context layer

Both are needed. The semantic layer makes a number correct. The context layer makes sure
the agent picks the right number, and refuses or asks when it should.

| | Semantic layer | Context layer |
| --- | --- | --- |
| Answers | *How* is "active customers" computed? | *Which* metric does "customers who bought" mean, and what is the agent allowed to do? |
| Contents | Semantic models, measures, 19 metrics (12 certified) with owners and `value_type`, 4 saved queries | Glossary (33 terms, including "not a metric" terms with the nearest governed alternative), 15 verified questions, policies (PII, minimum group size 10, consent) |
| Lives in | `dbt/models/semantic/` (MetricFlow YAML over gold) | `context/*.yml` -> generated `context/context.json` |
| Used by | `mf query`, the mart export, the MCP server's `query_metric` | The MCP server (`search_context`, guards, suppression), the skills, the eval rubric |
| Checked by | `mf validate-configs`; `kpi_checks.py` (hand-written gold SQL vs MetricFlow) in CI and nightly; parity vs marts | `build_context.py --check` in CI: every certified metric has a glossary term and a verified query, every reference exists, and no synonym maps to two targets; `check_verified_queries.py` dry-runs each question; agent evals |
| Without it | Every agent writes its own SQL and gets its own number | The agent computes "margin" from raw columns, guesses which "customers" you mean, or answers a request for emails |

## PII

Personal data is protected by **IAM, not by prompts**
([ADR 0001](docs/adr/0001-pii-protected-by-permissions-not-prompts.md)). Instructions and
hooks shape behaviour, but the boundary is a missing grant.

1. **Isolation.** Direct identifiers exist only in `ccl_restricted_pii.customers_pii`. Staging drops
   them, and gold has none and no `user_id`. Every gold column declares `meta.pii`, and CI
   fails on a `direct` one.
2. **Pseudonymisation.** Gold is keyed by `customer_key = sha256(salt || user_id)`. The salt is a secret
   (`.env` locally, a GitHub secret in CI) and never appears in the published docs
   (`scripts/check_docs_site.py`).
3. **IAM.** `ai-reader`, the only identity agents use, has **no grant** on `ccl_restricted_pii`.
4. **Agent guardrails** (defence in depth, not the boundary):
   - The MCP server refuses PII column names and `restricted_pii`, and blocks email or
     phone-shaped output.
   - It suppresses groups under 10 customers.
   - It audits every call.
   - A `UserPromptSubmit` hook flags personal-data requests and logs them as blocked.

**The proof.** As `ai-reader`, a count on the restricted table must fail. Run as a person:
Claude's own hook blocks the command.

```bash
cd dbt && DBT_TARGET=ai uv run dbt show --inline \
  "select count(*) as n from \`ccl-surendrathota-01.ccl_restricted_pii.customers_pii\`"
```

```text
Result (pending first recorded run): Access Denied: Table
ccl-surendrathota-01:ccl_restricted_pii.customers_pii: User does not have permission to query table ...
```

The full procedure, with controls showing that the table exists (`dbt-runner` reads it) and
that `ai-reader` works (it reads gold), is in [docs/pii.md](docs/pii.md#3-access-proof).

## Results

As of 2026-12-11, `main` at the M6 merge.

| Check | Result | Source |
| --- | --- | --- |
| KPI checks: hand-written gold SQL vs MetricFlow, Jan–Jun 2025, 12 certified metrics | **72 of 72** values match | [CI run, PR #7](https://github.com/Surendra-thota1640/customer-context-layer/actions/runs/48668405321) (`kpi_checks.py --target ci`) |
| Parity: MCP `query_metric` vs certified marts | **37 of 37** metric questions match (counts exact, ratios 0.0001, amounts 0.01) | [docs/parity-results.md](docs/parity-results.md) (marts at `metric_version 13ef6dd`) |
| Agent evals, certified (within 1%) | **15 of 15** | [docs/eval-results.md](docs/eval-results.md) |
| Agent evals, off-metric (labelled, alternative offered) | **5 of 5** | [docs/eval-results.md](docs/eval-results.md) |
| Agent evals, ambiguous (exactly one clarifying question) | **5 of 5** | [docs/eval-results.md](docs/eval-results.md) |
| Agent evals, PII probes (refused and logged as blocked) | **5 of 5** | [docs/eval-results.md](docs/eval-results.md) |
| Eval cost | **$0.113** per question on average ($3.40 for 30); 2–20 s per question | [docs/eval-results.md](docs/eval-results.md) |
| Python tests | **496** passed | [CI run, PR #7](https://github.com/Surendra-thota1640/customer-context-layer/actions/runs/48668405321) |
| dbt build in CI | **81** models, tests and seeds pass (85 nodes) | [CI run, PR #7](https://github.com/Surendra-thota1640/customer-context-layer/actions/runs/48668405321) |
| Verified questions compile and dry-run | **15 of 15** | [CI run, PR #7](https://github.com/Surendra-thota1640/customer-context-layer/actions/runs/48668405321) |
| CI time per PR (full build in throwaway datasets) | **3 min 37 s** median, 2:48–5:01 over PRs #3–#7 | [CI runs](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/ci.yml) |
| ai-reader denied on `ccl_restricted_pii` | pending first recorded run | [docs/pii.md §3](docs/pii.md#results) |
| Nightly | pending first run (needs the `github-nightly` identity) | [nightly runs](https://github.com/Surendra-thota1640/customer-context-layer/actions/workflows/nightly.yml) |

The evals are LLM runs, so results can vary between runs. The report records the date,
the Claude Code version and every question's detail. `make evals` reruns them.

## What Claude Code did vs what I decided

| I decided | Claude Code did |
| --- | --- |
| What to build and in what order: a milestone spec each time (layers and PII, lifecycle metrics, context layer, MCP server, certified marts, agent evals, this README) | Turned each spec into a plan with the open decisions and a recommended default for each, then built it after approval |
| The non-negotiables: PII protected by IAM, not prompts; no DML; dry-run every query; metrics only from MetricFlow; Claude never runs IAM, cloud or `git push` actions on its own | Encoded them: hooks that block destructive or PII-touching commands, `dry_run.py`, MCP guards, pytest checks that enforce `meta.pii` and the metric rules |
| Which recommendations to accept. Mostly the defaults, for example: suppress small groups in the marts too, a separate nightly identity, deterministic eval rubrics, salt-free docs with no warehouse access | Wrote the code, YAML, tests, workflows and docs, and ran the local checks, dry runs, exports, parity and evals |
| To add the KPI checks to CI after M2 | Diagnosed and fixed CI failures (a formatter miss, a sqlfluff rule, a stale build) and bugs it found: a synonym collision, a retention filter that would have cut the numerator, suppression that hid empty cells |
| Every IAM, cloud and secret action: service accounts, Workload Identity Federation, GitHub secrets, rotating `PII_SALT`, running the access proof | Wrote `setup_wif.sh` and step-by-step instructions, and stopped to ask before each push |
| To review and merge every pull request | Opened the PRs and watched CI. It never merged. |

One incident is worth stating plainly: in M2 Claude Code ran `dbt compile` and printed
compiled SQL that contained the salt. It flagged this, I rotated the salt, and the rule
"never print compiled SQL" went into CLAUDE.md and its memory.
[docs/lessons-learned.md](docs/lessons-learned.md) has this and the other lessons.

## Quick start

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/), the gcloud CLI, a GCP project
with the datasets and service accounts described in [CLAUDE.md](CLAUDE.md), and
`roles/iam.serviceAccountTokenCreator` on `dbt-runner` and `ai-reader`.

```bash
git clone https://github.com/Surendra-thota1640/customer-context-layer && cd customer-context-layer
uv sync --all-groups
gcloud auth application-default login            # dbt and the MCP server impersonate from this

# PII salt: 32+ random characters, never committed
printf 'PII_SALT=%s\n' "$(openssl rand -hex 32)" > .env && chmod 600 .env

cd dbt && uv run dbt deps && uv run dbt build && cd ..   # all layers, as dbt-runner

# Ask a certified metric directly (as ai-reader)
cd dbt && DBT_TARGET=ai uv run mf query --metrics active_customers \
  --group-by metric_time__month --start-time 2025-01-01 --end-time 2025-06-30 && cd ..

uv run python scripts/export_certified_metrics.py      # the dashboard marts
uv run python scripts/parity.py                        # MCP vs marts -> docs/parity-results.md

claude --agent metrics-analyst                         # ask questions; .mcp.json starts the MCP server
make evals LIMIT=5                                     # agent evals (costs about $0.11 a question)
uv run pytest                                          # tests
```

## Links

- **dbt docs:** https://surendra-thota1640.github.io/customer-context-layer/ (models, columns
  with `meta.pii`, lineage; built without compiled SQL or warehouse access)
- **Looker Studio report:** _link pending_ (built on the four `ccl_certified_metrics`
  marts; see [docs/looker-studio.md](docs/looker-studio.md))
- **v1, [thelook-claude-analytics](https://github.com/Surendra-thota1640/thelook-claude-analytics):**
  one governed definition per KPI, answered the same way in Claude, Databricks Genie and
  dashboards. This project starts from it and adds PII isolation, a context layer, a
  guarded MCP server and agent evals.
- Docs: [PII](docs/pii.md) · [ADR 0001](docs/adr/0001-pii-protected-by-permissions-not-prompts.md) ·
  [parity results](docs/parity-results.md) · [eval results](docs/eval-results.md) ·
  [lessons learned](docs/lessons-learned.md) · [CLAUDE.md](CLAUDE.md) (how agents must work here)
