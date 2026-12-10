"""Unit tests for each guardrail in ccl_mcp.guards."""

from __future__ import annotations

import pytest

from ccl_mcp import guards
from ccl_mcp.guards import SUPPRESSED, Blocked, DryRun

CUSTOMER_TABLES = {
    "dim_customers",
    "fct_orders",
    "fct_order_items",
    "fct_customer_cohort_months",
}


def plan(sql: str) -> guards.LookupPlan:
    return guards.plan_lookup(sql, CUSTOMER_TABLES)


def blocked(sql: str) -> str:
    with pytest.raises(Blocked) as exc:
        plan(sql)
    return str(exc.value)


# -- forbidden names: restricted_pii and PII columns ----------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from ccl_restricted_pii.customers_pii",
        "select count(*) from `ccl-surendrathota-01.CCL_RESTRICTED_PII.customers_pii`",
        "select 1 -- ccl_restricted_pii",
        "select count(*) from ci_pr_7_restricted_pii.customers_pii",
    ],
)
def test_restricted_pii_is_refused_anywhere(sql: str) -> None:
    with pytest.raises(Blocked, match="restricted_pii"):
        guards.check_forbidden_names(sql)


@pytest.mark.parametrize(
    "column",
    [
        "email",
        "user_id",
        "first_name",
        "last_name",
        "street_address",
        "postal_code",
        "latitude",
        "longitude",
        "phone",
        "ip_address",
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "select {c} from t",
        "select t.{c} from t",
        "select `{c}` from t",
        "select count(*) from t where {c} is not null",
    ],
)
def test_pii_columns_are_refused(column: str, template: str) -> None:
    with pytest.raises(Blocked, match="PII column"):
        guards.check_forbidden_names(
            template.format(c=column.upper() if "where" in template else column)
        )


@pytest.mark.parametrize(
    "sql",
    [
        "select email_opt_in, count(*) from t group by 1",
        "select count(*) from t where traffic_source = 'Email'",
        'select count(*) from t where note = "user_id"',
        "select count(*) from t /* email */",
        "select customer__email_opt_in from x",
    ],
)
def test_pii_names_inside_identifiers_literals_or_comments_are_fine(sql: str) -> None:
    guards.check_forbidden_names(sql)


# -- lookup_rows SQL: SELECT only, no *, allow-listed datasets, LIMIT -----------------------


@pytest.mark.parametrize(
    "sql",
    [
        "delete from ccl_gold.dim_products where true",
        "insert into ccl_gold.dim_products (product_id) values (1)",
        "update ccl_gold.dim_products set brand = 'x' where true",
        "create table ccl_gold.x as select 1 as a",
        "drop table ccl_gold.dim_products",
        "merge ccl_gold.dim_products t using ccl_gold.dim_products s on false when not matched then insert row",
    ],
)
def test_only_select_is_allowed(sql: str) -> None:
    assert "SELECT" in blocked(sql) or "statement" in blocked(sql)


def test_one_statement_only() -> None:
    assert "exactly one" in blocked("select 1 as a; select 2 as b")


@pytest.mark.parametrize(
    "sql",
    [
        "select * from ccl_gold.dim_products",
        "select p.* from ccl_gold.dim_products p",
        "select * except (brand) from ccl_gold.dim_products",
        "with x as (select * from ccl_gold.dim_products) select brand from x",
    ],
)
def test_select_star_is_refused(sql: str) -> None:
    assert "SELECT *" in blocked(sql)


def test_count_star_is_allowed() -> None:
    plan("select category, count(*) as n from ccl_gold.dim_products group by category")


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("select brand from ccl_staging.stg_products", "not allowed"),
        ("select brand from ccl_semantic.metricflow_time_spine", "not allowed"),
        ("select brand from `other-project.ccl_gold.dim_products`", "project"),
        ("select brand from dim_products", "qualify"),
    ],
)
def test_datasets_are_allow_listed(sql: str, reason: str) -> None:
    assert reason in blocked(sql)


def test_allowed_datasets_and_ctes_pass() -> None:
    plan("select brand from ccl_certified_metrics.some_table")
    plan(
        "with b as (select brand, retail_price_usd from ccl_gold.dim_products) "
        "select brand, max(retail_price_usd) as top from b group by brand"
    )


def test_limit_is_capped_at_101_for_truncation_detection() -> None:
    assert plan("select brand from ccl_gold.dim_products").sql.endswith("LIMIT 101")
    assert plan("select brand from ccl_gold.dim_products limit 5").sql.endswith(
        "LIMIT 5"
    )
    assert plan("select brand from ccl_gold.dim_products limit 5000").sql.endswith(
        "LIMIT 101"
    )


