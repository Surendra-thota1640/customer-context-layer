{#- Reference date for lifecycle fields (recency, at-risk, cohort maturity). Set the dbt
    var as_of_date (YYYY-MM-DD) to rebuild as of a fixed day; by default it is the build
    day, current_date() in UTC. Orders after it are excluded from gold. -#}
{% macro as_of_date() -%}
    {%- set d = var("as_of_date", none) -%}
    {%- if d -%}
        date('{{ d }}')
    {%- else -%}
        current_date()
    {%- endif -%}
{%- endmacro %}


{#- USD -> SEK rate from the fx_rates seed (one row per currency pair, owned by finance). -#}
{% macro usd_to_sek_rate() -%}
    (select rate from {{ ref('fx_rates') }} where currency_pair = 'USDSEK')
{%- endmacro %}
