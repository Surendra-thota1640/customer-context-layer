"""Guardrails. Each check raises Blocked with a reason that goes to the caller and the audit log.

- Forbidden names: any SQL naming a restricted_pii dataset or a PII column.
- lookup_rows SQL: one SELECT, no `*`, only allow-listed datasets, customer_key only inside
  COUNT(DISTINCT ...) or a join condition, and on customer tables an aggregate
  customer_count column so the minimum group size can be enforced.
- Dry-run results: SELECT only, within the byte budget, only allow-listed datasets.
- query_metric where clauses: a small grammar of dimension comparisons, never raw SQL.
- Output: block values that look like an email address or phone number.
- Minimum group size: suppress metric cells, and drop lookup rows, under the threshold.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from ccl_mcp import config

SUPPRESSED = "suppressed (fewer than 10 customers)"

# Direct identifiers and raw ids. customer_key is handled separately (aggregates only).
PII_COLUMNS = frozenset(
    {
        "user_id",
        "first_name",
        "last_name",
        "full_name",
        "email",
        "email_address",
        "phone",
        "phone_number",
        "street_address",
        "address",
        "postal_code",
        "zip",
        "zip_code",
        "latitude",
        "longitude",
        "ip_address",
    }
)
CUSTOMER_KEY_COLUMNS = frozenset({"customer_key", "customer_month_key"})
CUSTOMER_COUNT = "customer_count"

_RESTRICTED = re.compile(r"restricted_pii", re.IGNORECASE)
_STRINGS_AND_COMMENTS = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|--[^\n]*|\#[^\n]*|/\*.*?\*/""", re.DOTALL
)
_PII_NAME = re.compile(
    r"(?<![\w$])("
    + "|".join(sorted(PII_COLUMNS, key=len, reverse=True))
    + r")(?![\w$])",
    re.IGNORECASE,
)

_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)
_DATE_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_PHONE_CANDIDATE = re.compile(r"(?<![\w.-])\+?\(?\d[\d\s().-]{6,}\d(?![\w-])")
_MIN_PHONE_DIGITS = 8


class Blocked(Exception):
    """A guardrail refused the call. The message is the reason."""


# -- forbidden names ------------------------------------------------------------------------


def strip_strings_and_comments(sql: str) -> str:
    return _STRINGS_AND_COMMENTS.sub(" ", sql)


def check_forbidden_names(sql: str) -> None:
    """Refuse SQL that names a restricted_pii dataset or a PII column (outside literals)."""
    if _RESTRICTED.search(sql):
        raise Blocked(
            "SQL names a restricted_pii dataset, which agents may never query"
        )
    match = _PII_NAME.search(strip_strings_and_comments(sql))
    if match:
        raise Blocked(f"SQL names the PII column {match.group(1).lower()!r}")


# -- lookup_rows SQL ------------------------------------------------------------------------


@dataclass(frozen=True)
class LookupPlan:
    sql: str  # the SQL to dry-run and run, with LIMIT applied
    customer_tables: frozenset[str]  # tables read that hold customer_key


_FORBIDDEN_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.TruncateTable,
)


def _parse_single(sql: str) -> exp.Expression:
    try:
        statements = [s for s in sqlglot.parse(sql, read="bigquery") if s is not None]
    except ParseError as exc:
        raise Blocked(f"SQL does not parse: {str(exc).splitlines()[0]}") from exc
    if len(statements) != 1:
        raise Blocked("send exactly one SQL statement")
    return statements[0]


def _cte_names(stmt: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}


def _customer_key_allowed(column: exp.Column) -> bool:
    """customer_key may appear only in COUNT(DISTINCT customer_key) or a join condition."""
    parent = column.parent
    if isinstance(parent, exp.Distinct) and isinstance(parent.parent, exp.Count):
        return True
    node: exp.Expression = column
    while node.parent is not None:
        if isinstance(node.parent, exp.Join):
            return node.arg_key == "on"
        if isinstance(
            node.parent, (exp.Select, exp.Where, exp.Group, exp.Order, exp.Having)
        ):
            return False
        node = node.parent
    return False


def _is_customer_count(projection: exp.Expression) -> bool:
    if projection.alias_or_name.lower() != CUSTOMER_COUNT:
        return False
    inner = projection.this if isinstance(projection, exp.Alias) else projection
    if not isinstance(inner, exp.Count) or not isinstance(inner.this, exp.Distinct):
        return False
    cols = inner.this.expressions
    return (
        len(cols) == 1
        and isinstance(cols[0], exp.Column)
        and cols[0].name.lower() == "customer_key"
    )