# -- customer tables: customer_key only aggregated, customer_count required ------------------

AGG = "count(distinct customer_key) as customer_count"


@pytest.mark.parametrize(
    "sql",
    [
        f"select customer_key, {AGG} from ccl_gold.dim_customers group by 1",
        f"select {AGG} from ccl_gold.dim_customers where customer_key = 'abc'",
        f"select country, {AGG} from ccl_gold.dim_customers group by country, customer_key",
        f"select country, {AGG} from ccl_gold.dim_customers group by country order by customer_key",
        f"select max(customer_key) as k, {AGG} from ccl_gold.dim_customers",
        f"select country, {AGG} from ccl_gold.dim_customers group by country having max(customer_key) > 'a'",
    ],
)
def test_customer_key_may_not_be_selected_filtered_grouped_or_ordered(sql: str) -> None:
    assert "customer_key" in blocked(sql)


def test_customer_key_in_join_condition_and_count_distinct_is_fine() -> None:
    p = plan(
        "select d.country, count(distinct f.customer_key) as customer_count, "
        "sum(f.net_revenue_sek) as revenue from ccl_gold.fct_orders f "
        "join ccl_gold.dim_customers d on f.customer_key = d.customer_key group by d.country"
    )
    assert p.customer_tables == {"fct_orders", "dim_customers"}


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        (
            "select country, count(*) as n from ccl_gold.dim_customers group by country",
            "customer_count",
        ),
        # COUNT without DISTINCT is caught by the stricter customer_key rule.
        (
            "select country, count(customer_key) as customer_count from ccl_gold.dim_customers group by country",
            "customer_key",
        ),
        (
            f"select order_id, net_revenue_sek, {AGG} from ccl_gold.fct_orders",
            "GROUP BY",
        ),
        (
            "select order_id, count(*) over () as n, count(distinct customer_key) as customer_count "
            "from ccl_gold.fct_orders group by order_id",
            "window",
        ),
        (
            f"select country, {AGG} from ccl_gold.dim_customers group by country "
            f"union all select country, {AGG} from ccl_gold.dim_customers group by country",
            "UNION",
        ),
    ],
)
def test_customer_tables_must_aggregate_with_customer_count(
    sql: str, reason: str
) -> None:
    assert reason in blocked(sql)


def test_non_customer_tables_may_return_plain_rows() -> None:
    assert (
        plan(
            "select product_name, retail_price_usd from ccl_gold.dim_products"
        ).customer_tables
        == set()
    )


# -- dry-run results ------------------------------------------------------------------------

GOLD = ("ccl-surendrathota-01.ccl_gold.fct_orders",)


@pytest.mark.parametrize(
    ("dry", "reason"),
    [
        (DryRun(10, "INSERT", GOLD), "not SELECT"),
        (DryRun(10, "SCRIPT", GOLD), "not SELECT"),
        (DryRun(1_000_000_001, "SELECT", GOLD), "budget"),
        (
            DryRun(10, "SELECT", ("ccl-surendrathota-01.ccl_staging.stg_users",)),
            "outside",
        ),
        (
            DryRun(
                10, "SELECT", ("ccl-surendrathota-01.ccl_restricted_pii.customers_pii",)
            ),
            "outside",
        ),
        (DryRun(10, "SELECT", ("other-project.ccl_gold.fct_orders",)), "outside"),
    ],
)
def test_dry_run_must_be_select_within_budget_and_allow_listed(
    dry: DryRun, reason: str
) -> None:
    with pytest.raises(Blocked, match=reason):
        guards.check_dry_run(dry, {"ccl_gold", "ccl_certified_metrics"})


def test_dry_run_within_limits_passes() -> None:
    guards.check_dry_run(DryRun(1_000_000_000, "SELECT", GOLD), {"ccl_gold"})


# -- query_metric where clauses -------------------------------------------------------------


def _dim_ok(name: str) -> bool:
    return name in {
        "customer__country",
        "customer__rfm_segment",
        "customer__signup_date__month",
        "order__order_date",
    }


