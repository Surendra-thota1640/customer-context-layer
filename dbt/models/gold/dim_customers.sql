-- Grain: one row per customer. Keyed by customer_key; no user_id, names, email, street or
-- coordinates (those are only in restricted_pii.customers_pii).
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
)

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
