{#- Map localized country spellings in thelook users to their English name, so the same
    country never appears twice in a group-by (e.g. Deutschland vs Germany). -#}
{% macro normalize_country(column) -%}
    case {{ column }}
        when 'Deutschland' then 'Germany'
        when 'España' then 'Spain'
        when 'Brasil' then 'Brazil'
        else {{ column }}
    end
{%- endmacro %}