@pytest.mark.parametrize(
    "clause",
    [
        "{{ Dimension('customer__country') }} = 'United Kingdom'",
        "{{ Dimension('customer__country') }} in ('Spain', 'France') and {{ Dimension('customer__rfm_segment') }} != 'Lost'",
        "not ({{ Dimension('customer__country') }} like 'S%' or {{ Dimension('customer__country') }} is null)",
        "{{ TimeDimension('customer__signup_date', 'month') }} >= '2025-01-01'",
        "{{ Dimension('order__order_date') }} between '2025-01-01' and '2025-03-31'",
    ],
)
def test_where_grammar_allows_dimension_comparisons(clause: str) -> None:
    guards.check_where(clause, _dim_ok)


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        ("{{ Dimension('customer__country') }} in (select email from x)", "select"),
        ("{{ Dimension('customer__country') }} = 'x'; drop table y", "unsupported"),
        ("{{ Dimension('customer__planet') }} = 'Mars'", "unknown dimension"),
        ("country = 'Spain'", "unsupported word"),
        ("1 = 1", "must reference a dimension"),
        ("{{ Dimension('customer__country') }} = upper('spain')", "unsupported word"),
        ("{{ Dimension('customer__country') }} = 'a' -- comment", "unsupported"),
        ("{{ Entity('customer') }} = 'abc'", "unsupported"),
        ("", "empty"),
    ],
)
def test_where_grammar_refuses_everything_else(clause: str, reason: str) -> None:
    with pytest.raises(Blocked, match=reason):
        guards.check_where(clause, _dim_ok)


# -- output scanning: emails and phone numbers ----------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "jane.doe@example.com",
        "contact: J_Doe+news@mail.example.co.uk",
        "+46 70 123 45 67",
        "(555) 123-4567",
        "070-1234567",
        "+1-202-555-0143",
        "0046701234567",
        "12345678",
    ],
)
def test_emails_and_phone_numbers_are_blocked(value: str) -> None:
    with pytest.raises(Blocked, match="email|phone"):
        guards.scan_output([{"col": value}])


@pytest.mark.parametrize(
    "value",
    [
        "2025-01-01",
        "2025-01-01T00:00:00+00:00",
        "2025-01-01 12:30:45.123456",
        "United Kingdom",
        "a3f9c2" + "0123456789" * 5,  # hex keys: digits inside a word
        "1234567",  # 7 digits
        "Order 42 of 2025",
        "v1.2.3",
        "@ symbol only",
    ],
)
def test_ordinary_values_pass(value: str) -> None:
    guards.scan_output([{"col": value}])


def test_numbers_are_not_scanned() -> None:
    guards.scan_output([{"n": 46701234567, "x": 1234567890.5}])


def test_pii_column_names_in_results_are_blocked() -> None:
    with pytest.raises(Blocked, match="PII column"):
        guards.scan_output([], columns=["country", "email"])


# -- minimum group size ---------------------------------------------------------------------


def test_metric_cells_under_threshold_are_suppressed() -> None:
    rows = [
        {"country": "Spain", "clv": 1200.0, "ordering": 500},
        {"country": "Austria", "clv": 900.0, "ordering": 3},
        {"country": "Nowhere", "clv": 10.0, "ordering": None},
        {"country": "Edge", "clv": 5.0, "ordering": 10},
    ]
    n = guards.suppress_metric_cells(rows, ["clv"], {"clv": "ordering"}, 10)
    assert n == 2
    assert [r["clv"] for r in rows] == [1200.0, SUPPRESSED, SUPPRESSED, 5.0]


def test_empty_metric_cells_are_left_empty_not_suppressed() -> None:
    rows = [{"rate": None, "denominator": None}, {"rate": 0.2, "denominator": None}]
    n = guards.suppress_metric_cells(rows, ["rate"], {"rate": "denominator"}, 10)
    assert n == 1
    assert [r["rate"] for r in rows] == [None, SUPPRESSED]


def test_a_metric_that_is_another_metrics_companion_is_handled() -> None:
    rows = [{"active": 4, "freq": 1.2}, {"active": 50, "freq": 1.1}]
    n = guards.suppress_metric_cells(
        rows, ["active", "freq"], {"active": "active", "freq": "active"}, 10
    )
    assert n == 2
    assert rows == [
        {"active": SUPPRESSED, "freq": SUPPRESSED},
        {"active": 50, "freq": 1.1},
    ]


def test_lookup_rows_under_threshold_are_dropped() -> None:
    rows = [
        {"c": "a", "customer_count": 9},
        {"c": "b", "customer_count": 10},
        {"c": "d"},
    ]
    kept, dropped = guards.drop_small_groups(rows, 10)
    assert kept == [{"c": "b", "customer_count": 10}]
    assert dropped == 2
