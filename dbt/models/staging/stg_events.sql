-- Web events. ip_address is a direct identifier and is deliberately not selected.
with events as (
    select
        id,
        user_id,
        session_id,
        sequence_number,
        event_type,
        uri,
        browser,
        traffic_source,
        city,
        state,
        postal_code,
        created_at
    from {{ source('thelook', 'events') }}
)

select
    cast(id as int64) as event_id,
    cast(user_id as int64) as user_id,
    cast(session_id as string) as session_id,
    cast(sequence_number as int64) as sequence_number,
    cast(event_type as string) as event_type,
    cast(uri as string) as uri,
    cast(browser as string) as browser,
    cast(traffic_source as string) as traffic_source,
    cast(city as string) as city,
    cast(state as string) as state,
    cast(postal_code as string) as postal_code,
    cast(created_at as timestamp) as created_at
from events
