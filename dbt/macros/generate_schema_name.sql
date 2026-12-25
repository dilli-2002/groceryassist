{# Use "clean" and "analytics" as they are. By default dbt would name them "public_clean". #}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ custom_schema_name or target.schema }}
{%- endmacro %}
