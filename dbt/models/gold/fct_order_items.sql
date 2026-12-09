-- Grain: one row per order item. Keyed by customer_key, never user_id.
with order_items as (
    select
        order_item_id,
        order_id,
        user_id,
        product_id,
        status,
        created_at,
        sale_price_usd
    from {{ ref('stg_order_items') }}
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
