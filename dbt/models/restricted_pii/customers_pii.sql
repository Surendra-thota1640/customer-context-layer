-- Direct identifiers of each customer: the only model that selects them. Builds into the
-- restricted_pii layer (see dbt_project.yml). Other layers join on customer_key.
with users as (
    select
        id,
        first_name,
        last_name,
        email,
        street_address,
        postal_code,
        latitude,
        longitude
    from {{ source('thelook', 'users') }}
)

select
    cast(id as int64) as user_id,
    {{ hash_pii('id') }} as customer_key,
    cast(first_name as string) as first_name,
    cast(last_name as string) as last_name,
    cast(email as string) as email,
    cast(street_address as string) as street_address,
    cast(postal_code as string) as postal_code,
    cast(latitude as float64) as latitude,
    cast(longitude as float64) as longitude
from users
