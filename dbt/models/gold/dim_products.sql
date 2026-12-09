-- Grain: one row per product.
with products as (
    select
        product_id,
        product_name,
        brand,
        category,
        department,
        cost_usd,
        retail_price_usd
    from {{ ref('stg_products') }}
)

select
    product_id,
    product_name,
    brand,
    category,
    department,
    cost_usd,
    retail_price_usd
from products
