# Lessons learned

What went wrong or nearly did while building this layer with Claude Code, and the rule each
became. Ordered by milestone. Most of these were caught by a check, a test or a review, not
by luck. That is the main lesson.

## Secrets and PII

### `dbt compile` printed the PII salt (M2)

**What happened.** Claude Code ran `dbt compile` to inspect a model and its output, which
contained compiled SQL, landed in the session. Every model that calls `hash_pii()` compiles
to `sha256(concat('<salt>', user_id))`, so the salt was printed.

**Fix.** The salt was rotated in `.env` and the GitHub secret, and everything was rebuilt.

**Rule.** Never print `dbt compile` or `dbt show` output, or files under `dbt/target/`, for
models that use `hash_pii()`. The rule went into CLAUDE.md and Claude's memory: compile
output goes to `/dev/null`. A secret that only stays hidden in source code still leaks
through build output.

### The same leak was waiting in dbt docs (M7)

**What happened.** Publishing dbt docs on a public repo looked harmless, but
`dbt docs generate` embeds compiled SQL in `manifest.json` and the static page. The salt
would have been on a public website.

**Fix.** The docs are built with `--no-compile --empty-catalog`, which gives raw Jinja only
and no warehouse query. `scripts/check_docs_site.py` fails the build if any node has
compiled SQL or the salt appears in the site.

**Rule.** Any new place that publishes dbt artifacts needs a salt check.

### Permissions are the boundary, prompts are not (M1, ADR 0001)

**Decision.** `ai-reader` has no grant on `ccl_restricted_pii`. CLAUDE.md rules, hooks, MCP
guards and the PII-prompt hook are all layered on top, and none of them is the control.

**Rule.** Every behavioural guard is tested, but the proof that matters is a real
`Access Denied` (docs/pii.md §3). A guard that can be talked around is not a boundary.

### Log that a request was refused, not what it asked (M6)

**What happened.** The PII-prompt hook needs an audit trail, but a prompt like "where does
jane@example.com live" is itself personal data.

**Fix.** The hook logs only the matched categories and the session id, never the prompt
text, and a test checks this.

## Metric semantics

### A synonym mapped to two metrics (M3)

**What happened.** "Repeat buyers" was a synonym of both `returning_customers` and the
`repeat_customers` building block. An agent resolving the word would have picked one at
random.

**Fix.** `build_context.py` now fails when any term or synonym maps to two targets.

**Rule.** Words are part of the API and need collision checks too.

### A filter that changed the numerator (M3)

**What happened.** A draft verified query for retention by channel added a `where` on
`months_since_first_order = 1` to narrow the cohort. That filter also applies to the
retention numerator, so the "rate" would have been wrong while looking reasonable.

**Fix.** The filter was removed, and the trap is noted in the verified query.

**Rule.** For ratio metrics, ask whether a filter belongs to the numerator, the denominator
or both.

### Suppression rules need companion counts, and those can be metrics too (M4)

**What happened.** Rates and averages are suppressed using a companion count. When the
companion was also requested as a metric in its own right, suppressing it first changed
the decision for the rate.

**Fix.** Each suppression decision is made on the original values first, then applied.

**Rule.** Make every decision on the original data before changing any of it.

### Empty is not suppressed (M5)

**What happened.** Retention for cohorts that hadn't matured is NULL. The guard marked those
cells "suppressed", so the MCP server and the marts disagreed about cells that held no
data at all.

**Fix.** Empty cells stay empty in both the MCP server and the export, and parity checks
that the two agree.

**Rule.** Building a second consumer (the marts) is what exposed an edge case in the first.

## Platform constraints

### A BigQuery sandbox has no DML and 60-day expiry (M5)

**What happened.** The plan to load marts with `MERGE` or `INSERT` doesn't work in a
sandbox, and tables silently expire.

**Fix.** The export uses `WRITE_TRUNCATE` load jobs with an explicit schema. It pushes
each table's expiry out 59 days, and each (on-demand) nightly run does so again. CLAUDE.md rule 2 has
one named exception for this.

**Rule.** Write exceptions to hard rules down where the rule is.

### Nightly needs more power than CI, so give it its own identity (M5)

**Decision.** PR CI (`github-ci`) can't read any `ccl_*` dataset, which keeps forks and PR
code away from real data. Nightly must rebuild and export. Rather than widen `github-ci`,
a separate `github-nightly` identity was created with these limits:

- only `nightly.yml` on `main` can assume it, through a Workload Identity attribute;
- it holds no data roles and only impersonates `dbt-runner` and `ai-reader`.

## Working with Claude Code

### pre-commit skips untracked files (M2)

**What happened.** Local `pre-commit run --all-files` passed, but CI failed on
`ruff-format`. pre-commit only checks files git knows about, and the new script wasn't
staged yet.

**Rule.** Run `git add -A` before pre-commit, and run it twice if it reformats.

### The scorer was wrong, not the agent (M6)

**What happened.** The first full eval run scored 28 of 30, for two different reasons:

- **The agent was right, the rubric too narrow.** It wrote "sessions *aren't* a governed
  metric", and the rubric only accepted "not" and "isn't".
- **Instructions caused a wrong answer.** The skill said to round rates to one decimal, so
  a 1.26% retention came out as 1.3%, which is 3% off: outside the 1% tolerance. The same
  rounding passed for 1.587% only by luck.

**Fix.** The rubric accepts the plural form. Rates use two decimals, and the machine-read
`ANSWER` line asks for the unrounded number. Then all 30 were re-run for the committed
report.

**Rule.** When an eval fails, read the transcript before changing anything, and decide
whether the agent, the instructions or the scorer is wrong.

### Compute expected values, don't freeze them (M6)

**Decision.** thelook data and `as_of_date` move every day, so hard-coded expected numbers
go stale. Certified eval questions store a reference query, and the runner computes the
expected value at eval time through the same governed path.

### Plans with defaults made approvals fast, but they are still approvals (M2–M7)

Each milestone started with a plan listing the open decisions and a recommended default for
each. Approving the defaults took one message, but it meant reading the decisions. Two
kinds of action were never covered by "go ahead": anything touching IAM, cloud resources
or secrets (the person runs `setup_wif.sh` and sets secrets), and every `git push`, which
was asked for each time.
