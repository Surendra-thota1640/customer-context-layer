-- Grain: one row per order item of an order up to as_of_date (same cut-off as fct_orders).
-- Keyed by customer_key, never user_id.
with in_scope_orders as (
    select order_id
    from {{ ref('stg_orders') }}
    where date(created_at) <= {{ as_of_date() }}
),

order_items as (
    select
        items.order_item_id,
        items.order_id,
        items.user_id,
        items.product_id,
        items.status,
        items.created_at,
        items.sale_price_usd
    from {{ ref('stg_order_items') }} as items
    inner join in_scope_orders
        on items.order_id = in_scope_orders.order_id
)

select
    order_item_id,
    order_id,
    {{ hash_pii('user_id') }} as customer_key,
    product_id,
    status,
    created_at,
    sale_price_usd
from order_items
