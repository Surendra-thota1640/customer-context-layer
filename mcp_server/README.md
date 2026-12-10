# ccl_mcp

MCP server over the governed customer context layer. Agents get four read-only tools and
every answer says where it came from.

| Tool | What it does | `source` |
| --- | --- | --- |
| `search_context(term)` | Glossary lookup: what a word maps to, matching metrics, verified queries, policies | `context` |
| `list_metrics()` | Every metric with label, owner, certified flag, synonyms and caveats | `context` |
| `query_metric(metrics, group_by, where, time_range)` | MetricFlow (`DBT_TARGET=ai`, `--limit 100`) | `certified_metric` or `semantic_layer_uncertified` |
| `lookup_rows(sql)` | One aggregate SELECT on `ccl_gold` / `ccl_certified_metrics` | `gold_lookup` (not governed) |

```bash
uv run ccl-mcp      # stdio; .mcp.json registers it for Claude Code
uv run pytest mcp_server
make audit-upload   # you run this: bq load logs/audit.jsonl into ccl_audit.ai_queries
```

## Guardrails (`ccl_mcp/guards.py`)

- **Minimum group size 10.** `query_metric` also fetches each metric's companion count
  (`context/policies.yml`) in the same query and replaces cells under 10 with
  `suppressed (fewer than 10 customers)`. `lookup_rows` on a customer table must
  `GROUP BY` and select `COUNT(DISTINCT customer_key) AS customer_count`; rows under 10 are
  dropped.
- **Output scanning.** A response with a value that looks like an email or phone number (8+
  digits, ISO dates excluded), or a PII column name, is blocked whole.
- **Forbidden SQL.** Any SQL, the user's or MetricFlow's, that names a `restricted_pii`
  dataset or a PII column (`email`, `user_id`, names, address, coordinates, phone, IP) is
  refused. `customer_key` may only appear in `COUNT(DISTINCT customer_key)` or a join
  condition (so a CTE can't pass it through).
- **SELECT only, 1 GB, allow-listed datasets.** sqlglot checks the statement (one SELECT, no
  `*` except `COUNT(*)`, qualified tables in allowed datasets, no window functions on
  customer tables); the BigQuery dry run then checks statement type, bytes and the tables
  actually referenced. The SQL that ran is the SQL that was dry-run, capped at 101 rows
  (100 returned, the extra one flags truncation).
- **Filters.** `query_metric` `where` clauses may only compare dimensions
  (`{{ Dimension('customer__country') }} = 'Spain'`) with literals, `AND`/`OR`/`NOT`/`IN`/
  `IS NULL`/`LIKE`/`BETWEEN`: no functions, subqueries or raw SQL.
- **Audit.** Every call, blocked and failed ones too, is one line in `logs/audit.jsonl`:
  time, tool, arguments, generated SQL, bytes, rows returned, suppressed count, status and
  reason. Result values are never logged. Schema: `audit_schema.json`.

## Limits

- IAM is the real control: `ai-reader` has no grant on `ccl_restricted_pii`. These checks
  are defense in depth (docs/adr/0001-pii-protected-by-permissions-not-prompts.md).
- Suppression is per response. Comparing several answers (a total and a filtered total) can
  still narrow down a small group; the audit log is how such patterns get reviewed.