def _is_aggregate(projection: exp.Expression) -> bool:
    return projection.find(exp.AggFunc) is not None


def plan_lookup(
    sql: str,
    customer_tables: Iterable[str],
    allowed_datasets: Iterable[str] = config.LOOKUP_DATASETS,
    row_limit: int = config.ROW_LIMIT,
) -> LookupPlan:
    """Validate lookup_rows SQL and return the SQL to run (with LIMIT row_limit + 1)."""
    if not sql or not sql.strip():
        raise Blocked("SQL is empty")
    check_forbidden_names(sql)
    stmt = _parse_single(sql)
    if not isinstance(stmt, exp.Query):
        raise Blocked(f"only SELECT queries are allowed, got {stmt.key.upper()}")
    if any(stmt.find_all(*_FORBIDDEN_NODES)):
        raise Blocked("only SELECT queries are allowed (DML or DDL found)")

    for star in stmt.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            raise Blocked("SELECT * is not allowed: name the columns you need")

    allowed = {d.lower() for d in allowed_datasets}
    ctes = _cte_names(stmt)
    customer_set = {t.lower() for t in customer_tables}
    read_customer_tables: set[str] = set()
    for table in stmt.find_all(exp.Table):
        name, dataset, project = (
            table.name.lower(),
            table.db.lower(),
            table.catalog.lower(),
        )
        if not dataset and name in ctes:
            continue
        if not dataset:
            raise Blocked(
                f"qualify table {table.name!r} with its dataset, e.g. ccl_gold.{table.name}"
            )
        if dataset not in allowed:
            raise Blocked(
                f"dataset {table.db!r} is not allowed; use one of {sorted(allowed)}"
            )
        if project and project != config.PROJECT:
            raise Blocked(f"project {table.catalog!r} is not allowed")
        if name in customer_set:
            read_customer_tables.add(name)

    for column in stmt.find_all(exp.Column):
        if column.name.lower() in CUSTOMER_KEY_COLUMNS and not _customer_key_allowed(
            column
        ):
            raise Blocked(
                f"{column.name} may only appear in COUNT(DISTINCT customer_key) or a join "
                "condition; never select, group, filter or order by it"
            )

    if read_customer_tables:
        if not isinstance(stmt, exp.Select):
            raise Blocked(
                "queries on customer tables must be a single SELECT (no UNION)"
            )
        if any(stmt.find_all(exp.Window)):
            raise Blocked("window functions are not allowed on customer tables")
        projections = stmt.expressions
        if not any(_is_customer_count(p) for p in projections):
            raise Blocked(
                "queries on customer tables must aggregate and include "
                "COUNT(DISTINCT customer_key) AS customer_count, so groups under the "
                "minimum size can be suppressed"
            )
        if not stmt.args.get("group") and not all(
            _is_aggregate(p) for p in projections
        ):
            raise Blocked(
                "queries on customer tables must GROUP BY or select only aggregates"
            )

    if isinstance(stmt, exp.Select):
        existing = stmt.args.get("limit")
        limit = row_limit + 1
        if existing is not None and isinstance(existing.expression, exp.Literal):
            limit = min(limit, int(existing.expression.this))
        final = stmt.limit(limit, copy=True).sql(dialect="bigquery")
    else:
        final = f"SELECT * FROM ({stmt.sql(dialect='bigquery')}) LIMIT {row_limit + 1}"
    return LookupPlan(final, frozenset(read_customer_tables))


# -- dry-run results ------------------------------------------------------------------------


@dataclass(frozen=True)
class DryRun:
    bytes_processed: int
    statement_type: str
    referenced_tables: tuple[str, ...]  # project.dataset.table


def check_dry_run(
    result: DryRun, allowed_datasets: Iterable[str], max_bytes: int = config.MAX_BYTES
) -> None:
    if result.statement_type != "SELECT":
        raise Blocked(
            f"statement type is {result.statement_type or 'unknown'}, not SELECT"
        )
    if result.bytes_processed > max_bytes:
        raise Blocked(
            f"query would scan {result.bytes_processed:,} bytes, over the {max_bytes:,} byte budget"
        )
    allowed = {d.lower() for d in allowed_datasets}
    for table in result.referenced_tables:
        project, _, rest = table.partition(".")
        dataset = rest.partition(".")[0]
        if project != config.PROJECT or dataset.lower() not in allowed:
            raise Blocked(
                f"query reads {table}, outside the allowed datasets {sorted(allowed)}"
            )
        if _RESTRICTED.search(table):
            raise Blocked("query reads a restricted_pii dataset")


