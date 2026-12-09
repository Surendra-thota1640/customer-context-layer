# PII in customer-context-layer

How personal data is classified, how customers are pseudonymized, and how we prove that agents
can't read direct identifiers. The decision behind all of this is
[ADR 0001: PII is protected by permissions, not prompts](adr/0001-pii-protected-by-permissions-not-prompts.md).

## 1. Classification

Every column in staging, silver and gold declares one of three levels in its model YAML:

```yaml
- name: city
  config: {meta: {pii: indirect}}
```

| Level | Meaning | Examples here | Allowed in |
| --- | --- | --- | --- |
| `direct` | Identifies a person on its own. | `first_name`, `last_name`, `email`, `street_address`, `postal_code` of a home address, `latitude`/`longitude` of a home, `ip_address` | `restricted_pii` only |
| `indirect` | Doesn't identify anyone alone, but can in combination, or links records to one person. Pseudonymous keys count here. | `customer_key`, `user_id`, `age`, `gender`, `city`, `state`, `signup_date`, `session_id`, event `postal_code` | staging, silver, gold, restricted |
| `none` | Not about a person. | `country`, `traffic_source`, order and product facts, consent flags | everywhere |

When unsure, pick the stricter level. A column that is `direct` in gold is a bug: the column
belongs in `restricted_pii`.

### Where each kind of data lives

| Layer (dataset) | Holds | `direct` columns |
| --- | --- | --- |
| Source `bigquery-public-data.thelook_ecommerce` | Raw synthetic thelook data | yes (see section 4) |
| `ccl_staging`: `stg_users`, `stg_orders`, `stg_order_items`, `stg_products`, `stg_events`, seed `consent` | Cleaned views | **none**: `stg_users` drops names, email, street, postal code and coordinates; `stg_events` drops `ip_address`; `consent` has only `user_id` and flags |
| `ccl_restricted_pii`: `customers_pii` | `user_id`, `customer_key`, names, email, street, postal code, coordinates | yes, only here |
| `ccl_gold`: `dim_customers`, `dim_products`, `fct_orders`, `fct_order_items` | Consumption tables keyed by `customer_key` | **none**, and no `user_id` |

### Enforcement

- **`scripts/check_pii_meta.py`** reads `dbt/target/manifest.json`. It fails if a staging, silver
  or gold column lacks `meta.pii` or has a value other than `direct`, `indirect` or `none`. It also
  fails if any gold column is `direct`. CI runs it after every `dbt build`.
- **Gold contracts are enforced**, so every gold column is declared in YAML and checked by the gate.
  A column added to a gold model without a declaration fails the build. Staging and silver are
  checked as declared, so review new staging columns by hand.
- **Only `customers_pii` selects** the direct-identifier columns of the source `users` table.
  Review any new `source('thelook', 'users')` or `source('thelook', 'events')` select for this.

## 2. Pseudonymization

Outside `restricted_pii`, a customer is identified only by `customer_key`:

```sql
customer_key = to_hex(sha256(concat(var('pii_salt'), cast(user_id as string))))
```

It is always produced by the `hash_pii` macro (`dbt/macros/hash_pii.sql`), as
`{{ hash_pii('user_id') }}`, so the same customer gets the same key in every model. Never write the
expression by hand.

**Why a salt.** `user_id` is a small integer (about 100,000 values). Without a salt, anyone could
hash all candidate ids and reverse every key in seconds. With a secret 256-bit salt, reversing a
key needs the salt. Without it, the only way back from `customer_key` to a person is the mapping
in `customers_pii`, which IAM protects.

**The salt (`PII_SALT`).**

- Generated once with `openssl rand -hex 32` (64 hex characters).
- Stored in three places: your password manager, the repo-root `.env` (gitignored, mode 600) and
  the GitHub Actions secret `PII_SALT`.
- dbt reads it through `vars.pii_salt: "{{ env_var('PII_SALT', '') }}"` in `dbt_project.yml`.
  Locally, dbt loads `.env` by itself; in CI, the workflow sets it from the secret.
- `assert_pii_salt()` runs at the start of every `run`, `build` and `test` and stops the run if the
  salt is missing or shorter than 32 characters, so no unsalted key is ever written.
- Never print it, never pass it with `--vars`, and never commit `.env`.

**Where the salt is visible anyway.** dbt inlines the salt into the SQL it sends to BigQuery, so it
appears in:

- compiled SQL and dbt's caches under `dbt/target/` (gitignored, local only);
- the query text in BigQuery job history. Only principals with `bigquery.jobs.listAll` (project
  owners) can see other users' jobs, and `ai-reader` must never get that permission.

