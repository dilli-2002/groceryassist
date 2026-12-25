-- A warning, not a failure: this can happen when a bad order item was rejected.
{{ config(severity = 'warn') }}

select orders.order_id
from {{ source('store', 'orders') }} as orders
left join {{ source('store', 'order_items') }} as items using (order_id)
group by orders.order_id, orders.item_count, orders.total_amount
having orders.item_count is distinct from sum(items.quantity)
    or orders.total_amount is distinct from sum(items.quantity * items.unit_price)
