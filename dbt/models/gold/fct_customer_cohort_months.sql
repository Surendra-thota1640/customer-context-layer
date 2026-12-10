-- Grain: one row per customer and calendar month in which they placed a valid order.
-- cohort_month is the month of the customer's first valid order. Keyed by customer_key.
-- complete_months_observed counts whole calendar months after cohort_month that have
-- ended by as_of_date (-1 while the cohort month itself is still open); retention metrics
-- only use cohorts with complete_months_observed >= N.
with valid_orders as (
    select
        customer_key,
        date_trunc(order_date, month) as activity_month
    from {{ ref('fct_orders') }}
    where is_valid_order
),

activity as (
    select distinct
        customer_key,
        activity_month
    from valid_orders
),

cohorts as (
    select
        customer_key,
        min(activity_month) as cohort_month
    from activity
    group by customer_key
)

select
    concat(activity.customer_key, '|', format_date('%Y-%m', activity.activity_month))
        as customer_month_key,
    activity.customer_key,
    cohorts.cohort_month,
    activity.activity_month,
    date_diff(activity.activity_month, cohorts.cohort_month, month) as months_since_first_order,
    date_diff(
        date_trunc(date_add({{ as_of_date() }}, interval 1 day), month),
        cohorts.cohort_month,
        month
    ) - 1 as complete_months_observed
from activity
inner join cohorts
    on activity.customer_key = cohorts.customer_key
