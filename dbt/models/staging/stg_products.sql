with products as (
    select
        id,
        name,
        brand,
        category,
        department,
        sku,
        cost,
        retail_price,
        distribution_center_id
    from {{ source('thelook', 'products') }}
)

select
    cast(id as int64) as product_id,
    cast(name as string) as product_name,
    cast(brand as string) as brand,
    cast(category as string) as category,
    cast(department as string) as department,
    cast(sku as string) as sku,
    cast(cost as float64) as cost_usd,
    cast(retail_price as float64) as retail_price_usd,
    cast(distribution_center_id as int64) as distribution_center_id
from products
