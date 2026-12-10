"""MCP server over the governed customer context layer.

Tools answer from certified MetricFlow metrics (query_metric) or from guarded, aggregate
gold lookups (lookup_rows), and every answer says which. Guardrails: minimum group size,
PII output scanning, forbidden datasets and columns, SELECT-only within 1 GB, and an audit
log of every call. IAM is the real control; this is defense in depth
(docs/adr/0001-pii-protected-by-permissions-not-prompts.md).
"""
