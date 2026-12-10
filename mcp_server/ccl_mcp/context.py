"""context/context.json: metrics, dimensions, glossary, policies, verified queries."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ccl_mcp import config

TIME_GRAINS = ("day", "week", "month", "quarter", "year")


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("_", " ").split())


@dataclass
class Context:
    data: dict[str, Any]
    metrics: dict[str, dict] = field(init=False)
    dimensions: dict[str, dict] = field(init=False)

    def __post_init__(self) -> None:
        self.metrics = {m["name"]: m for m in self.data["metrics"]}
        self.dimensions = {d["name"]: d for d in self.data["dimensions"]}

    @classmethod
    def load(cls, path: Path = config.CONTEXT_JSON) -> Context:
        return cls(json.loads(path.read_text()))

    # -- policies --------------------------------------------------------------------------

    @property
    def min_group_size(self) -> int:
        return int(self.data["policies"]["min_group_size"]["threshold"])

    @property
    def companions(self) -> dict[str, str]:
        return dict(self.data["policies"]["min_group_size"]["companion_counts"])

    def customer_tables(self) -> set[str]:
        """Gold tables with a customer_key column (lookups on them must aggregate)."""
        return {
            m["name"]
            for m in self.data["models"]
            if any(c["name"] == "customer_key" for c in m["columns"])
        }

    # -- names -----------------------------------------------------------------------------

    def dimension_ok(self, name: str) -> bool:
        """entity__dimension, a time dimension with a __grain, or metric_time[__grain]."""
        if name in self.dimensions or name == "metric_time":
            return True
        base, _, grain = name.rpartition("__")
        if grain not in TIME_GRAINS:
            return False
        return base == "metric_time" or (
            base in self.dimensions and self.dimensions[base]["type"] == "time"
        )

    # -- search ----------------------------------------------------------------------------

    def search(self, term: str, limit: int = 10) -> dict[str, Any]:
        key = _norm(term)
        words = set(re.findall(r"[a-z0-9]+", key))
        exact = self.data["term_index"].get(key)

        def score(*texts: str) -> int:
            joined = _norm(" ".join(t for t in texts if t))
            if key and key in joined:
                return 3
            hits = words & set(re.findall(r"[a-z0-9]+", joined))
            return len(hits)

        candidates: list[tuple[int, str, dict]] = []
        for g in self.data["glossary"]:
            s = score(g["term"], *g.get("synonyms", []), g.get("definition", ""))
            if s:
                candidates.append((s + 1, "glossary", g))
        for m in self.data["metrics"]:
            s = score(m["name"], m.get("label") or "", *m["synonyms"], m["description"])
            if s:
                candidates.append(
                    (s + (1 if m["certified"] else 0), "metric", _metric_summary(m))
                )
        for d in self.data["dimensions"]:
            s = score(d["name"], d.get("description") or "")
            if s:
                candidates.append((s, "dimension", d))
        candidates.sort(key=lambda c: (-c[0], c[1], json.dumps(c[2], sort_keys=True)))

        resolved_metric = (
            exact.split(":", 1)[1] if exact and exact.startswith("metric:") else None
        )
        verified = [
            {"id": q["id"], "question": q["question"], "mf_command": q["mf_command"]}
            for q in self.data["verified_queries"]
            if (resolved_metric and resolved_metric in q["metrics"])
            or (
                words
                and len(words & set(re.findall(r"[a-z0-9]+", _norm(q["question"]))))
                >= max(1, len(words) // 2 + 1)
            )
        ][:5]
        return {
            "term": term,
            "resolves_to": exact,
            "matches": [
                {"kind": kind, "score": s, "entry": entry}
                for s, kind, entry in candidates[:limit]
            ],
            "verified_queries": verified,
            "policies": {
                "min_group_size": self.min_group_size,
                "consent": self.data["policies"]["consent"]["rule"],
                "pii": [r["rule"] for r in self.data["policies"]["pii"]["rules"]],
            },
        }


def _metric_summary(m: dict) -> dict:
    return {
        k: m.get(k)
        for k in (
            "name",
            "label",
            "type",
            "certified",
            "owner",
            "steward",
            "synonyms",
            "description",
        )
    }
