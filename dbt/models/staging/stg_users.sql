-- Customers without direct identifiers. Names, email, street address, postal code and
-- coordinates are selected only by restricted_pii.customers_pii.
with users as (
    select
        id,
        age,
        gender,
        city,
        state,
        country,
        traffic_source,
        created_at
    from {{ source('thelook', 'users') }}
)

select
    cast(id as int64) as user_id,
    cast(age as int64) as age,
    cast(gender as string) as gender,
    cast(city as string) as city,
    cast(state as string) as state,
    {{ normalize_country('cast(country as string)') }} as country,
    cast(traffic_source as string) as traffic_source,
    cast(created_at as timestamp) as created_at
from users
