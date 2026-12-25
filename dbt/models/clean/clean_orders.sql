select
    orders.order_id,
    orders.customer_id,
    orders.status,
    orders.item_count,
    orders.total_amount,
    customers.distance_km,
    -- Slots are grouped by the store's own clock, not by UTC.
    (orders.slot_start at time zone '{{ var("store_timezone") }}')::date as slot_date,
    extract(hour from orders.slot_start at time zone '{{ var("store_timezone") }}')::int
        as slot_hour,
    orders.delivered_at > orders.slot_end as is_late, -- null until delivered
    greatest(extract(epoch from orders.delivered_at - orders.slot_end) / 60, 0)::int
        as minutes_late
from {{ source('store', 'orders') }} as orders
inner join {{ source('store', 'customers') }} as customers using (customer_id)