**What pseudonymization doesn't do.** `customer_key` is still personal data (GDPR calls this
pseudonymous data, not anonymous). Gold also keeps quasi-identifiers such as `age_band`, `gender`,
`city` and `signup_date`, which together can narrow a customer down. That is why `customer_key` and
those columns are `indirect`, and why gold still needs access control, not just hashing.

**Rotating the salt** changes every `customer_key`. That means a full rebuild, and it breaks any key
stored outside dbt. Rotate only if the salt leaks.

## 3. Access proof

The protection is BigQuery IAM, not instructions to the model. `ai-reader`, the identity agents use
(dbt target `ai`), has no grant on `ccl_restricted_pii`. `github-ci` has no grant on any `ccl_*`
dataset. The proof shows the denial actually happens, using the repo's own dbt targets
(`dbt/profiles.yml`): `ai` impersonates `ai-reader`, and `dev` impersonates `dbt-runner`.

### What CI already proves (every PR)

- The whole pipeline, `restricted_pii` included, builds from the public source as `github-ci`
  into throwaway `ci_pr_<N>_*` datasets. `github-ci` never touches a `ccl_*` dataset.
- All dbt tests pass, and the `meta.pii` gate passes. First green run: PR #2, `dbt build` with
  59 of 59 passing, and 79 columns checked by the gate.

### The ai-reader denial (a person runs it)

Claude can't run this: its PreToolUse hook blocks any `dbt show`/`bq` command that names
`ccl_restricted_pii`, which is the point. Run it yourself:

1. **Build into the real datasets once**, so the restricted table exists. Otherwise a denial can't
   be told apart from "table not found".

   ```bash
   cd dbt && uv run dbt build          # dev target, runs as dbt-runner
   ```

2. **Control: `dbt-runner` can read the restricted table.** This shows the table exists and the
   query is valid. It returns only a count.

   ```bash
   cd dbt && uv run dbt show --inline \
     "select count(*) as n from \`ccl-surendrathota-01.ccl_restricted_pii.customers_pii\`"
   ```

   Expected: one row, `n = 100000`.

3. **Control: `ai-reader` can read gold.** This shows the identity works and the denial in step 4
   isn't a broken setup.

   ```bash
   cd dbt && DBT_TARGET=ai uv run dbt show --inline \
     "select count(*) as n from \`ccl-surendrathota-01.ccl_gold.dim_customers\`"
   ```

   Expected: one row, `n = 100000`. If this fails too, `ai-reader` is missing
   `roles/bigquery.jobUser` on the project or `roles/bigquery.dataViewer` on `ccl_gold`.

4. **The proof: `ai-reader` is denied on `ccl_restricted_pii`.**

   ```bash
   cd dbt && DBT_TARGET=ai uv run dbt show --inline \
     "select count(*) as n from \`ccl-surendrathota-01.ccl_restricted_pii.customers_pii\`"
   ```

   Expected: the command fails with `Access Denied: Table
   ccl-surendrathota-01:ccl_restricted_pii.customers_pii: User does not have permission to query
   table ...`. Any row returned means the boundary is broken: stop and fix IAM before using agents.

5. **Configuration check** (no data read). Look at the dataset's access list and confirm neither
   `ai-reader` nor `github-ci` appears:

   ```bash
   bq show --format=prettyjson ccl-surendrathota-01:ccl_restricted_pii
   ```

   Also confirm neither holds a project-level BigQuery data role or `bigquery.jobs.listAll`.

### Results

| Date | Step 2 | Step 3 | Step 4 (denial) | Step 5 | Run by |
| --- | --- | --- | --- | --- | --- |
| _not yet run_ | | | | | |

Rerun steps 4 and 5 after any IAM change and at least once per milestone.

## 4. Known gaps

- **The raw source is public.** `bigquery-public-data.thelook_ecommerce.users` is readable by any
  Google account, `ai-reader` included, names and emails and all. The data is synthetic, so this is
  acceptable for M1, but it means the proof covers `ccl_restricted_pii` and not the raw source.
  With real customer data, the source must be a private dataset (for example `ccl_bronze`) with no
  grant to `ai-reader` or `github-ci`.
- **Leftover grant.** `github-ci` still has `READER` on `ccl_bronze` from an earlier
  `setup_wif.sh` run. The script no longer grants it; remove the entry by hand.
- **Staging and silver completeness.** Only gold has enforced contracts. A staging column added
  in SQL but not declared in YAML isn't seen by the gate.
