{# One definition of each number, shared by every summary table. #}
{% macro service_metrics() %}
    count(*) as delivered_orders,
    count(*) filter (where is_late) as late_orders,
    round(avg(is_late::int), 4) as late_delivery_rate,
    count(*) filter (where is_refunded) as refunded_orders,
    round(avg(is_refunded::int), 4) as refund_rate,
    sum(refunded_amount) as refunded_amount
{% endmacro %}
