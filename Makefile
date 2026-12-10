# Make targets for the customer context layer. Run from the repo root.

PROJECT     := ccl-surendrathota-01
AUDIT_LOG   := logs/audit.jsonl
AUDIT_TABLE := $(PROJECT):ccl_audit.ai_queries
SCHEMA      := mcp_server/audit_schema.json

.PHONY: help mcp test evals audit-upload

LIMIT ?=

help:
	@echo "make mcp           run the MCP server (stdio)"
	@echo "make test          run pytest (scripts, mcp_server, evals)"
	@echo "make evals         run the agent evals with claude -p (LIMIT=5 for a quick run)"
	@echo "make audit-upload  load $(AUDIT_LOG) into $(AUDIT_TABLE) with bq load"

mcp:
	uv run ccl-mcp

test:
	uv run pytest

# Runs evals/questions.yaml through claude -p as the metrics-analyst agent and writes
# docs/eval-results.md. Costs money (about $0.05-0.30 a question). LIMIT=N runs N
# questions picked round-robin across the four types.
evals:
	uv run python evals/run_evals.py $(if $(LIMIT),--limit $(LIMIT))

# Loads the MCP audit log into ccl_audit.ai_queries (created on first load, partitioned by
# day on ts) with your own gcloud credentials. The log is moved aside first, so calls made
# during the load go to a fresh file. On success the batch stays in logs/uploaded/; on
# failure its rows are appended back to the log and the batch is renamed .failed, so
# nothing is lost or loaded twice.
audit-upload:
	@if [ ! -s $(AUDIT_LOG) ]; then echo "Nothing to upload: $(AUDIT_LOG) is missing or empty"; exit 0; fi; \
	mkdir -p logs/uploaded; \
	batch=logs/uploaded/audit-$$(date -u +%Y%m%dT%H%M%SZ).jsonl; \
	mv $(AUDIT_LOG) $$batch; \
	echo "Loading $$(wc -l < $$batch | tr -d ' ') rows from $$batch into $(AUDIT_TABLE)"; \
	if bq load --project_id=$(PROJECT) --location=US \
		--source_format=NEWLINE_DELIMITED_JSON --schema=$(SCHEMA) \
		--time_partitioning_field=ts --time_partitioning_type=DAY \
		$(AUDIT_TABLE) $$batch; then \
		echo "Loaded. Batch kept in $$batch"; \
	else \
		cat $$batch >> $(AUDIT_LOG); mv $$batch $$batch.failed; \
		echo "bq load failed; rows restored to $(AUDIT_LOG) (batch kept as $$batch.failed)"; exit 1; \
	fi
