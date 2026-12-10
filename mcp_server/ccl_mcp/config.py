"""Fixed settings. Paths can be overridden with CCL_REPO_ROOT and CCL_AUDIT_LOG."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT = "ccl-surendrathota-01"
LOCATION = "US"
AI_READER = f"ai-reader@{PROJECT}.iam.gserviceaccount.com"

REPO_ROOT = Path(os.environ.get("CCL_REPO_ROOT", Path(__file__).resolve().parents[2]))
DBT_DIR = REPO_ROOT / "dbt"
CONTEXT_JSON = REPO_ROOT / "context" / "context.json"
AUDIT_LOG = Path(os.environ.get("CCL_AUDIT_LOG", REPO_ROOT / "logs" / "audit.jsonl"))

MAX_BYTES = 1_000_000_000  # 1 GB, matching maximum_bytes_billed in dbt/profiles.yml
ROW_LIMIT = 100
MF_TIMEOUT_S = 120

# lookup_rows may read only these datasets; MetricFlow SQL may also read the time spine.
LOOKUP_DATASETS = frozenset({"ccl_gold", "ccl_certified_metrics"})
METRIC_DATASETS = frozenset({"ccl_gold", "ccl_semantic"})
