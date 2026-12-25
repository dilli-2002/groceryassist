select
    slot_date,
    {{ service_metrics() }}
from {{ ref('order_outcomes') }}
group by slot_date
