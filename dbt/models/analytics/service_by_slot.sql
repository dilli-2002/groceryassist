select
    slot_hour,
    {{ service_metrics() }}
from {{ ref('order_outcomes') }}
group by slot_hour
