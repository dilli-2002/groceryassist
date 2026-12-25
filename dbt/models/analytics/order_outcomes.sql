-- An order can have several refunds, so add them up before joining.
with paid_refunds as (
    select order_id, sum(amount) as refunded_amount
    from {{ ref('clean_refunds') }}
    where status = 'paid'
    group by order_id
)

select
    orders.order_id,
    orders.slot_date,
    orders.slot_hour,
    orders.distance_km,
    orders.item_count,
    orders.total_amount,
    orders.is_late,
    orders.minutes_late,
    paid_refunds.order_id is not null as is_refunded,
    coalesce(paid_refunds.refunded_amount, 0) as refunded_amount
from {{ ref('clean_orders') }} as orders
left join paid_refunds using (order_id)
where orders.status = 'delivered'
