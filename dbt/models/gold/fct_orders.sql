-- Grain: one row per order. Keyed by customer_key, never user_id.
with orders as (
    select
        order_id,
        user_id,
        status,
        created_at
    from {{ ref('stg_orders') }}
),

items as (
    select
        order_id,
        count(*) as item_count,
        sum(sale_price_usd) as gross_revenue_usd
    from {{ ref('stg_order_items') }}
    group by order_id
)

select
    orders.order_id,
    {{ hash_pii('orders.user_id') }} as customer_key,
    orders.status,
    orders.created_at,
    date(orders.created_at) as order_date,
    coalesce(items.item_count, 0) as item_count,
    coalesce(items.gross_revenue_usd, 0) as gross_revenue_usd
from orders
left join items
    on orders.order_id = items.order_id
