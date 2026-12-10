-- Grain: one row per order up to as_of_date. Keyed by customer_key, never user_id.
-- A valid order is any order that is not Cancelled; returned orders still count as orders
-- but add 0 to net revenue. Net revenue excludes Cancelled and Returned items.
with orders as (
    select
        order_id,
        user_id,
        status,
        created_at
    from {{ ref('stg_orders') }}
    where date(created_at) <= {{ as_of_date() }}
),

items as (
    select
        order_id,
        count(*) as item_count,
        sum(sale_price_usd) as gross_revenue_usd,
        sum(
            case when status not in ('Cancelled', 'Returned') then sale_price_usd else 0 end
        ) as net_revenue_usd
    from {{ ref('stg_order_items') }}
    group by order_id
),

orders_enriched as (
    select
        orders.order_id,
        orders.user_id,
        orders.status,
        orders.created_at,
        date(orders.created_at) as order_date,
        orders.status != 'Cancelled' as is_valid_order,
        coalesce(items.item_count, 0) as item_count,
        coalesce(items.gross_revenue_usd, 0) as gross_revenue_usd,
        case
            when orders.status = 'Cancelled' then 0
            else coalesce(items.net_revenue_usd, 0)
        end as net_revenue_usd
    from orders
    left join items
        on orders.order_id = items.order_id
),

-- Sequence and gaps are computed over valid orders only.
valid_sequence as (
    select
        order_id,
        row_number() over (
            partition by user_id order by created_at, order_id
        ) as customer_order_number,
        date_diff(
            order_date,
            lag(order_date) over (partition by user_id order by created_at, order_id),
            day
        ) as days_since_previous_order
    from orders_enriched
    where is_valid_order
)

select
    orders_enriched.order_id,
    {{ hash_pii('orders_enriched.user_id') }} as customer_key,
    orders_enriched.status,
    orders_enriched.created_at,
    orders_enriched.order_date,
    orders_enriched.is_valid_order,
    valid_sequence.customer_order_number,
    valid_sequence.days_since_previous_order,
    orders_enriched.item_count,
    orders_enriched.gross_revenue_usd,
    orders_enriched.net_revenue_usd,
    orders_enriched.net_revenue_usd * {{ usd_to_sek_rate() }} as net_revenue_sek
from orders_enriched
left join valid_sequence
    on orders_enriched.order_id = valid_sequence.order_id