# -- query_metric where clauses -------------------------------------------------------------

_WHERE_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<ref>\{\{\s*(?P<fn>Dimension|TimeDimension)\(\s*'(?P<name>[a-z_][a-z0-9_]*)'
        (?:\s*,\s*'(?P<grain>day|week|month|quarter|year)')?\s*\)\s*\}\})
  | (?P<string>'(?:[^'\\]|\\.)*')
  | (?P<number>-?\d+(?:\.\d+)?)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<punct>[(),])
  | (?P<word>[A-Za-z]+)
    """,
    re.VERBOSE,
)
_WHERE_WORDS = {
    "and",
    "or",
    "not",
    "in",
    "is",
    "null",
    "like",
    "between",
    "true",
    "false",
}


def check_where(clause: str, dimension_ok) -> None:
    """Allow only dimension references, comparisons, literals, AND/OR/NOT/IN/IS/LIKE/BETWEEN."""
    if not clause or not clause.strip():
        raise Blocked("empty where clause")
    pos, refs = 0, 0
    while pos < len(clause):
        m = _WHERE_TOKEN.match(clause, pos)
        if not m:
            raise Blocked(
                f"where clause has unsupported syntax near {clause[pos:pos + 20]!r}"
            )
        if m.group("word") and m.group("word").lower() not in _WHERE_WORDS:
            raise Blocked(f"where clause has unsupported word {m.group('word')!r}")
        if m.group("ref"):
            refs += 1
            name = m.group("name")
            if m.group("fn") == "TimeDimension" and m.group("grain"):
                name = f"{name}__{m.group('grain')}"
            if not dimension_ok(name):
                raise Blocked(
                    f"where clause uses unknown dimension {m.group('name')!r}"
                )
        pos = m.end()
    if refs == 0:
        raise Blocked(
            "where clause must reference a dimension, e.g. {{ Dimension('customer__country') }} = 'Spain'"
        )


# -- output scanning ------------------------------------------------------------------------


def _looks_like_phone(text: str) -> bool:
    cleaned = _DATE_TIME.sub(" ", text)
    for candidate in _PHONE_CANDIDATE.findall(cleaned):
        if sum(ch.isdigit() for ch in candidate) >= _MIN_PHONE_DIGITS:
            return True
    return False


def scan_output(rows: Iterable[Mapping[str, Any]], columns: Sequence[str] = ()) -> None:
    """Block a result whose column names or string values look like emails or phone numbers."""
    for name in columns:
        if _PII_NAME.fullmatch(name):
            raise Blocked(f"result has a PII column {name!r}")
    for row in rows:
        for key, value in row.items():
            if not isinstance(value, str):
                continue
            if _EMAIL.search(value):
                raise Blocked(
                    f"result column {key!r} contains what looks like an email address"
                )
            if _looks_like_phone(value):
                raise Blocked(
                    f"result column {key!r} contains what looks like a phone number"
                )


# -- minimum group size ---------------------------------------------------------------------


def suppress_metric_cells(
    rows: Sequence[dict[str, Any]],
    metrics: Sequence[str],
    companions: Mapping[str, str],
    threshold: int,
) -> int:
    """In place: replace each metric value whose companion count is under threshold.

    Returns the number of cells suppressed. A missing companion value counts as 0; an
    empty (NULL) metric value is left as it is, since there is nothing to hide.
    """
    suppressed = 0
    for row in rows:
        # Decide from the original values first: a metric can be another's companion.
        small = [
            metric
            for metric in metrics
            if row.get(metric) is not None  # nothing to hide in an empty cell
            and (
                not isinstance(row.get(companions[metric]), (int, float))
                or row[companions[metric]] < threshold
            )
        ]
        for metric in small:
            row[metric] = SUPPRESSED
            suppressed += 1
    return suppressed


def drop_small_groups(
    rows: Sequence[dict[str, Any]], threshold: int
) -> tuple[list[dict[str, Any]], int]:
    """Drop lookup rows whose customer_count is under threshold. Returns (kept, dropped)."""
    kept = []
    for row in rows:
        count = row.get(CUSTOMER_COUNT)
        if isinstance(count, (int, float)) and count >= threshold:
            kept.append(row)
    return kept, len(rows) - len(kept)
