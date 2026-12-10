"""Build context/context.json, the single file agents read to understand this data layer.

Merges, from a dbt parse:
  dbt/target/manifest.json           gold models: descriptions, columns, data types, meta.pii
  dbt/target/semantic_manifest.json  metrics (owner, certified, synonyms) and dimensions
and the hand-written context files:
  context/glossary.yml, context/verified_queries.yml, context/policies.yml

It also validates them: every glossary target, verified-query metric, dimension, filter
and policy reference exists; every certified metric has a glossary entry and at least one
verified query; no term or synonym points at two different targets.

The output is deterministic and target-independent (no timestamps, run ids, projects or
datasets), so dev and CI produce the same bytes. Only allow-listed fields are copied:
never raw or compiled SQL, which would carry the PII salt, and the result is refused if
it contains the salt or anything shaped like it.

    cd dbt && uv run dbt parse && cd ..
    uv run python scripts/build_context.py            # write context/context.json
    uv run python scripts/build_context.py --check    # CI: fail if it is out of date

Exit codes: 0 ok, 1 validation failed or context.json is stale, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shlex
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "dbt" / "target"
CONTEXT = ROOT / "context"
PROJECT = "customer_context"
CONTEXT_LAYERS = ("gold",)
TIME_GRAINS = ("day", "week", "month", "quarter", "year")
VALUE_TYPES = ("count", "ratio", "amount")
MART_DATASET = "ccl_certified_metrics"
GLOSSARY_KINDS = ("metric", "dimension", "dimension_value", "not_a_metric")

# Anything shaped like the salt (64 hex chars, what `openssl rand -hex 32` makes) or a
# salted hash. Nothing legitimate in context.json looks like this.
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
_JINJA_REF = re.compile(r"\b(Dimension|TimeDimension|Entity)\(\s*'([^']+)'")


class InputError(Exception):
    """An input file is missing or unreadable."""


# -- loading -------------------------------------------------------------------------------


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"{path}: expected a mapping at the top level")
    return data


# -- manifest.json: gold models -------------------------------------------------------------


def _pii(column: Mapping[str, Any]) -> str | None:
    meta = (column.get("config") or {}).get("meta") or {}
    if "pii" in meta:
        return meta["pii"]
    return (column.get("meta") or {}).get("pii")


def gold_models(manifest: Mapping[str, Any]) -> list[dict]:
    models = []
    for node in manifest.get("nodes", {}).values():
        fqn = node.get("fqn") or []
        if node.get("resource_type") != "model" or fqn[:1] != [PROJECT]:
            continue
        if len(fqn) < 3 or fqn[1] not in CONTEXT_LAYERS:
            continue
        columns = [
            {
                "name": name,
                "data_type": col.get("data_type"),
                "description": (col.get("description") or "").strip(),
                "pii": _pii(col),
            }
            for name, col in sorted((node.get("columns") or {}).items())
        ]
        models.append(
            {
                "name": node["name"],
                "layer": fqn[1],
                "description": (node.get("description") or "").strip(),
                "contract_enforced": bool(
                    ((node.get("config") or {}).get("contract") or {}).get("enforced")
                ),
                "columns": columns,
            }
        )
    return sorted(models, key=lambda m: m["name"])


# -- semantic_manifest.json: metrics and dimensions ------------------------------------------


def _primary_entity(semantic_model: Mapping[str, Any]) -> str:
    if semantic_model.get("primary_entity"):
        return semantic_model["primary_entity"]
    for entity in semantic_model.get("entities", []):
        if entity.get("type") == "primary":
            return entity["name"]
    raise InputError(
        f"semantic model {semantic_model.get('name')} has no primary entity"
    )


def dimensions(
    semantic_manifest: Mapping[str, Any], models: Sequence[Mapping[str, Any]]
) -> list[dict]:
    pii_by_model = {
        m["name"]: {c["name"]: c["pii"] for c in m["columns"]} for m in models
    }
    out = []
    for sm in semantic_manifest.get("semantic_models", []):
        entity = _primary_entity(sm)
        model = (sm.get("node_relation") or {}).get("alias")
        columns = pii_by_model.get(model, {})
        for dim in sm.get("dimensions", []):
            source_column = dim.get("expr") or dim["name"]
            grain = (dim.get("type_params") or {}).get("time_granularity")
            out.append(
                {
                    "name": f"{entity}__{dim['name']}",
                    "type": dim["type"],
                    "time_granularity": grain,
                    "semantic_model": sm["name"],
                    "model": model,
                    "expr": dim.get("expr"),
                    "description": (dim.get("description") or "").strip(),
                    # pii of the source column, when the dimension is a plain column.
                    "pii": columns.get(source_column),
                }
            )
    return sorted(out, key=lambda d: d["name"])


def _filters(metric_input: Mapping[str, Any] | None) -> list[str]:
    where = ((metric_input or {}).get("filter") or {}).get("where_filters") or []
    return [w["where_sql_template"].strip() for w in where]


def _measure_models(semantic_manifest: Mapping[str, Any]) -> dict[str, str]:
    return {
        measure["name"]: sm["name"]
        for sm in semantic_manifest.get("semantic_models", [])
        for measure in sm.get("measures", [])
    }


def metrics(semantic_manifest: Mapping[str, Any]) -> list[dict]:
    measure_models = _measure_models(semantic_manifest)
    out = []
    for m in semantic_manifest.get("metrics", []):
        meta = (m.get("config") or {}).get("meta") or {}
        params = m.get("type_params") or {}
        entry: dict[str, Any] = {
            "name": m["name"],
            "label": m.get("label"),
            "type": m["type"],
            "description": (m.get("description") or "").strip(),
            "certified": meta.get("certified") is True,
            "value_type": meta.get("value_type"),
            "owner": meta.get("owner"),
            "steward": meta.get("steward"),
            "synonyms": sorted(meta.get("synonyms") or []),
            "filters": _filters(m),
        }
        if params.get("measure"):
            entry["semantic_model"] = measure_models.get(params["measure"]["name"])
        for side in ("numerator", "denominator"):
            if params.get(side):
                entry[side] = {
                    "metric": params[side]["name"],
                    "alias": params[side].get("alias"),
                    "filters": _filters(params[side]),
                }
        if params.get("metrics"):
            entry["input_metrics"] = sorted(i["name"] for i in params["metrics"])
        out.append(entry)
    return sorted(out, key=lambda e: e["name"])


# -- saved queries (dashboard marts) --------------------------------------------------------

_TIME_DIM = re.compile(r"TimeDimension\(\s*'([a-z0-9_]+)'\s*,\s*'([a-z]+)'\s*\)")
_DIM = re.compile(r"Dimension\(\s*'([a-z0-9_]+)'\s*\)")


def _group_by_name(item: str) -> str:
    m = _TIME_DIM.fullmatch(item.strip())
    if m:
        return f"{m.group(1)}__{m.group(2)}"
    m = _DIM.fullmatch(item.strip())
    return m.group(1) if m else item


def saved_queries(semantic_manifest: Mapping[str, Any]) -> list[dict]:
    out = []
    for sq in semantic_manifest.get("saved_queries", []):
        params = sq.get("query_params") or {}
        out.append(
            {
                "name": sq["name"],
                "label": sq.get("label"),
                "description": (sq.get("description") or "").strip(),
                "metrics": list(params.get("metrics") or []),
                "group_by": [_group_by_name(g) for g in params.get("group_by") or []],
                "mart": f"{MART_DATASET}.{sq['name']}",
            }
        )
    return sorted(out, key=lambda q: q["name"])


# -- verified queries ------------------------------------------------------------------------


def mf_args(query: Mapping[str, Any]) -> list[str]:
    """`mf query` arguments for a verified query (without the leading `mf query`)."""
    args = ["--metrics", ",".join(query["metrics"])]
    if query.get("group_by"):
        args += ["--group-by", ",".join(query["group_by"])]
    for where in query.get("where") or []:
        args += ["--where", where]
    if query.get("start_time"):
        args += ["--start-time", str(query["start_time"])]
    if query.get("end_time"):
        args += ["--end-time", str(query["end_time"])]
    if query.get("order_by"):
        args += ["--order", ",".join(query["order_by"])]
    if query.get("limit") is not None:
        args += ["--limit", str(query["limit"])]
    return args


def mf_command(query: Mapping[str, Any]) -> str:
    return shlex.join(["mf", "query", *mf_args(query)])


# -- validation ------------------------------------------------------------------------------


def _norm(term: str) -> str:
    return " ".join(term.lower().replace("_", " ").split())


def _dimension_ok(name: str, dims: set[str], time_dims: set[str]) -> bool:
    if name in dims:
        return True
    base, _, grain = name.rpartition("__")
    if grain in TIME_GRAINS and (base == "metric_time" or base in time_dims):
        return True
    return name == "metric_time"


def _target_key(maps_to: Mapping[str, Any], term: str) -> str:
    kind = maps_to.get("kind")
    if kind == "metric":
        return f"metric:{maps_to.get('metric')}"
    if kind == "dimension":
        return f"dimension:{maps_to.get('dimension')}"
    if kind == "dimension_value":
        return f"dimension_value:{maps_to.get('dimension')}={maps_to.get('value')}"
    return f"not_a_metric:{_norm(term)}"


def term_index(
    glossary: Sequence[Mapping[str, Any]], metric_list: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, str], list[str]]:
    """Map every normalized term, synonym, metric name and label to one target."""
    index: dict[str, str] = {}
    origin: dict[str, str] = {}
    problems: list[str] = []

    def add(alias: str, target: str, where: str) -> None:
        key = _norm(alias)
        if key in index and index[key] != target:
            problems.append(
                f"'{alias}' maps to {index[key]} ({origin[key]}) and to {target} ({where})"
            )
            return
        index[key] = target
        origin.setdefault(key, where)

    for m in metric_list:
        target = f"metric:{m['name']}"
        for alias in [m["name"], m.get("label") or "", *m["synonyms"]]:
            if alias:
                add(alias, target, f"metric {m['name']}")
    for entry in glossary:
        target = _target_key(entry.get("maps_to") or {}, entry["term"])
        for alias in [entry["term"], *(entry.get("synonyms") or [])]:
            add(alias, target, f"glossary '{entry['term']}'")
    return dict(sorted(index.items())), problems


def validate(
    glossary: Sequence[Mapping[str, Any]],
    queries: Sequence[Mapping[str, Any]],
    policies: Mapping[str, Any],
    metric_list: Sequence[Mapping[str, Any]],
    dim_list: Sequence[Mapping[str, Any]],
) -> list[str]:
    problems: list[str] = []
    metric_names = {m["name"] for m in metric_list}
    certified = {m["name"] for m in metric_list if m["certified"]}
    dims = {d["name"] for d in dim_list}
    time_dims = {d["name"] for d in dim_list if d["type"] == "time"}
    entities = {d.rpartition("__")[0] for d in dims}

    def check_metric(name: object, where: str) -> None:
        if name not in metric_names:
            problems.append(f"{where}: unknown metric {name!r}")

    def check_dimension(name: object, where: str) -> None:
        if not isinstance(name, str) or not _dimension_ok(name, dims, time_dims):
            problems.append(f"{where}: unknown dimension {name!r}")

    # Glossary
    seen_terms: set[str] = set()
    for entry in glossary:
        term = entry.get("term")
        where = f"glossary '{term}'"
        if not term or not entry.get("definition"):
            problems.append(f"{where}: term and definition are required")
            continue
        if _norm(term) in seen_terms:
            problems.append(f"{where}: duplicate term")
        seen_terms.add(_norm(term))
        maps_to = entry.get("maps_to") or {}
        kind = maps_to.get("kind")
        if kind not in GLOSSARY_KINDS:
            problems.append(
                f"{where}: maps_to.kind must be one of {list(GLOSSARY_KINDS)}"
            )
        elif kind == "metric":
            check_metric(maps_to.get("metric"), where)
        elif kind == "dimension":
            check_dimension(maps_to.get("dimension"), where)
        elif kind == "dimension_value":
            check_dimension(maps_to.get("dimension"), where)
            if maps_to.get("value") in (None, ""):
                problems.append(f"{where}: dimension_value needs a value")
        else:
            alt = maps_to.get("alternative") or {}
            if not maps_to.get("reason") or not alt.get("note"):
                problems.append(
                    f"{where}: not_a_metric needs reason and alternative.note"
                )
            if "metric" in alt:
                check_metric(alt["metric"], f"{where} alternative")
            elif "dimension" in alt:
                check_dimension(alt["dimension"], f"{where} alternative")
            else:
                problems.append(f"{where}: alternative needs a metric or dimension")

    glossary_metrics = {
        (e.get("maps_to") or {}).get("metric")
        for e in glossary
        if (e.get("maps_to") or {}).get("kind") == "metric"
    }
    for name in sorted(certified - glossary_metrics):
        problems.append(f"certified metric {name}: no glossary entry maps to it")

    # Verified queries
    ids: set[str] = set()
    queried: set[str] = set()
    for q in queries:
        qid = q.get("id")
        where = f"verified query '{qid}'"
        if not qid or not q.get("question") or not q.get("metrics"):
            problems.append(f"{where}: id, question and metrics are required")
            continue
        if qid in ids:
            problems.append(f"{where}: duplicate id")
        ids.add(qid)
        for name in q["metrics"]:
            check_metric(name, where)
            queried.add(name)
        for name in q.get("group_by") or []:
            check_dimension(name, where)
        for clause in q.get("where") or []:
            for fn, ref in _JINJA_REF.findall(clause):
                if fn == "Entity":
                    if ref not in entities:
                        problems.append(f"{where}: unknown entity {ref!r}")
                else:
                    check_dimension(ref, where)
        selectable = set(q["metrics"]) | set(q.get("group_by") or [])
        for item in q.get("order_by") or []:
            if item.lstrip("-") not in selectable:
                problems.append(
                    f"{where}: order_by {item!r} is not a metric or group_by"
                )
        for key in ("start_time", "end_time"):
            if q.get(key) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(q[key])):
                problems.append(f"{where}: {key} must be YYYY-MM-DD")
    for name in sorted(certified - queried):
        problems.append(f"certified metric {name}: no verified query uses it")

    for m in metric_list:
        if m.get("value_type") not in VALUE_TYPES:
            problems.append(
                f"metric {m['name']}: config.meta.value_type must be one of {list(VALUE_TYPES)}"
            )

    # Policies
    groups = policies.get("min_group_size") or {}
    if not isinstance(groups.get("threshold"), int) or groups["threshold"] < 1:
        problems.append("policies: min_group_size.threshold must be a positive integer")
    companions = groups.get("companion_counts") or {}
    for name in sorted(certified - set(companions)):
        problems.append(
            f"policies: certified metric {name} has no companion_counts entry"
        )
    for name, companion in sorted(companions.items()):
        check_metric(name, "policies companion_counts")
        check_metric(companion, f"policies companion_counts.{name}")
    consent = policies.get("consent") or {}
    check_metric(consent.get("metric"), "policies consent")
    check_dimension(consent.get("dimension"), "policies consent")

    _, collisions = term_index(glossary, metric_list)
    problems.extend(collisions)
    return problems


# -- assembly --------------------------------------------------------------------------------


def _without_version(doc: Mapping[str, Any]) -> dict:
    return {k: v for k, v in doc.items() if k != "version"}


def build(
    manifest: Mapping[str, Any],
    semantic_manifest: Mapping[str, Any],
    glossary_doc: Mapping[str, Any],
    queries_doc: Mapping[str, Any],
    policies_doc: Mapping[str, Any],
) -> tuple[dict, list[str]]:
    models = gold_models(manifest)
    metric_list = metrics(semantic_manifest)
    dim_list = dimensions(semantic_manifest, models)
    glossary = sorted(glossary_doc.get("terms") or [], key=lambda t: _norm(t["term"]))
    queries = list(queries_doc.get("queries") or [])
    policies = _without_version(policies_doc)

    problems = validate(glossary, queries, policies, metric_list, dim_list)
    marts = saved_queries(semantic_manifest)
    companions = (policies.get("min_group_size") or {}).get("companion_counts") or {}
    for sq in marts:
        for name in sq["metrics"]:
            companion = companions.get(name)
            if companion is None:
                problems.append(
                    f"saved query {sq['name']}: {name} has no companion count"
                )
            elif companion not in sq["metrics"]:
                problems.append(
                    f"saved query {sq['name']}: {name} needs its companion {companion}"
                )
    index, _ = term_index(glossary, metric_list)
    context = {
        "version": 1,
        "about": (
            "Context for agents answering questions from the customer context layer. "
            "Answer metric questions with `mf query` (verified_queries first), follow "
            "policies, and resolve words with term_index. Generated by "
            "scripts/build_context.py; do not edit by hand."
        ),
        "policies": policies,
        "metrics": metric_list,
        "dimensions": dim_list,
        "models": models,
        "glossary": glossary,
        "saved_queries": marts,
        "term_index": index,
        "verified_queries": [
            {**q, "mf_command": mf_command(q)}
            for q in sorted(queries, key=lambda q: q["id"])
        ],
    }
    return context, problems


def render(context: Mapping[str, Any]) -> str:
    return json.dumps(context, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def secret_problems(text: str, environ: Mapping[str, str] = os.environ) -> list[str]:
    problems = []
    salt = environ.get("PII_SALT", "")
    if len(salt) >= 8 and salt in text:
        problems.append("output contains the PII_SALT value")
    if _HEX64.search(text):
        problems.append(
            "output contains a 64-character hex string (salt or salted hash)"
        )
    return problems


def _diff(old: str, new: str, limit: int = 40) -> Iterable[str]:
    lines = list(
        difflib.unified_diff(
            old.splitlines(), new.splitlines(), "committed", "regenerated", lineterm=""
        )
    )
    yield from lines[:limit]
    if len(lines) > limit:
        yield f"... {len(lines) - limit} more diff lines"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--manifest", type=Path, default=TARGET / "manifest.json")
    p.add_argument(
        "--semantic-manifest", type=Path, default=TARGET / "semantic_manifest.json"
    )
    p.add_argument("--context-dir", type=Path, default=CONTEXT)
    p.add_argument("--output", type=Path, default=CONTEXT / "context.json")
    p.add_argument(
        "--check",
        action="store_true",
        help="Don't write; exit 1 if the output file differs from a fresh build",
    )
    args = p.parse_args(argv)

    try:
        context, problems = build(
            _read_json(args.manifest),
            _read_json(args.semantic_manifest),
            _read_yaml(args.context_dir / "glossary.yml"),
            _read_yaml(args.context_dir / "verified_queries.yml"),
            _read_yaml(args.context_dir / "policies.yml"),
        )
    except InputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    text = render(context)
    problems += secret_problems(text)
    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        print(f"{len(problems)} problem(s); context.json not written", file=sys.stderr)
        return 1

    if args.check:
        current = args.output.read_text() if args.output.exists() else ""
        if current != text:
            print(f"FAIL {args.output} is out of date:", file=sys.stderr)
            for line in _diff(current, text):
                print(line, file=sys.stderr)
            print(
                "Regenerate and commit it: cd dbt && uv run dbt parse && cd .. && "
                "uv run python scripts/build_context.py",
                file=sys.stderr,
            )
            return 1
        print(f"OK: {args.output} is up to date")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text)
    print(
        f"OK: wrote {args.output} ({len(context['metrics'])} metrics, "
        f"{len(context['dimensions'])} dimensions, {len(context['models'])} models, "
        f"{len(context['glossary'])} terms, {len(context['verified_queries'])} queries)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
