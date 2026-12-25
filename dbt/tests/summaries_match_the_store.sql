-- Returns a row, and so fails, if a summary table lost or double counted anything.
with expected as (
    select
        (select count(*) from {{ source('store', 'orders') }} where status = 'delivered') as orders,
        (select coalesce(sum(amount), 0) from {{ source('store', 'refunds') }} where status = 'paid')
            as refunded
),

found as (
    select 'service_by_day' as summary, sum(delivered_orders) as orders,
        sum(refunded_amount) as refunded
    from {{ ref('service_by_day') }}
    union all
    select 'service_by_slot', sum(delivered_orders), sum(refunded_amount)
    from {{ ref('service_by_slot') }}
)

select found.*
from found
cross join expected
where found.orders is distinct from expected.orders
    or found.refunded is distinct from expected.refunded
