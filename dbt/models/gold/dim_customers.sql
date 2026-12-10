-- Grain: one row per customer. Keyed by customer_key; no user_id, names, email, street or
-- coordinates (those are only in restricted_pii.customers_pii).
-- Lifecycle fields count valid (non-cancelled) orders up to as_of_date, from fct_orders.
-- Customers without a valid order have null dates, 0 orders and rfm_segment 'No orders'.
with users as (
    select
        user_id,
        age,
        gender,
        country,
        city,
        traffic_source,
        created_at
    from {{ ref('stg_users') }}
),

consent as (
    select
        user_id,
        email_opt_in,
        sms_opt_in,
        consent_updated_at
    from {{ ref('consent') }}
),

lifecycle as (
    select
        customer_key,
        min(order_date) as first_order_date,
        max(order_date) as last_order_date,
        count(*) as lifetime_orders,
        sum(net_revenue_sek) as lifetime_net_revenue_sek
    from {{ ref('fct_orders') }}
    where is_valid_order
    group by customer_key
),

customers as (
    select
        {{ hash_pii('users.user_id') }} as customer_key,
        case
            when users.age is null then 'unknown'
            when users.age < 18 then '<18'
            when users.age < 25 then '18-24'
            when users.age < 35 then '25-34'
            when users.age < 45 then '35-44'
            when users.age < 55 then '45-54'
            when users.age < 65 then '55-64'
            else '65+'
        end as age_band,
        users.gender,
        users.country,
        users.city,
        users.traffic_source,
        date(users.created_at) as signup_date,
        coalesce(consent.email_opt_in, false) as email_opt_in,
        coalesce(consent.sms_opt_in, false) as sms_opt_in,
        consent.consent_updated_at
    from users
    left join consent
        on users.user_id = consent.user_id
),

scored as (
    select
        customers.*,
        lifecycle.first_order_date,
        lifecycle.last_order_date,
        coalesce(lifecycle.lifetime_orders, 0) as lifetime_orders,
        coalesce(lifecycle.lifetime_net_revenue_sek, 0) as lifetime_net_revenue_sek,
        date_diff({{ as_of_date() }}, lifecycle.last_order_date, day) as recency_days,
        -- Valid orders per 30 days since the first order, with tenure floored at 30 days.
        lifecycle.lifetime_orders
        / (greatest(date_diff({{ as_of_date() }}, lifecycle.first_order_date, day), 30) / 30)
            as frequency
    from customers
    left join lifecycle
        on customers.customer_key = lifecycle.customer_key
)

select
    customer_key,
    age_band,
    gender,
    country,
    city,
    traffic_source,
    signup_date,
    email_opt_in,
    sms_opt_in,
    consent_updated_at,
    first_order_date,
    last_order_date,
    lifetime_orders,
    lifetime_net_revenue_sek,
    recency_days,
    frequency,
    -- Fixed thresholds (not quintiles) so a customer's segment only moves when they do.
    -- 'Lapsing' is not the at_risk_customers metric (no order in more than 180 days).
    case
        when lifetime_orders = 0 then 'No orders'
        when recency_days <= 90 and lifetime_orders >= 3 and lifetime_net_revenue_sek >= 2000
            then 'Champions'
        when recency_days <= 180 and lifetime_orders >= 2 then 'Loyal'
        when recency_days <= 90 then 'New'
        when recency_days <= 180 then 'Promising'
        when recency_days <= 365 and lifetime_orders >= 2 then 'Lapsing'
        when recency_days <= 365 then 'Hibernating'
        else 'Lost'
    end as rfm_segment,
    {{ as_of_date() }} as as_of_date
from scored
