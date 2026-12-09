{#- Salted SHA-256 of a value, as a hex string:
    to_hex(sha256(concat(var('pii_salt'), cast(expr as string)))).
    Use it for every pseudonymous key (customer_key = hash_pii('user_id')), so keys match
    across models. The salt is the pii_salt var, read from the PII_SALT env var; see
    dbt_project.yml. -#}
{% macro hash_pii(expr) -%}
    to_hex(sha256(concat('{{ var("pii_salt") }}', cast({{ expr }} as string))))
{%- endmacro %}


{#- on-run-start check: refuse to run with a missing or short salt, so no unsalted or
    weakly salted key is ever written. Never prints the salt. -#}
{% macro assert_pii_salt() -%}
    {%- if execute and (var("pii_salt") | length) < 32 -%}
        {{ exceptions.raise_compiler_error(
            "PII_SALT is missing or shorter than 32 characters. Locally, dbt loads it from "
            ~ "the repo-root .env; in CI it comes from the PII_SALT secret."
        ) }}
    {%- endif -%}
    select 1
{%- endmacro %}
